"""企微审批事件分发（FR-05-04 / FR-05-05 / FR-07-02 / FR-07-03）。

审批通过 → 按 sys_dict(approval_template) 模板映射 → 合同台账 / 报销归集 / 商机信息表。
- 以 sp_no 幂等：同一审批单重复推送只登记一次
- 处理失败重试 3 次后进入人工待处理队列（dispatch_status=2）并告警
- 报销缺「所属项目」或项目不存在 → 进入待归集池（status=2 已通过，未归集）；选“公共费用” → 归集为公共费用
"""
import logging
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import httpx
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.permissions import BUSINESS_LINES
from app.core.response import BizError
from app.core.timeutil import TZ, now, today, utcnow
from app.integration.wecom import get_wecom
from app.integration.wecom.base import ApprovalDto, WeComProvider
from app.integration.wecom.live import LiveWeCom, WeComApiError
from app.models import (BizContract, BizExpenseItem, BizExpenseReport, BizOpportunity, BizProject, BusinessRecordDeletion,
                        SyncJobLog, SyncWecomApproval, SysUser)
from app.services import codes, dict_service, notify_service, receivables_fields, receivables_service, technical_order_source
from app.services import operating_approvals, vehicle_approvals as vehicles

log = logging.getLogger("dispatch")
MAX_RETRY = 3
PUBLIC_EXPENSE_LABELS = {"公共费用", "公共", "PUBLIC", "无"}
STAGE_LABELS = {"线索": "lead", "初步接触": "contact", "方案报价": "quote", "商务谈判": "negotiation",
                "赢单": "won", "丢单": "lost"}


class DispatchError(Exception):
    pass


def _templates(db: Session) -> dict[str, dict]:
    """template_id → {key, fields{企微控件标题: 标准字段}}"""
    return dict_service.items(db, "approval_template")


def _money(v: str | None, field: str) -> Decimal:
    try:
        d = Decimal(str(v).replace(",", "").replace("¥", "").replace("元", "").strip())
    except (InvalidOperation, AttributeError):
        raise DispatchError(f"字段「{field}」金额无效：{v!r}")
    if not d.is_finite() or d <= 0 or d >= 10**12 or d != d.quantize(Decimal("0.01")):
        raise DispatchError(f"字段「{field}」须为有效金额且最多两位小数")
    return d


def _date(v: str | None) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(v[:10])
    except ValueError:
        raise DispatchError(f"日期格式无效：{v!r}")


def _map_fields(tpl: dict, fields: dict[str, str]) -> dict[str, str]:
    mapping = tpl.get("fields", {})
    return {std: fields.get(title, "") for title, std in mapping.items()}


def _approved_date(a: ApprovalDto) -> date:
    t = a.approved_time or a.apply_time
    return t.astimezone(TZ).date()


def _user(db: Session, userid: str) -> SysUser | None:
    return db.scalar(select(SysUser).where(SysUser.wecom_userid == userid))


# ---------------- 各模板登记动作 ----------------
def _register_contract(db: Session, a: ApprovalDto, f: dict) -> str:
    if not (f.get("customer_name") or "").strip():
        raise DispatchError("缺少字段「客户名称」")
    amount = _money(f.get("amount"), "合同金额")
    number = (f.get("contract_no") or "").strip()
    sign_date = _date(f.get("sign_date"))
    if sign_date and sign_date > today():
        raise DispatchError("签订日期不能晚于今天")
    if number:
        existing = db.scalar(select(BizContract).where(BizContract.contract_no == number).with_for_update())
        if existing:
            if (existing.is_deleted or existing.status == 3 or existing.amount != amount
                    or existing.customer_name.strip() != f["customer_name"].strip()
                    or (sign_date and existing.sign_date != sign_date)
                    or existing.source_approval_no not in (None, a.sp_no)):
                raise DispatchError("合同编号已有记录且内容或来源不一致，请人工核对")
            existing.source_approval_no = a.sp_no
            log_op(db, None, "contract.link_approval", "contract", existing.id, after={"sp_no": a.sp_no})
            return existing.contract_no
    project = db.scalar(select(BizProject).where(BizProject.project_code == f.get("project_code"))) \
        if f.get("project_code") else None
    line = f.get("business_line") or (project.business_line if project else None)
    if not line:
        raise DispatchError("缺少业务线且未关联项目，无法统计业绩")
    line = line.strip()
    known_lines = {**BUSINESS_LINES, **dict_service.items(db, "business_line")}
    label_codes = {(label if isinstance(label, str) else label.get("name", code)): code
                   for code, label in known_lines.items() if isinstance(label, (str, dict))}
    line_code = label_codes.get(line, line[:2].upper())
    if line_code not in known_lines:
        raise DispatchError("业务线不在当前字典中，请核对审批选项")
    applicant = _user(db, a.applicant_userid)
    c = BizContract(contract_no=number or codes.contract_no(db, (sign_date or _approved_date(a)).year),
                    name=f.get("name") or a.sp_name, project_code=project.project_code if project else None,
                    customer_name=f["customer_name"].strip(), amount=amount, sign_date=sign_date or _approved_date(a),
                    business_line=line_code, region=(f.get("region") or "").strip() or None,
                    owner_id=applicant.id if applicant else None,
                    source_approval_no=a.sp_no, source_type=1, status=1, remark=f.get("remark"))
    db.add(c)
    if project and project.contract_amount is None:
        project.contract_amount = amount
    if project and project.status == 1:
        project.status = 2  # 中标签约 → 在建
    db.flush()
    # 业绩通知：营销管控 + 总办领导
    notify_service.send(db, notify_service.users_by_roles(db, ["YX-01", "ZB-01"]), "approval",
                        f"新合同已自动登记：{c.contract_no}",
                        f"客户：{c.customer_name}\n金额：¥{amount:,.2f}\n签订日：{c.sign_date}\n来源审批：{a.sp_no}",
                        link=f"/contracts/{c.id}", ref_type="contract", ref_id=str(c.id))
    return c.contract_no


def _register_expense(db: Session, a: ApprovalDto, f: dict) -> str:
    amount = _money(f.get("amount"), "报销金额")
    applicant = _user(db, a.applicant_userid)
    raw_code = (f.get("project_code") or "").strip()
    code = raw_code.split(" ")[0] if raw_code else ""  # 选项文本可能是「JC-XY-2026-001 XX学校」
    status, project_code = 2, None  # 默认：已通过、待归集
    if code in PUBLIC_EXPENSE_LABELS or raw_code in PUBLIC_EXPENSE_LABELS:
        status = 4  # 归集为公共费用
    elif code and db.scalar(select(BizProject.id).where(BizProject.project_code == code, BizProject.is_deleted.is_(False))):
        status, project_code = 4, code
    r = BizExpenseReport(approval_no=a.sp_no, applicant_id=applicant.id if applicant else None,
                         dept_code=applicant.dept_code if applicant else None, project_code=project_code,
                         amount=amount, expense_date=_date(f.get("expense_date")) or _approved_date(a),
                         approved_at=a.approved_time or a.apply_time, category=f.get("category") or "其他",
                         reason=f.get("reason"), status=status, detail={"fields": a.fields, "raw_project": raw_code})
    r.items = [BizExpenseItem(item_name=f.get("category") or "费用", amount=amount,
                              invoice_count=int(f.get("invoice_count") or 1))]
    db.add(r)
    db.flush()
    if status == 2:
        notify_service.send(db, notify_service.users_by_roles(db, ["CW-01", "CW-03"]), "alert",
                            f"报销单待归集：{a.sp_no}",
                            f"申请人 {applicant.name if applicant else a.applicant_userid}，金额 ¥{amount:,.2f}，"
                            f"所属项目「{raw_code or '未填写'}」无法匹配，请在报销归集页补充。",
                            link="/expenses?status=pending", ref_type="expense", ref_id=a.sp_no, wecom=False)
    return a.sp_no


def _register_procurement(db: Session, a: ApprovalDto, f: dict) -> str:
    # Finance must explicitly map the approved procurement template. The same approval can be counted only once.
    return _register_expense(db, a, {**f, "category": "采购"})


def _register_opportunity(db: Session, a: ApprovalDto, f: dict) -> str:
    if not f.get("customer_name"):
        raise DispatchError("缺少字段「客户名称」")
    stage = STAGE_LABELS.get(f.get("stage", ""), f.get("stage") or "lead")
    applicant = _user(db, a.applicant_userid)
    o = BizOpportunity(opp_no=codes.opp_no(db, _approved_date(a).year), name=f.get("name") or a.sp_name,
                       customer_name=f["customer_name"], business_line=(f.get("business_line") or "XY")[:2].upper(),
                       stage=stage, amount=_money(f.get("amount"), "预计金额"),
                       expected_sign_date=_date(f.get("expected_sign_date")),
                       owner_id=applicant.id if applicant else None, source_approval_no=a.sp_no, source_type=1,
                       status={"won": "won", "lost": "lost"}.get(stage, "open"), remark=f.get("remark"))
    db.add(o)
    db.flush()
    return o.opp_no


def _request_invoice(db, a, values):
    data = receivables_fields.parse(receivables_fields.InvoiceRequest, values)
    row = receivables_service.request_invoice(db, **data.model_dump(), approval_no=a.sp_no)
    return str(row.id)


def _confirm_receipt(db, a, values):
    data = receivables_fields.parse(receivables_fields.Receipt, values)
    row = receivables_service.receipt(db, **data.model_dump(), approval_no=a.sp_no)
    return str(row.id)


def _stock_out(db, a, values):
    from app.services.operations_assets import approved_stock_out
    return approved_stock_out(db, a, values)


HANDLERS = {"contract": _register_contract, "expense": _register_expense, "opportunity": _register_opportunity,
            "invoice": _request_invoice, "receipt": _confirm_receipt, "procurement": _register_procurement,
            "stock_out": _stock_out}
LEDGER_KEYS = {"contract", "invoice", "receipt", "procurement", "stock_out"}


# ---------------- 主流程 ----------------
def ingest(db: Session, sp_no: str, via: str = "callback", detail: ApprovalDto | None = None,
           *, provider: WeComProvider | None = None) -> SyncWecomApproval:
    """拉取审批详情 → 落 sync_wecom_approval → 审批通过则分发登记。可重复调用（幂等）。"""
    checked_at = utcnow()
    a = detail or (provider or get_wecom()).get_approval_detail(sp_no)
    if a.sp_no != sp_no:
        raise BizError(50201, "企微返回的审批单号与请求不一致")
    if via == "reconcile" and vehicles.parse(a):
        # 回调遗漏的新车辆审批只补来源，不重新触发业务分发和通知。
        rec, _ = _store_vehicle(db, a, checked_at)
        db.commit()
        return rec
    tpl = _templates(db).get(a.template_id) or {}
    key = tpl.get("key", "unknown")
    if key in {"invoice", "receipt"}:
        receivables_service.lock(db)
    identity = (select(SyncWecomApproval).where(SyncWecomApproval.sp_no == sp_no).with_for_update()
                .execution_options(include_removed_records=True, populate_existing=True))
    rec = db.scalar(identity)
    if not rec:
        rec = SyncWecomApproval(sp_no=sp_no, template_key=key, received_via=via, status=a.sp_status)
        db.add(rec)
        try:
            db.flush()
        except IntegrityError:  # 并发回调：另一请求已插入
            db.rollback()
            if key in {"invoice", "receipt"}:
                receivables_service.lock(db)
            rec = db.scalar(identity)
    if db.get(BusinessRecordDeletion, (SyncWecomApproval.__tablename__, str(rec.id))):
        return rec
    a = _with_terminal_context(a, rec)
    vehicle = vehicles.parse(a) or (rec.detail and vehicles.parse(rec))
    if vehicle and ((rec.detail or {}).get(vehicles.CHECKED) or "") > checked_at.isoformat():
        db.commit()
        return rec
    order_detail = None
    if a.sp_name == technical_order_source.TEMPLATE_NAME:
        previous = (rec.detail or {}).get(technical_order_source.DETAIL_KEY) or {}
        if previous.get("checked_at", "") > checked_at.isoformat():
            db.commit()
            return rec  # 较早开始的拉取可能晚于更新的回调到达。
        order_detail = technical_order_source.snapshot(a, checked_at)
    operating = a.sp_name in operating_approvals.TEMPLATES and a.apply_time >= operating_approvals.START
    if operating and (rec.detail or {}).get("operating_checked_at", "") > checked_at.isoformat():
        db.commit()
        return rec
    old_fields = (rec.detail or {}).get("fields") or {}
    changed = rec.dispatched_at and key in LEDGER_KEYS and (
        rec.status != a.sp_status or _map_fields(tpl, old_fields) != _map_fields(tpl, a.fields))
    rec.template_id, rec.template_key, rec.sp_name = a.template_id, key, a.sp_name
    rec.applicant_userid, rec.status, rec.apply_time = a.applicant_userid, a.sp_status, a.apply_time
    payload = {"fields": a.fields, "approved_time": a.approved_time.isoformat() if a.approved_time else None}
    if vehicle:
        payload[vehicles.CHECKED] = checked_at.isoformat()
    if operating:
        payload["operating_checked_at"] = checked_at.isoformat()
    if order_detail is not None:
        payload[technical_order_source.DETAIL_KEY] = order_detail
    rec.detail = payload
    if via == "reconcile" and not rec.dispatched_at:
        rec.updated_at = utcnow()  # 轮转长期在途单，避免被相同的前 100 单占满。

    if changed:
        rec.dispatch_status, rec.error_msg = 2, "已入账审批的状态或业务字段已变化，请核对台账并人工更正"
        log_op(db, None, "approval.ledger_changed", "approval", sp_no,
               after={"status": a.sp_status, "target": rec.dispatch_target})
    if rec.dispatched_at or (rec.dispatch_status == 3 and key not in HANDLERS):
        db.commit()
        return rec  # 已处理：幂等
    if key not in HANDLERS or a.sp_status != 2:
        rec.dispatch_status = 3 if key not in HANDLERS else 0  # 非映射模板无需处理；未通过的等待后续状态变化
        db.commit()
        return rec
    try:
        with db.begin_nested():
            mapped = _map_fields(tpl, a.fields)
            if key == "contract" and tpl.get("require_contract_no") and not mapped.get("contract_no", "").strip():
                raise DispatchError("该合同模板必须提供正式合同编号")
            rec.dispatch_target = HANDLERS[key](db, a, mapped)
        rec.dispatch_status, rec.dispatched_at, rec.error_msg = 1, utcnow(), None
    except IntegrityError as exc:
        rec.dispatch_status, rec.error_msg = 2, f"登记冲突（重复单号？）：{exc.orig}"[:500]
        rec.retry_count = MAX_RETRY
    except Exception as exc:  # noqa: BLE001
        rec.retry_count += 1
        rec.error_msg = str(exc)[:500]
        rec.dispatch_status = 2 if rec.retry_count >= MAX_RETRY or isinstance(exc, (BizError, DispatchError)) else 0
        log.warning("dispatch %s failed (%s): %s", sp_no, rec.retry_count, exc)
    if rec.dispatch_status == 2:
        notify_service.send(db, notify_service.users_by_roles(db, ["ADMIN-01", "CW-01"] if key in {"expense", "invoice", "receipt"} else ["ADMIN-01", "YX-01"]),
                            "alert", f"审批自动登记失败，已转人工：{sp_no}", f"{a.sp_name}：{rec.error_msg}",
                            link="/admin?tab=approvals", ref_type="approval", ref_id=sp_no)
    db.commit()
    if rec.dispatch_status == 1 and key in LEDGER_KEYS:
        receivables_service.invalidate()
    return rec


def operating_numbers(db: Session, provider: LiveWeCom, start: datetime, end: datetime):
    """补齐停机期间遗漏的三类审批，按模板分页，查询窗口不跨 30 天。"""
    start = max(start, operating_approvals.START)
    if start >= end:
        return []
    model = SyncWecomApproval
    templates = list(db.scalars(select(model.template_id).where(model.sp_name.in_(operating_approvals.TEMPLATES),
                                                                 model.template_id.is_not(None)).distinct()))
    numbers = {}
    while start < end:
        stop = min(start + timedelta(days=29), end)
        for template in templates:
            if template:
                numbers.update(dict.fromkeys(provider.get_approval_list(start, stop, template_id=template)))
        start = stop
    return list(numbers)


def _with_terminal_context(a, prior):
    """撤回或删除后，企微可能只返回状态。保留该单原来的业务日期、车牌和申请人。"""
    if (not prior or a.sp_status not in (3, 4, 6, 7) or prior.sp_no != a.sp_no
            or (a.sp_name and a.sp_name != prior.sp_name)
            or (a.template_id and prior.template_id and a.template_id != prior.template_id)
            or not vehicles.parse(prior)):
        return a
    return replace(a, sp_name=prior.sp_name, template_id=prior.template_id or a.template_id,
                   applicant_userid=prior.applicant_userid or a.applicant_userid, apply_time=prior.apply_time or a.apply_time,
                   fields={**prior.detail["fields"], **{k: v for k, v in (a.fields or {}).items() if v not in ("", None)}})


def _store_vehicle(db, a, checked_at):
    """仅落一条审批来源。保留已登记业务的分发状态、回执和重试次数，绝不调用 HANDLERS。"""
    model = SyncWecomApproval
    query = (select(model).where(model.sp_no == a.sp_no).with_for_update()
             .execution_options(include_removed_records=True, populate_existing=True))
    rec = db.scalar(query)
    a = _with_terminal_context(a, rec)
    fresh = vehicles.parse(a)
    added = False
    if not rec:
        if not fresh:
            return None, "skipped"
        try:
            with db.begin_nested():
                rec = model(sp_no=a.sp_no, template_key="unknown", status=a.sp_status,
                            received_via="reconcile", dispatch_status=3)
                db.add(rec)
                db.flush()
            added = True
        except IntegrityError:
            rec = db.scalar(query)
            if not rec:
                raise
    if db.get(BusinessRecordDeletion, (model.__tablename__, str(rec.id))):
        return rec, "skipped"
    old = rec.detail or {}
    if not added and (rec.sp_name != a.sp_name or (rec.template_id and rec.template_id != a.template_id)
                      or (not fresh and not vehicles.parse(rec))):
        return rec, "skipped"
    if (old.get(vehicles.CHECKED) or "") > checked_at.isoformat():
        return rec, "skipped"
    rec.template_id, rec.sp_name, rec.status = a.template_id, a.sp_name, a.sp_status
    rec.applicant_userid, rec.apply_time = a.applicant_userid, a.apply_time
    rec.detail = {**old, "fields": a.fields or {}, "approved_time": a.approved_time.isoformat() if a.approved_time else None,
                  vehicles.CHECKED: checked_at.isoformat()}
    if a.sp_name in operating_approvals.TEMPLATES:
        rec.detail["operating_checked_at"] = checked_at.isoformat()
    rec.updated_at = checked_at
    db.flush()
    return rec, "added" if added else "updated"


def _windows(start, end):
    while start < end:
        stop = min(start + timedelta(days=29), end)
        yield start, stop
        start = stop


def _vehicle_numbers(db, provider, start, end, templates):
    model = SyncWecomApproval
    pairs = db.execute(select(model.sp_name, model.template_id).where(
        model.sp_name.in_(templates), model.template_id.is_not(None), model.template_id != "").distinct()).all()
    missing = sorted(set(templates) - {name for name, _ in pairs})
    if not pairs:
        return {}, missing
    from app.integration.wecom.mock import MockWeCom
    numbers = {}
    for begin, stop in _windows(start, end):
        if isinstance(provider, MockWeCom):
            # Mock 适配器使用本地合成单据，不支持企微模板过滤参数。
            numbers.update((sp, {ident for _, ident in pairs}) for sp in provider.get_approval_list(begin, stop))
            continue
        for ident in sorted({ident for _, ident in pairs}):
            for sp in provider.get_approval_list(begin, stop, template_id=ident):
                numbers.setdefault(sp, set()).add(ident)
    return numbers, missing


def _vehicle_detail(provider, sp):
    checked = utcnow()
    item = provider.get_approval_detail(sp)
    if item.sp_no != sp:
        raise BizError(50201, "企微返回的审批单号与请求不一致")
    return item, checked


def _vehicle_error(exc):
    code = exc.errcode
    detail = "无权读取审批，请检查应用审批接口权限和可见范围" if code in (
        301055, 48001, 48002, 60011, 60020) else "请核对审批接口授权和可用性"
    return BizError(50201, f"车辆审批复核未完成（企微错误码 {code}），{detail}", data={"errcode": code})


def reconcile_vehicles(db: Session, start: date, end: date, *, provider=None,
                       templates=(vehicles.USE, vehicles.ADMIN)) -> dict:
    """只补车辆来源。日期为北京时间闭区间，datetime 为左闭右开。调用方确认后提交事务。"""
    def local(value, last=False):
        if isinstance(value, datetime):
            return value.astimezone(TZ) if value.tzinfo else value.replace(tzinfo=TZ)
        return datetime.combine(value + timedelta(days=int(last)), datetime.min.time(), TZ)

    begin, stop = local(start), local(end, True)
    if stop <= begin or not templates or not set(templates).issubset(vehicles.TEMPLATES):
        raise BizError(40001, "请指定有效的车辆审批模板及起止日期")
    try:
        provider = provider or get_wecom()
    except RuntimeError:
        raise BizError(50201, "企业微信审批读取服务未配置，请检查公司应用配置") from None
    model = SyncWecomApproval
    try:
        numbers, missing = _vehicle_numbers(db, provider, begin, stop, templates)
        existing = db.scalars(select(model).where(model.sp_name.in_(templates),
                              model.apply_time >= begin, model.apply_time < stop))
        prior = {}
        for row in existing:
            if row.status == 7 or not vehicles.parse(row):
                numbers.pop(row.sp_no, None)
            else:
                prior[row.sp_no] = row
                numbers.setdefault(row.sp_no, set())
        result = {"added": 0, "updated": 0, "skipped": 0, "missing_templates": missing}
        # 外部读取全部完成后再上锁写入，避免等待企微接口时阻塞实时回调。
        staged = []
        for sp, expected in numbers.items():
            a, checked = _vehicle_detail(provider, sp)
            context = _with_terminal_context(a, prior.get(sp))
            if (context.sp_name not in templates or (expected and context.template_id not in expected)
                    or not begin <= local(context.apply_time) < stop or (sp not in prior and not vehicles.parse(a))):
                result["skipped"] += 1
                continue
            staged.append((replace(a, raw=None), checked))
        with db.begin_nested():
            for a, checked in sorted(staged, key=lambda pair: pair[0].sp_no):
                _, outcome = _store_vehicle(db, a, checked)
                result[outcome] += 1
        return result
    except WeComApiError as exc:
        raise _vehicle_error(exc) from None
    except httpx.HTTPError:
        raise BizError(50201, "企业微信审批接口连接失败，本次车辆审批未补写，请稍后重试") from None


def _vehicle_queue(db):
    """单独轮转在途单和历史单，避免 dispatch_status=3 导致遗漏，也不占用经营报表队列名额。"""
    a = SyncWecomApproval
    base = select(a).where(vehicles.candidate_filter()).order_by(a.updated_at, a.id)
    due = or_(a.detail[vehicles.CHECKED].as_string().is_(None), a.updated_at < utcnow() - timedelta(days=1))
    result = set()
    for stmt, limit in ((base.where(a.status == 1), 60), (base.where(a.status.in_((2, 10)), due), 40)):
        count = 0
        for row in db.scalars(stmt.execution_options(yield_per=100)):
            if vehicles.parse(row):
                result.add(row.sp_no)
                count += 1
                if count >= limit:
                    break
    return result


def reconcile(db: Session, hours: int = 24) -> dict:
    """审批兜底对账：拉取近 N 小时审批单，补齐回调丢失与待重试项。"""
    end = now()
    provider = get_wecom()
    start = end - timedelta(hours=hours)
    recent = [sp for begin, stop in _windows(start, end) for sp in provider.get_approval_list(begin, stop)]
    vehicle_gap = {}
    if isinstance(provider, LiveWeCom):
        previous = db.scalar(select(func.max(SyncJobLog.run_at)).where(
            SyncJobLog.job_name == "approval_reconcile", SyncJobLog.status == "success",
            SyncJobLog.trigger == "schedule"))
        recent.extend(operating_numbers(db, provider, previous or operating_approvals.START, start))
        if previous and previous < start:
            # 费用支付申请由经营报表拉取，早于其统计起点的停机缺口也要补齐。
            vehicle_gap, _ = _vehicle_numbers(db, provider, previous, start, (vehicles.USE, vehicles.ADMIN))
            if previous < operating_approvals.START:
                earlier, _ = _vehicle_numbers(db, provider, previous, min(start, operating_approvals.START), (vehicles.PAYMENT,))
                vehicle_gap.update(earlier)
    pending = db.scalars(select(SyncWecomApproval.sp_no).where(SyncWecomApproval.dispatch_status == 0,
                         SyncWecomApproval.template_key.in_(LEDGER_KEYS))
                         .order_by(SyncWecomApproval.updated_at, SyncWecomApproval.id).limit(100))
    # 工单审批无需分发财务台账。持续复查在途单，也补齐旧记录未保存的节点时间。
    approval = SyncWecomApproval
    order_pending = set(db.scalars(
        select(approval.sp_no).where(
            approval.sp_name == technical_order_source.TEMPLATE_NAME,
            or_(approval.status == 1, and_(
                approval.status == 2,
                approval.detail[technical_order_source.DETAIL_KEY]["checked_at"].as_string().is_(None),
            )),
        ).order_by(approval.updated_at, approval.id).limit(60)
    ))
    # 分开轮转，防止大量已通过的历史单挤占在途单复查名额。
    operating_base = select(approval.sp_no).where(
        approval.sp_name.in_(operating_approvals.TEMPLATES), approval.apply_time >= operating_approvals.START
    ).order_by(approval.updated_at, approval.id)
    operating = set(db.scalars(operating_base.where(approval.status == 1).limit(100)))
    operating.update(db.scalars(operating_base.where(approval.status == 2, or_(
        approval.detail["operating_checked_at"].as_string().is_(None),
        approval.updated_at < utcnow() - timedelta(days=1),
    )).limit(50)))
    vehicle_pending = _vehicle_queue(db)
    sp_nos = list(dict.fromkeys([*recent, *pending, *sorted(order_pending | operating | vehicle_pending), *vehicle_gap]))
    known = {r.sp_no: r for r in db.scalars(select(SyncWecomApproval).where(SyncWecomApproval.sp_no.in_(sp_nos)))}
    added = retried = revisited = 0
    vehicle_failure = None
    for sp in sp_nos:
        r = known.get(sp)
        if sp in vehicle_pending or sp in vehicle_gap or (r and r.status != 7 and vehicles.parse(r)):
            if r and (r.status == 7 or not vehicles.parse(r)):
                continue
            try:
                a, checked = _vehicle_detail(provider, sp)
                if sp in vehicle_gap and _with_terminal_context(a, r).template_id not in vehicle_gap[sp]:
                    continue
                _, outcome = _store_vehicle(db, a, checked)
                db.commit()
                added += outcome == "added"
                revisited += outcome == "updated"
            except WeComApiError as exc:
                # 单张旧单失去权限不应阻塞后续审批。保留原快照，并在任务结束时明确标记失败。
                vehicle_failure = vehicle_failure or _vehicle_error(exc)
            except httpx.HTTPError:
                vehicle_failure = vehicle_failure or BizError(50201, "车辆审批请求暂时失败，请检查网络")
            continue
        if r and sp not in order_pending and sp not in operating and (r.dispatch_status in (2, 3) or
                                             (r.dispatch_status == 1 and r.template_key not in LEDGER_KEYS)):
            continue
        added += r is None
        retried += r is not None and r.dispatch_status != 1
        revisited += r is not None and r.dispatch_status == 1
        ingest(db, sp, via="reconcile", provider=provider)
    if vehicle_failure:
        raise vehicle_failure
    return {"rows": added + retried, "message": f"拉取 {len(sp_nos)} 单，补登 {added}，重试 {retried}，复核 {revisited}"}


def manual_retry(db: Session, sp_no: str) -> SyncWecomApproval:
    rec = db.scalar(select(SyncWecomApproval).where(SyncWecomApproval.sp_no == sp_no))
    if rec and rec.dispatch_status == 2 and not rec.dispatched_at:
        rec.dispatch_status, rec.retry_count = 0, 0
        db.flush()
    return ingest(db, sp_no, via="manual")
