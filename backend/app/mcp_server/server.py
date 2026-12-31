"""MCP Server（FR-10）：Streamable HTTP（/mcp）+ 个人 Access Token 鉴权 + 角色校验 + 热配置 + 审计 + 限流。

- 鉴权：Authorization: Bearer <jcmcp_...>，库内只存 sha256；无/错/停用账号令牌 → HTTP 401 并审计（unauthorized）
- 工具注册表 mcp_tool：enabled / allowed_roles（角色码或部门码，["*"] 全员）每次调用实时读取，热生效
- 越权 → 结构化错误 + 审计（denied）；单用户 60 次/分钟 → 友好错误（rate_limited）
- 产出文件以 1h 签名链接返回
- 每个工具的实现复用工作台服务层，保证与页面/报表数字一致
"""
import json
import logging
import time
from collections import defaultdict, deque
from datetime import date
from typing import Any

import anyio
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from sqlalchemy import select

from app.core.audit import mask
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import build_principal
from app.core.response import BizError, encode
from app.core.security import hash_token
from app.core.timeutil import utcnow
from app.models import LogMcpAudit, McpTool, SysUser
from app.core.operation_audit import recorded

log = logging.getLogger("mcp")

INSTRUCTIONS = (
    "你正在使用「聚成数智统一工作台」。工具返回结构化 JSON：ok=true 时 data 为结果、files 为报表下载链接（1 小时有效），"
    "summary 为可直接转述给用户的中文摘要；ok=false 时 message 说明原因（如权限不足、参数缺失），请据此向用户澄清。"
    "金额单位为元；日期格式 YYYY-MM-DD；周格式 2026-W42；月份格式 2026-10。"
)

def _transport_security():
    """DNS 重绑定防护：允许的 Host 来自 PUBLIC_BASE_URL + 本机；MCP_ALLOWED_HOSTS 可追加（逗号分隔，支持 host:*）。"""
    from urllib.parse import urlparse

    from mcp.server.transport_security import TransportSecuritySettings
    host = urlparse(settings.public_base_url).hostname or "localhost"
    hosts = {host, f"{host}:*", "localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "testserver", "selftest",
             *filter(None, (h.strip() for h in settings.mcp_allowed_hosts.split(",")))}
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=sorted(hosts),
                                     allowed_origins=[settings.public_base_url.rstrip("/")])


mcp_server = FastMCP(name=settings.mcp_server_name, instructions=INSTRUCTIONS, stateless_http=True,
                     json_response=True, streamable_http_path="/", transport_security=_transport_security())

# ---- 工具元数据（种子写入 mcp_tool；注册表可在线调整） ----
TOOL_META: dict[str, dict] = {
    "ops.task_create": {"name": "运营月度任务安排", "roles": ["*"],
                        "desc": "按当前账号权限布置公司任务或提交本人计划，自动归入负责人月度表；本人计划必须经过部门和公司审核。"},
    "ops.task_review": {"name": "运营任务审核", "roles": ["*"],
                        "desc": "仅指定审核人可按部门、公司顺序审核最新任务版本，保留审核意见，禁止自审。"},
    "ops.project_status": {"name": "运营项目进展", "roles": ["*"],
                           "desc": "查询本人有权访问的运营项目、当前待办、负责人和节点反馈。"},
    "ops.task_feedback": {"name": "运营任务反馈", "roles": ["*"],
                          "desc": "对本人负责的运营任务提交简短进展，沿用项目成员权限并保留记录。"},
    "fin.daily_expense_report": {"name": "每日支出报表", "roles": ["CW", "ZB", "ADMIN"],
                                 "desc": "查询某日（默认昨日）或某项目的支出明细，生成每日支出报表文件并返回摘要。"},
    "fin.project_profit": {"name": "项目利润表", "roles": ["CW", "ZB", "ADMIN"],
                           "desc": "生成某周（默认上周）各项目利润表：收入、归集成本、毛利、毛利率，返回文件与摘要。"},
    "fin.bank_flow_sync": {"name": "银行流水同步核对", "roles": ["CW", "ADMIN"],
                           "desc": "解析最新银行流水文件（收件目录）并更新出纳日记账，返回数据核对报告（新增/重复/待核对与匹配建议）。"},
    "oa.pending_approvals": {"name": "我的审批", "roles": ["*"],
                             "desc": "查询我提交的企微审批单（submitted）或待处理事项（todo：审批中/待归集/自动登记失败），返回单号、事项、状态、金额。"},
    "crm.contract_register": {"name": "合同自动登记", "roles": ["YX", "ZB", "ADMIN"],
                              "desc": "读取审批通过的销售合同登记到合同台账（可指定审批单号，默认自动发现未登记的），返回登记结果与当月/年度业绩。"},
    "board.executive_daily": {"name": "经营晨报", "roles": ["ZB-01", "ZB-02", "ADMIN"],
                              "desc": "汇聚经营看板六板块指标生成经营晨报（文字 + 看板链接）。"},
    "board.compare": {"name": "经营对比分析", "roles": ["ZB-01", "ZB-02", "ADMIN"],
                      "desc": "对比两个月份的经营指标（回款完成率/回款/签约/商机），返回两期数值、变化与结论，用于『本月与上月回款完成率对比』。"},
    "kb.search": {"name": "知识库检索", "roles": ["*"],
                  "desc": "检索腾讯乐享企业知识库（制度/售前/方案模板/案例/资质/客服手册），返回片段与出处链接。"},
    "kb.bid_check": {"name": "标书合规检查", "roles": ["CP", "ADMIN"],
                     "desc": "对招标需求书与投标文件做合规性排查（资质/技术参数/商务/格式/★实质性条款），返回逐项整改清单与依据出处。"},
    "hr.attendance_summary": {"name": "考勤汇总", "roles": ["RS", "ADMIN"],
                              "desc": "读取某月考勤数据核对异常（迟到/早退/缺卡/旷工/请假/加班），返回考勤汇总表与人力分析摘要。"},
    "proj.milestone_update": {"name": "项目节点", "roles": ["XM", "ZB", "SC", "ADMIN"],
                              "desc": "查询或更新项目标准控制流程节点（深化设计/进度/采购/到货验收/终验），如『更新 XX 项目深化设计为已完成』。"},
    "cs.ticket_register": {"name": "客服工单登记", "roles": ["KF", "ADMIN"],
                           "desc": "一句话登记客户问题，自动分类、去重、关联相似历史工单并给出排查建议（含知识库出处）。"},
    "market.weekly_report": {"name": "重点项目周报", "roles": ["SC", "ZB", "ADMIN"],
                             "desc": "汇总本周（或指定周/月）重点项目周报：项目进度、合同与回款动态、风险，返回汇总稿与 docx 文件。"},
    # ---- U20 新增 7 个高价值安全只读 MCP 工具（统一走权限/限流/审计闭环） ----
    "jc_vehicle_summary": {"name": "车辆管理汇总", "roles": ["*"],
                           "desc": "查询当前账号权限范围内的车辆管理仪表盘、本月油费/维保费用及保险年检到期告警汇总（只读，校验 vehicles 权限）。"},
    "jc_tender_overview": {"name": "招投标项目概况", "roles": ["*"],
                           "desc": "查询招投标项目台账、中标/在跟概况与标书合规检查统计（只读，校验 tender 菜单权限）。"},
    "jc_finance_ledger_summary": {"name": "财务账套与收支台账汇总", "roles": ["*"],
                                  "desc": "按当前账号权限汇总指定期间的财务账套凭证、日记账收支台账及回款概况（只读，严格遵循 finance_data / collections 权限）。"},
    "jc_hikvision_patrol": {"name": "海康离线巡检态势", "roles": ["*"],
                            "desc": "查询海康视频离线巡检最新态势、区域分布、采集器状态与当前告警汇总（只读，校验 hikvision_monitor 权限）。"},
    "jc_kb_wiki_graph": {"name": "知识库双向链接图谱", "roles": ["*"],
                         "desc": "检索并汇总当前用户有权查看的知识库文档双向链接关系图谱、反向引用与枢纽文档（只读，严格隔离不可见文档）。"},
    "jc_xiaoju_brief": {"name": "小聚只读经营快报", "roles": ["*"],
                        "desc": "按当前用户角色与模块授权生成高管/部门视角只读经营快报（自动按已授权板块拼接，绝不越权读取未授权模块）。"},
    "jc_my_permissions": {"name": "我的权限与范围自检", "roles": ["*"],
                          "desc": "查询当前 MCP Token 持有人的角色、部门、可见菜单模块、数据范围与可调用 MCP 工具清单，便于外部 AI 自检权限边界。"},
}

_calls: dict[int, deque] = defaultdict(deque)


class ToolDenied(Exception):
    def __init__(self, outcome: str, message: str):
        super().__init__(message)
        self.outcome = outcome


def _rate_ok(user_id: int) -> bool:
    q, now_ = _calls[user_id], time.monotonic()
    while q and now_ - q[0] > 60:
        q.popleft()
    if len(q) >= settings.mcp_rate_limit_per_min:
        return False
    q.append(now_)
    return True


def _audit(db, user_id, tool, params, outcome, summary, cost_ms, ip):
    from app.core.operation_audit import current
    context = current.get()
    if context is not None:
        context.notes.append({"tool":tool,"outcome":outcome,"params":mask(encode(params)),
                              "summary":mask((summary or "")[:2000])})
    db.add(LogMcpAudit(user_id=user_id, tool_code=tool, params=mask(encode(params)), outcome=outcome,
                       result_summary=(summary or "")[:2000], cost_ms=cost_ms, client_ip=ip, called_at=utcnow()))
    db.commit()


_tool_db = __import__("contextvars").ContextVar("mcp_tool_db", default=None)


def _files(*files) -> list[dict]:
    from app.core.storage import file_brief
    from app.models import SysFile
    out = []
    db = _tool_db.get()
    own = db is None
    db = db or SessionLocal()
    try:
        for f in files:
            if isinstance(f, int):
                f = db.get(SysFile, f)
            if f is not None:
                b = file_brief(f, absolute=True)
                out.append({"filename": b["filename"], "url": b["url"], "expires_in": settings.file_link_ttl_seconds})
    finally:
        if own:
            db.close()
    return out


@recorded("mcp")
def _run(tool: str, ctx: Context, params: dict, impl) -> str:
    """统一包装：鉴权上下文 → 注册表/角色/限流校验 → 执行 → 审计 → JSON 结果。"""
    t0 = time.perf_counter()
    req = ctx.request_context.request
    uid = getattr(req.state, "mcp_user_id", None) if req is not None else None
    ip = req.client.host if req is not None and req.client else None
    db = SessionLocal()
    try:
        user = db.get(SysUser, uid) if uid else None
        if not user:
            _audit(db, None, tool, params, "unauthorized", "无有效令牌", 0, ip)
            return json.dumps({"ok": False, "message": "未认证：请在工作台「WorkBuddy 接入」页获取个人 Access Token"}, ensure_ascii=False)
        p = build_principal(user)
        if not p.workbench_enabled or user.status != 1 or user.is_deleted:
            raise ToolDenied("denied", "当前账号无法查看和使用工作台，请联系管理员单独配置权限")
        from app.core.operation_audit import bind_actor
        bind_actor(db, user)
        reg = db.scalar(select(McpTool).where(McpTool.tool_code == tool))
        if reg is None or not reg.enabled:
            raise ToolDenied("denied", f"工具 {tool} 已停用，请联系平台管理员")
        allowed = set(reg.allowed_roles or [])
        if "*" not in allowed and not p.is_admin and not (allowed & set(p.role_codes)) and p.dept_code not in allowed:
            raise ToolDenied("denied", f"你的角色（{'/'.join(r.name for r in user.roles)}）无权调用「{reg.name}」")
        if not _rate_ok(user.id):
            raise ToolDenied("rate_limited", f"调用过于频繁（上限 {settings.mcp_rate_limit_per_min} 次/分钟），请稍后再试")
        token = _tool_db.set(db)
        try:
            result = impl(db, p, **params)
        finally:
            _tool_db.reset(token)
        db.commit()
        result.setdefault("ok", True)
        _audit(db, user.id, tool, params, "ok", result.get("summary"), round((time.perf_counter() - t0) * 1000), ip)
        return json.dumps(encode(result), ensure_ascii=False)
    except ToolDenied as e:
        db.rollback()
        _audit(db, uid, tool, params, e.outcome, str(e), round((time.perf_counter() - t0) * 1000), ip)
        return json.dumps({"ok": False, "message": str(e)}, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        log.exception("mcp tool %s failed", tool)
        msg = getattr(e, "message", None) or str(e)
        _audit(db, uid, tool, params, "error", msg, round((time.perf_counter() - t0) * 1000), ip)
        return json.dumps({"ok": False, "message": f"执行失败：{msg}"}, ensure_ascii=False)
    finally:
        db.close()


# =========================== 工具实现 ===========================
def _d(s: str | None, default: date | None = None) -> date | None:
    return date.fromisoformat(s) if s else default


def t_daily_expense(db, p, date: str | None = None, project_code: str | None = None):
    from datetime import timedelta

    from app.core.timeutil import today
    from app.services import report_service
    d = _d(date, today() - timedelta(days=1))
    rpt = report_service.generate(db, "daily_expense", d.isoformat(), trigger="mcp", user_id=p.id)
    m = rpt.metrics or {}
    count = m.get("expense_count", 0) + m.get("flow_count", 0)
    data = {"date": d, "total": m.get("total"), "count": count, "expense_total": m.get("expense_total"),
            "flow_total": m.get("flow_total"), "by_dept": m.get("by_dept"),
            "by_project": m.get("by_project")}
    if project_code:
        data["project"] = next((x for x in (m.get("by_project") or []) if x.get("project_code") == project_code), None)
        data["items"] = [x for x in (m.get("items") or []) if x.get("project_code") == project_code]
    summary = (f"{d} 支出合计 ¥{float(m.get('total') or 0):,.2f}（报销 {m.get('expense_count', 0)} 笔 "
               f"¥{float(m.get('expense_total') or 0):,.2f}，公户及项目成本 {m.get('flow_count', 0)} 笔 ¥{float(m.get('flow_total') or 0):,.2f}）")
    if project_code:
        pj = data.get("project") or {}
        summary += f"；其中项目 {project_code} ¥{float(pj.get('amount') or 0):,.2f}"
    return {"summary": summary, "data": data, "files": _files(*(rpt.file_ids or []))}


def t_project_profit(db, p, week: str | None = None):
    from app.core.timeutil import last_week
    from app.services import report_service
    from app.services.project_service import visible_query
    from app.models import BizProject
    wk = week or last_week()
    codes = list(db.scalars(visible_query(p).with_only_columns(BizProject.project_code)))
    if not codes:
        return {"summary": "当前没有已加入团队的项目可生成利润表。", "data": {"rows": []}, "files": []}
    rpt = report_service.generate(db, "weekly_profit", wk, trigger="mcp", user_id=p.id, project_codes=codes)
    m = rpt.metrics or {}
    t = m.get("totals") or {}
    gm = t.get("gross_margin")
    summary = (f"{wk} 项目利润表：{len(m.get('rows') or [])} 个项目，累计收入 ¥{float(t.get('income') or 0):,.0f}，"
               f"成本 ¥{float(t.get('cost') or 0):,.0f}，毛利 ¥{float(t.get('gross_profit') or 0):,.0f}"
               f"（毛利率 {float(gm) * 100:.1f}%）" if gm is not None else f"{wk} 项目利润表已生成")
    return {"summary": summary, "data": m, "files": _files(*(rpt.file_ids or []))}


def t_bank_flow_sync(db, p, file_date: str | None = None):
    from sqlalchemy import func

    from app.integration.bankflow import parser
    from app.models import FinBankFlow
    res = parser.auto_parse_dir(db) or {}
    db.commit()
    imports = [x for x in (res.get("reports") or []) if hasattr(x, "filename")] if isinstance(res, dict) else list(res)
    q = select(FinBankFlow).where(FinBankFlow.match_status == 0)
    if file_date:
        q = q.where(FinBankFlow.trade_date == _d(file_date))
    pending = db.scalars(q.order_by(FinBankFlow.trade_date.desc())).all()
    suggestions = []
    try:
        from app.services import reconcile_service
        for f in pending[:20]:
            s = reconcile_service.suggest(db, f)
            if s:
                suggestions.append({"flow_id": f.id, "amount": f.amount, "counterparty": f.counterparty, "best": s[0]})
    except (ImportError, AttributeError):
        pass
    rep = [{"filename": i.filename, "total": i.total_rows, "inserted": i.inserted_rows, "duplicate": i.duplicate_rows,
            "errors": i.error_rows} for i in imports]
    if isinstance(res, dict):
        for r in res.get("reports") or []:
            if isinstance(r, dict):
                rep.append({"filename": r.get("file"), "total": r.get("inserted", 0) + r.get("duplicate", 0) + r.get("errors", 0),
                            "inserted": r.get("inserted", 0), "duplicate": r.get("duplicate", 0), "errors": r.get("errors", 0)})
    total_in = sum(f.amount for f in pending if f.direction == 1)
    total_out = sum(f.amount for f in pending if f.direction == 2)
    journal_today = db.scalar(select(func.count()).select_from(FinBankFlow).where(FinBankFlow.match_status != 0,
                                                                                    FinBankFlow.matched_at.is_not(None)))
    summary = (f"本次解析文件 {len(rep)} 个（新增 {sum(r['inserted'] for r in rep)} 条、重复 {sum(r['duplicate'] for r in rep)} 条）；"
               f"当前待核对流水 {len(pending)} 条（收 ¥{total_in:,.2f} / 支 ¥{total_out:,.2f}），"
               f"其中 {len(suggestions)} 条有匹配建议，请在工作台「流水核对」确认后自动记入日记账。")
    return {"summary": summary, "data": {"imports": rep, "pending": [
        {"id": f.id, "date": f.trade_date, "direction": "收" if f.direction == 1 else "支", "amount": f.amount,
         "counterparty": f.counterparty, "summary": f.summary} for f in pending[:50]], "suggestions": suggestions,
        "matched_total": journal_today, "workbench": settings.public_base_url + "/flows"}}


def t_pending_approvals(db, p, type: str = "submitted", template: str | None = None):
    from app.models import BizExpenseReport, SyncWecomApproval
    q = select(SyncWecomApproval).where(SyncWecomApproval.applicant_userid == p.user.wecom_userid)
    if template:
        q = q.where(SyncWecomApproval.template_key == template)
    if type == "todo":
        q = q.where((SyncWecomApproval.status == 1) | (SyncWecomApproval.dispatch_status == 2))
    rows = db.scalars(q.order_by(SyncWecomApproval.apply_time.desc()).limit(30)).all()
    st = {1: "审批中", 2: "已通过", 3: "已驳回", 4: "已撤销"}
    ds = {0: "待处理", 1: "已登记", 2: "登记失败待人工", 3: "无需登记"}
    items = []
    for r in rows:
        f = (r.detail or {}).get("fields", {})
        amount = f.get("合同金额") or f.get("报销金额") or f.get("预计金额")
        items.append({"sp_no": r.sp_no, "type": r.sp_name, "status": st.get(r.status), "register": ds.get(r.dispatch_status),
                      "target": r.dispatch_target, "amount": amount, "apply_time": r.apply_time, "received_via": r.received_via,
                      "subject": f.get("合同名称") or f.get("报销事由") or f.get("商机名称")})
    pending_alloc = []
    if type == "todo":
        pending_alloc = [{"approval_no": e.approval_no, "amount": e.amount, "category": e.category,
                          "note": "所属项目无法匹配，待财务补充归集"}
                         for e in db.scalars(select(BizExpenseReport).where(BizExpenseReport.applicant_id == p.id,
                                                                            BizExpenseReport.status == 2))]
    summary = f"共 {len(items)} 张审批单" + (f"，{len(pending_alloc)} 张报销待归集" if pending_alloc else "")
    return {"summary": summary, "data": {"items": items, "pending_allocation": pending_alloc}}


def t_contract_register(db, p, approval_no: str | None = None):
    from app.core.timeutil import today
    from app.models import BizContract, SyncWecomApproval
    from app.services import business_record_access, dispatch_service
    scope = business_record_access.contract_scope(BizContract.owner_id, p)
    before = set(db.scalars(select(BizContract.contract_no)).all())
    if approval_no:
        rec = dispatch_service.manual_retry(db, approval_no)
        results = [{"sp_no": rec.sp_no, "status": rec.dispatch_status, "contract_no": rec.dispatch_target, "error": rec.error_msg}]
    else:
        dispatch_service.reconcile(db, hours=72)
        db.commit()
        results = [{"sp_no": r.sp_no, "status": r.dispatch_status, "contract_no": r.dispatch_target, "error": r.error_msg}
                   for r in db.scalars(select(SyncWecomApproval).where(SyncWecomApproval.template_key == "contract",
                                                                       SyncWecomApproval.dispatch_status == 2))]
    new = [c for c in db.scalars(select(BizContract).where(BizContract.contract_no.not_in(before), scope))] if before else []
    T = today()
    from app.core.timeutil import month_range
    from app.services import business_workbook, workbook_metrics
    wb = business_workbook.configured_source(db)
    if wb is not None:
        ms, _ = month_range(ref=T)
        sales = business_workbook.visible_performance_rows(db, wb, p)
        month = workbook_metrics.contract_metrics(wb, ms, T, rows=sales)["amount"] or 0
        year = workbook_metrics.contract_metrics(wb, date(T.year, 1, 1), T, rows=sales)["amount"] or 0
    else:
        from sqlalchemy import extract, func
        month = db.scalar(select(func.coalesce(func.sum(BizContract.amount), 0)).where(
            BizContract.is_deleted.is_(False), scope, extract("year", BizContract.sign_date) == T.year,
            extract("month", BizContract.sign_date) == T.month))
        year = db.scalar(select(func.coalesce(func.sum(BizContract.amount), 0)).where(
            BizContract.is_deleted.is_(False), scope, extract("year", BizContract.sign_date) == T.year))
    summary = (f"新登记合同 {len(new)} 份" + ("：" + "、".join(f"{c.contract_no}（{c.customer_name} ¥{c.amount:,.0f}）" for c in new) if new else "")
               + f"；当月签约 ¥{month:,.0f}，年度累计 ¥{year:,.0f}")
    fails = [r for r in results if r["status"] == 2]
    if fails:
        summary += f"；{len(fails)} 张登记失败待人工处理：" + "；".join(f"{r['sp_no']} {r['error']}" for r in fails[:3])
    return {"summary": summary, "data": {"registered": [{"contract_no": c.contract_no, "customer": c.customer_name,
                                                         "amount": c.amount, "sign_date": c.sign_date,
                                                         "approval_no": c.source_approval_no} for c in new],
                                         "results": results, "month_sign": month, "year_sign": year}}


def t_executive_daily(db, p, date: str | None = None):
    from app.core.timeutil import today
    from app.services import board_service
    from app.services.business_workbook import active_source
    active_source(db, p, "board")
    d = _d(date, today())
    r = board_service.build_morning_report(db, d, uploader_id=p.id, principal=p)
    return {"summary": r.get("text_markdown"), "data": r.get("summary"), "board_url": settings.public_base_url + "/board",
            "files": _files(r["image_file"]) if r.get("image_file") else []}


def t_compare(db, p, metric: str = "payment_rate", a: str | None = None, b: str | None = None):
    from app.core.timeutil import month_of, prev_month, today
    from app.services import board_service
    from app.services.business_workbook import active_source
    active_source(db, p, "board")
    a = a or month_of(today())
    b = b or prev_month(a)
    r = board_service.compare(db, metric, a, b, principal=p)
    return {"summary": r.get("conclusion"), "data": r}


def t_kb_search(db, p, query: str, category: str | None = None):
    from app.services import kb_service
    hits = kb_service.search(db, query, category=category, limit=6, viewer=p)
    summary = f"找到 {len(hits)} 条相关内容" + ("：" + "；".join(f"《{h['title']}》" for h in hits[:3]) if hits else "，可换个关键词再试")
    return {"summary": summary, "data": [{**h, "snippet": h["snippet"].replace("<mark>", "").replace("</mark>", "")} for h in hits]}


def t_bid_check(db, p, file_url: str | None = None, requirement_url: str | None = None,
                bid_doc_id: int | None = None, tender_doc_id: int | None = None):
    """file_url / requirement_url 可传工作台文档 id、标题关键字或文件链接。"""
    from app.models import ProdTenderDoc
    from app.services import tender_service

    def resolve(ref, kind):
        if ref is None:
            return None
        s = str(ref)
        if s.isdigit():
            return int(s)
        if "files/" in s:
            fid = int(s.split("files/")[1].split("/")[0])
            doc = db.scalar(select(ProdTenderDoc).where(ProdTenderDoc.file_id == fid))
            return doc.id if doc else None
        doc = db.scalar(select(ProdTenderDoc).where(ProdTenderDoc.doc_type == kind, ProdTenderDoc.title.contains(s))
                        .order_by(ProdTenderDoc.id.desc()))
        return doc.id if doc else None

    tid = tender_doc_id or resolve(requirement_url, "tender")
    bid = bid_doc_id or resolve(file_url, "bid")
    if not tid or not bid:
        docs = db.scalars(select(ProdTenderDoc).order_by(ProdTenderDoc.id.desc()).limit(10)).all()
        return {"ok": False, "message": "请指定需求书与投标文件（可用文档 id 或标题关键字）。最近上传的文档：" +
                "；".join(f"[{d.id}]{'需求书' if d.doc_type == 'tender' else '投标文件' if d.doc_type == 'bid' else '资料'}《{d.title}》" for d in docs)}
    r = tender_service.bid_check(db, tid, bid, user_id=p.id, viewer=p)
    findings = r.get("findings", [])
    high = [f for f in findings if f.get("severity") == "高"]
    summary = f"共发现 {len(findings)} 项偏离/风险，其中高风险 {len(high)} 项" + (
        "：" + "；".join(f"{f.get('clause_no', '')} {f.get('deviation', '')}" for f in high[:5]) if high else "")
    files = _files(r["report_file_id"]) if r.get("report_file_id") else []
    return {"summary": summary, "data": r, "files": files}


def t_attendance(db, p, period: str | None = None):
    from app.core.timeutil import month_of, prev_month, today
    from app.services import hr_service
    period = period or prev_month(month_of(today()))
    hr_service.require_access(p, "attendance")
    r = hr_service.attendance_summary(db, period, viewer=p)
    f = r.get("file")
    return {"summary": r.get("analysis"), "data": {k: v for k, v in r.items() if k not in ("file",)},
            "files": _files(f["id"] if isinstance(f, dict) else f) if f else []}


def t_milestone(db, p, project_code: str, node_name: str | None = None, action: str = "query",
                status: str | int | None = None, finish_date: str | None = None, note: str | None = None):
    from app.services import project_service
    r = project_service.update_milestone(db, project_code=project_code, node_name=node_name, action=action,
                                         status=status, finish_date=_d(finish_date) if finish_date else None, note=note,
                                         operator=p, source="mcp")
    db.commit()
    return {"summary": r.get("summary") or r.get("message") or "已完成", "data": r}


def t_ticket(db, p, text: str | None = None, customer_name: str | None = None, problem: str | None = None,
             channel: str | None = None, device: str | None = None):
    from app.services import cs_service
    if not p.has_menu("service") or not p.can("ticket:write"):
        raise ToolDenied("denied", "无权登记客服工单")
    payload = text or {"customer_name": customer_name, "problem_desc": problem, "channel": channel or "企微", "device": device}
    r = cs_service.register_ticket(db, payload, p.user)
    db.commit()
    return {"summary": r.get("summary") or f"已登记工单 {r.get('ticket_no')}", "data": r}


def t_market_weekly(db, p, period_type: str = "weekly", period: str | None = None):
    from app.core.timeutil import month_of, today, week_no
    from app.services import market_service
    period = period or (week_no(today()) if period_type == "weekly" else month_of(today()))
    r = market_service.build_market_report(db, period_type, period, user_scope=p, trigger="mcp", created_by=p.id)
    f = r.get("file") or r.get("file_id")
    return {"summary": r.get("text") or r.get("summary"), "data": {k: v for k, v in r.items() if k not in ("file",)},
            "files": _files(f["id"] if isinstance(f, dict) else f) if f else []}


# ---- 注册（显式参数签名，供 WorkBuddy 生成调用参数） ----
def t_ops_status(db, p, project_id: int | None = None, task_id: int | None = None,
                 month: str | None = None, owner_id: int | None = None):
    from app.services import operations_service as ops
    if month:
        from app.services.operations_plans import monthly
        result = monthly(db, p, month, owner_id, project_id)
        stats = result["stats"]
        return {"data": result, "summary": f"{month} 月度任务：已生效 {stats['total']} 项，已完成 {stats['done']} 项（按时 {stats['on_time']}，逾期完成 {stats['late_done']}），未完成 {stats['pending']} 项。"}
    if task_id:
        result = ops.task_detail(db, p, task_id)
        return {"data": result, "summary": f"{result['title']}：{result['owner_name']}，{ops.STATUS_LABELS[result['status']]} {result['progress']}%"}
    if project_id:
        result = ops.brief(db, p, project_id)
        return {"data": result, "summary": result["text"]}
    result = ops.list_projects(db, p)
    return {"data": result, "summary": f"可访问 {len(result['items'])} 个运营项目，当前待办 {len(result['todos'])} 项。"}


def t_ops_feedback(db, p, task_id: int, content: str, status: str, progress: int | None = None,
                   next_step: str = "", completed_node_ids: list[int] | None = None, incomplete_reason: str = "",
                   node_id: int | None = None, expected_revision: int | None = None):
    from app.schemas.operations import FeedbackIn
    from app.services import operations_service as ops
    body = FeedbackIn(content=content, status=status, progress=progress, next_step=next_step,
                      completed_node_ids=completed_node_ids or [], incomplete_reason=incomplete_reason,
                      node_id=node_id, expected_revision=expected_revision)
    ops.feedback(db, p, task_id, body)
    db.commit()
    return {"data": ops.task_detail(db, p, task_id), "summary": "进展反馈已保存。"}


def t_ops_create(db, p, project_id: int, title: str, owner_id: int, due_date: str,
                 source: str = "company", plan_month: str | None = None, description: str = "",
                 cadence: str = "daily", department_reviewer_id: int | None = None,
                 company_reviewer_id: int | None = None, nodes: list[dict] | None = None, feedback_due_at: str | None = None):
    from app.schemas.operations import TaskIn
    from app.services import operations_service as ops
    body = TaskIn(title=title, owner_id=owner_id, due_date=due_date, source=source, plan_month=plan_month,
                  description=description, cadence=cadence, department_reviewer_id=department_reviewer_id,
                  company_reviewer_id=company_reviewer_id, nodes=nodes or [], feedback_due_at=feedback_due_at)
    task = ops.create_task(db, p, project_id, body)
    db.commit()
    return {"data": ops.task_detail(db, p, task.id), "summary": "公司任务已发布并进入月度表。" if source == "company" else "本人任务已提交，等待部门审核。"}


def t_ops_review(db, p, task_id: int, decision: str, comment: str, expected_revision: int):
    from app.schemas.operations import ReviewIn
    from app.services import operations_plans as plans, operations_service as ops
    task = plans.review_task(db, p, task_id, ReviewIn(decision=decision, comment=comment, expected_revision=expected_revision))
    db.commit()
    return {"data": ops.task_detail(db, p, task.id), "summary": "本级审核结果已保存，请查看当前审核状态。"}


# =========================== U20 新增 7 个高价值安全只读工具实现 ===========================
def t_jc_vehicle_summary(db, p, start: str | None = None, end: str | None = None, vehicle_id: int | None = None):
    """车辆管理仪表盘与本月油费/维保汇总（只读，校验 vehicles 权限）。"""
    from decimal import Decimal
    from app.core.deps import owner_scope
    from app.models import HrVehicle, HrVehicleEvent
    from app.services import vehicle_report, vehicle_service

    if not (p.is_admin or p.has_section("hr", "vehicles")):
        raise ToolDenied("denied", "无权查看车辆管理汇总（缺少 vehicles 权限）")

    start_d = _d(start)
    end_d = _d(end)
    if p.has_section("hr", "vehicles"):
        dash = vehicle_report.dashboard(db, p, start=start_d, end=end_d, vehicle_id=vehicle_id)
        totals = dash.get("totals") or {}
        fleet = dash.get("vehicles") or []
        alerts = dash.get("alerts") or []
        expense_total = float(totals.get("expense_total") or 0)
        fuel_amount = float(totals.get("fuel_amount") or 0)
        repair_amount = float(totals.get("repair_amount") or 0)
        service_amount = float(totals.get("service_amount") or 0)
        use_count = int(totals.get("use_count") or 0)
        data = {
            "start": dash.get("start"),
            "end": dash.get("end"),
            "vehicle_count": len(fleet),
            "active_vehicles": sum(1 for v in fleet if v.get("active")),
            "totals": totals,
            "alerts_count": len(alerts),
            "alerts": alerts[:20],
            "fleet": [
                {
                    "id": v.get("id"),
                    "plate": v.get("plate"),
                    "model": v.get("model"),
                    "keeper_name": v.get("keeper_name"),
                    "active": v.get("active"),
                    "odometer": v.get("odometer"),
                }
                for v in fleet[:50]
            ],
        }
    else:
        s_day, e_day = vehicle_report.period(start_d, end_d)
        q = select(HrVehicle).where(owner_scope(HrVehicle.keeper_id, p))
        if vehicle_id is not None:
            q = q.where(HrVehicle.id == vehicle_id)
        vehicles = list(db.scalars(q.order_by(HrVehicle.active.desc(), HrVehicle.plate)).all())
        v_ids = [v.id for v in vehicles]
        events = list(
            db.scalars(
                select(HrVehicleEvent).where(
                    HrVehicleEvent.vehicle_id.in_(v_ids),
                    HrVehicleEvent.occurred_on.between(s_day, e_day),
                )
            ).all()
        ) if v_ids else []
        fuel_amt = sum((e.amount for e in events if e.kind == "fuel"), Decimal("0"))
        repair_amt = sum((e.amount for e in events if e.kind == "repair"), Decimal("0"))
        service_amt = sum((e.amount for e in events if e.kind == "service"), Decimal("0"))
        total_amt = sum((e.amount for e in events), Decimal("0"))
        expense_total, fuel_amount, repair_amount, service_amount = (
            float(total_amt), float(fuel_amt), float(repair_amt), float(service_amt)
        )
        use_count = 0
        alerts = []
        data = {
            "start": s_day,
            "end": e_day,
            "vehicle_count": len(vehicles),
            "active_vehicles": sum(1 for v in vehicles if v.active),
            "totals": {
                "expense_total": total_amt,
                "fuel_amount": fuel_amt,
                "repair_amount": repair_amt,
                "service_amount": service_amt,
                "event_count": len(events),
            },
            "alerts_count": 0,
            "alerts": [],
            "fleet": [vehicle_service.describe(db, v) for v in vehicles[:50]],
        }

    maint_amount = repair_amount + service_amount
    summary = (
        f"车辆统计（{data['start']} 至 {data['end']}）：共 {data['vehicle_count']} 辆（启用 {data['active_vehicles']} 辆），"
        f"合计费用 ¥{expense_total:,.2f}（油费 ¥{fuel_amount:,.2f}，维保费 ¥{maint_amount:,.2f}），"
        f"用车申请 {use_count} 次，到期提醒 {len(alerts)} 项。"
    )
    return {"summary": summary, "data": data}


def t_jc_tender_overview(db, p, keyword: str | None = None, limit: int = 20):
    """招投标项目台账与中标/在跟概况（只读，校验 tender 菜单权限）。"""
    from decimal import Decimal
    from app.models import BizProject, ProdBidCheck, ProdGeneration, ProdTenderDoc
    from app.services import project_service, tender_service

    if not (p.is_admin or p.has_menu("tender")):
        raise ToolDenied("denied", "无权查看招投标概况（缺少 tender 菜单权限）")

    lim = max(1, min(int(limit or 20), 100))
    can_view_pipeline = p.is_admin or p.has_menu("tender_projects") or p.has_menu("projects")
    pipeline_items = (
        project_service.list_projects(db, p, keyword=keyword, scope="pipeline") if can_view_pipeline else []
    )
    following = [x for x in pipeline_items if x.get("status") == 1]
    won_in_progress = [x for x in pipeline_items if x.get("status") == 2]

    delivered_count = 0
    if p.is_admin or p.has_menu("projects"):
        from sqlalchemy import func
        delivered_count = int(
            db.scalar(
                select(func.count()).select_from(
                    project_service.visible_query(p).where(BizProject.status.in_((3, 4, 5))).subquery()
                )
            )
            or 0
        )

    doc_q = select(ProdTenderDoc)
    if keyword:
        doc_q = doc_q.where(ProdTenderDoc.title.ilike(f"%{keyword}%"))
    docs = list(db.scalars(doc_q.order_by(ProdTenderDoc.id.desc()).limit(200)).all())
    doc_counts = {"tender": 0, "bid": 0, "material": 0}
    for d in docs:
        if d.doc_type in doc_counts:
            doc_counts[d.doc_type] += 1

    checks = [
        c
        for c in db.scalars(select(ProdBidCheck).order_by(ProdBidCheck.id.desc()).limit(100)).all()
        if tender_service.can_read_result(db, p, c)
    ]
    high_risk_total = sum(
        sum(1 for f in (c.findings or []) if isinstance(f, dict) and f.get("severity") == "高")
        for c in checks
    )
    gens = [
        g
        for g in db.scalars(select(ProdGeneration).order_by(ProdGeneration.id.desc()).limit(100)).all()
        if tender_service.can_read_result(db, p, g)
    ]

    budget_total = sum((Decimal(str(x.get("budget_amount") or 0)) for x in pipeline_items), Decimal("0"))
    contract_total = sum((Decimal(str(x.get("contract_amount") or 0)) for x in pipeline_items), Decimal("0"))

    data = {
        "pipeline_accessible": can_view_pipeline,
        "pipeline_total": len(pipeline_items),
        "following_count": len(following),
        "won_active_count": len(won_in_progress),
        "delivered_won_count": delivered_count,
        "budget_total": budget_total,
        "contract_total": contract_total,
        "projects": [
            {
                "project_code": x.get("project_code"),
                "name": x.get("name"),
                "customer_name": x.get("customer_name"),
                "business_line": x.get("business_line"),
                "status": x.get("status"),
                "status_text": x.get("status_text"),
                "budget_amount": x.get("budget_amount"),
                "contract_amount": x.get("contract_amount"),
                "bid_deadline": x.get("bid_deadline"),
                "owner_name": x.get("owner_name"),
            }
            for x in pipeline_items[:lim]
        ],
        "tender_docs": {
            "total": len(docs),
            **doc_counts,
            "bid_checks_count": len(checks),
            "bid_checks_high_risks": high_risk_total,
            "generations_count": len(gens),
        },
    }
    summary = (
        f"招投标概况：在跟/筹备项目 {len(following)} 个、中标在建 {len(won_in_progress)} 个"
        f"（累计预算 ¥{float(budget_total):,.0f}，已签合同 ¥{float(contract_total):,.0f}）；"
        f"标书库共 {len(docs)} 份文档（需求书 {doc_counts['tender']}、投标文件 {doc_counts['bid']}），"
        f"合规检查 {len(checks)} 次（高风险 {high_risk_total} 项）。"
    )
    return {"summary": summary, "data": data}


def t_jc_finance_ledger_summary(db, p, period: str | None = None):
    """财务账套与收支台账汇总（只读，严格遵循 finance_data / collections 权限）。"""
    from decimal import Decimal
    from sqlalchemy import func
    from app.core.timeutil import month_range, today
    from app.models import FinLedgerEntry, FinVoucher, SyncLemonBatch
    from app.services import collection_service, finance_ledger_fields as flf, invoice_register

    has_fin_data = p.has_menu("finance_data")
    has_collections = p.has_menu("collections")
    if not (has_fin_data or has_collections):
        raise ToolDenied("denied", "无权查看财务账套与收支台账汇总（缺少 finance_data 或 collections 权限）")

    per = (period or today().strftime("%Y-%m")).strip()
    if len(per) != 7 or per[4] != "-":
        raise BizError(40001, "period 格式应为 YYYY-MM")
    start_d, end_d = month_range(per)

    authorized_sections: list[str] = []
    result_data: dict[str, Any] = {"period": per, "authorized_sections": authorized_sections}
    summary_parts: list[str] = [f"{per} 财务账套与收支汇总"]

    if has_fin_data:
        authorized_sections.append("finance_data")
        debit_total = Decimal(
            db.scalar(
                select(func.coalesce(func.sum(FinVoucher.amount), 0)).where(
                    FinVoucher.voucher_date.between(start_d, end_d), FinVoucher.direction == 1
                )
            )
            or 0
        )
        credit_total = Decimal(
            db.scalar(
                select(func.coalesce(func.sum(FinVoucher.amount), 0)).where(
                    FinVoucher.voucher_date.between(start_d, end_d), FinVoucher.direction == 2
                )
            )
            or 0
        )
        voucher_lines = int(
            db.scalar(
                select(func.count(FinVoucher.id)).where(FinVoucher.voucher_date.between(start_d, end_d))
            )
            or 0
        )
        latest_batch = db.scalar(
            select(SyncLemonBatch)
            .where(SyncLemonBatch.period == per)
            .order_by(SyncLemonBatch.id.desc())
            .limit(1)
        )

        # 仅汇总用户有读取权的财务收支账表
        readable_kinds = [k for k in flf.ACTIVE_KINDS if flf.can_read(p, k)]
        ledgers: dict[str, dict[str, Any]] = {}
        total_inflow = Decimal("0")
        total_outflow = Decimal("0")
        for kind in readable_kinds:
            if kind == "invoice" and (bound := invoice_register.sources(db)):
                current = invoice_register.listing(db, bound, per, "", "", "", 1, 0)
                amount = current["totals"]["inflow"]
                ledgers[kind] = {"label": flf.LEDGERS[kind].label, "count": current["total"],
                                 "inflow": amount, "outflow": Decimal("0")}
                total_inflow += amount
                continue
            cnt, inflow, outflow = db.execute(
                select(
                    func.count(FinLedgerEntry.id),
                    func.coalesce(func.sum(FinLedgerEntry.inflow), 0),
                    func.coalesce(func.sum(FinLedgerEntry.outflow), 0),
                ).where(
                    FinLedgerEntry.kind == kind,
                    FinLedgerEntry.period == per,
                    FinLedgerEntry.deleted_at.is_(None),
                )
            ).one()
            in_d, out_d = Decimal(inflow or 0), Decimal(outflow or 0)
            ledgers[kind] = {
                "label": flf.LEDGERS[kind].label,
                "count": int(cnt or 0),
                "inflow": in_d,
                "outflow": out_d,
            }
            total_inflow += in_d
            total_outflow += out_d

        result_data["finance_data"] = {
            "vouchers": {
                "line_count": voucher_lines,
                "debit_total": debit_total,
                "credit_total": credit_total,
                "balanced": debit_total == credit_total,
                "latest_sync_status": latest_batch.reconcile_status if latest_batch else None,
            },
            "ledgers": ledgers,
            "ledger_inflow_total": total_inflow,
            "ledger_outflow_total": total_outflow,
            "ledger_net_total": total_inflow - total_outflow,
        }
        summary_parts.append(
            f"凭证分录 {voucher_lines} 条（借 ¥{float(debit_total):,.2f} / 贷 ¥{float(credit_total):,.2f}），"
            f"已授权台账流入 ¥{float(total_inflow):,.2f}、流出 ¥{float(total_outflow):,.2f}"
        )

    if has_collections:
        authorized_sections.append("collections")
        receipts = collection_service.monthly_receipts(db, p, page=1, size=1)
        board = collection_service.board(
            db, p, year=start_d.year, basis="due", bucket="", keyword="", owner_id=None, state="open", page=1, size=5
        )
        all_outstanding = next((row["amount"] for row in board["totals"] if row["key"] == "all"), Decimal("0"))
        result_data["collections"] = {
            "scope": "all" if p.can_view_all_business else "owner",
            "month_period": receipts["period"],
            "month_received_amount": receipts["amount"],
            "month_received_count": receipts["count"],
            "open_items_count": board["total"],
            "outstanding_total": all_outstanding,
        }
        summary_parts.append(
            f"回款（{'全公司' if p.can_view_all_business else '本人负责'}）：本月实收 ¥{float(receipts['amount']):,.2f}"
            f"（{receipts['count']} 笔），待收余额 ¥{float(all_outstanding):,.2f}（{board['total']} 项）"
        )

    return {"summary": "；".join(summary_parts) + "。", "data": result_data}


def t_jc_hikvision_patrol(db, p, include_incidents: bool = True, limit: int = 10):
    """海康离线巡检最新态势与告警汇总（只读，校验 hikvision_monitor 权限）。"""
    from app.services import hikvision_collector, hikvision_monitor

    try:
        hikvision_monitor.require_view(db, p)
    except BizError as exc:
        raise ToolDenied("denied", exc.message) from exc

    lim = max(1, min(int(limit or 10), 50))
    try:
        ov = hikvision_monitor.overview(db, p)
        incidents = (
            hikvision_monitor.detail(db, p, "current", None, "", 1, lim)["items"]
            if include_incidents
            else []
        )
    except BizError as exc:
        raise ToolDenied("denied", exc.message) from exc

    col_status = hikvision_collector.status(db)
    feeds = ov.get("feeds") or {}
    cam_off = (feeds.get("camera") or {}).get("offline")
    enc_off = (feeds.get("encoder") or {}).get("offline")
    unrec_tot = (feeds.get("unrecorded") or {}).get("total")

    data = {
        **ov,
        "collector": col_status,
        "current_incidents": incidents,
    }
    summary = (
        f"海康巡检态势：监控点离线 {cam_off if cam_off is not None else '待更新'} 个，"
        f"编码设备离线 {enc_off if enc_off is not None else '待更新'} 个，"
        f"在线未录制 {unrec_tot if unrec_tot is not None else '待更新'} 个，"
        f"待核实 {ov.get('pending', 0)} 个，历史累计记录 {ov.get('history_count', 0)} 条。"
    )
    return {"summary": summary, "data": data}


def t_jc_kb_wiki_graph(db, p, query: str | None = None, category: str | None = None, max_nodes: int = 30):
    """知识库双向链接图谱摘要与检索（仅限当前用户有权查看的已发布文档）。"""
    import re
    from collections import Counter, defaultdict
    from app.models import KbDocument
    from app.services import kb_service

    if not p.has_menu("kb"):
        raise ToolDenied("denied", "无权访问知识库（缺少 kb 菜单权限）")

    lim = max(5, min(int(max_nodes or 30), 100))
    doc_q = select(KbDocument).where(KbDocument.status == "published").order_by(KbDocument.updated_at.desc(), KbDocument.id.desc())
    if category:
        doc_q = doc_q.where(KbDocument.category == category)
    all_published = list(db.scalars(doc_q.limit(500)).all())
    visible_docs = [d for d in all_published if kb_service.can_view(db, p, d)]

    by_id = {d.id: d for d in visible_docs}
    by_title = {d.title.strip().lower(): d.id for d in visible_docs if d.title}

    wiki_re = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
    link_id_re = re.compile(r"/kb/(?:docs/)?(\d+)")

    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[int, int, str]] = set()
    out_links: dict[int, set[int]] = defaultdict(set)
    backlinks: dict[int, set[int]] = defaultdict(set)

    # 1. 显式双向链接 [[标题]] 与 /kb/<id>（仅连接当前用户双端可见的文档）
    for doc in visible_docs:
        text_blob = doc.content_text or ""
        for raw_title in wiki_re.findall(text_blob):
            target_id = by_title.get(raw_title.strip().lower())
            if target_id and target_id != doc.id and (doc.id, target_id, "wikilink") not in seen_edges:
                seen_edges.add((doc.id, target_id, "wikilink"))
                edges.append({"source": doc.id, "target": target_id, "type": "wikilink"})
                out_links[doc.id].add(target_id)
                backlinks[target_id].add(doc.id)
        for raw_id in link_id_re.findall(text_blob):
            target_id = int(raw_id)
            if target_id in by_id and target_id != doc.id and (doc.id, target_id, "wikilink") not in seen_edges:
                seen_edges.add((doc.id, target_id, "wikilink"))
                edges.append({"source": doc.id, "target": target_id, "type": "wikilink"})
                out_links[doc.id].add(target_id)
                backlinks[target_id].add(doc.id)

    # 2. 共享标签知识图谱关联（补充显式双链之外的知识聚类）
    tag_index: dict[str, list[int]] = defaultdict(list)
    for doc in visible_docs:
        for tag in doc.tags or []:
            clean_tag = str(tag).strip()
            if clean_tag:
                tag_index[clean_tag].append(doc.id)
    for tag, ids in tag_index.items():
        if len(ids) < 2 or len(ids) > 25:
            continue
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = ids[i], ids[j]
                if (a, b, "shared_tag") not in seen_edges and len(edges) < 300:
                    seen_edges.add((a, b, "shared_tag"))
                    edges.append({"source": a, "target": b, "type": "shared_tag", "tag": tag})

    hits = kb_service.search(db, query, category=category, limit=6, viewer=p) if query else []
    hit_ids = {h["doc_id"] for h in hits if h.get("doc_id") in by_id}
    if query:
        q_low = query.strip().lower()
        for d in visible_docs:
            if q_low and (q_low in (d.title or "").lower() or any(q_low in str(t).lower() for t in (d.tags or []))):
                hit_ids.add(d.id)

    # 优先保留命中节点及其直接关联邻居，其余按度数排序截断至 max_nodes
    if hit_ids:
        selected_ids = set(hit_ids)
        for e in edges:
            if e["source"] in hit_ids:
                selected_ids.add(e["target"])
            elif e["target"] in hit_ids:
                selected_ids.add(e["source"])
        ordered_docs = [by_id[i] for i in selected_ids if i in by_id]
        ordered_docs.sort(key=lambda d: (d.id not in hit_ids, -(len(out_links[d.id]) + len(backlinks[d.id])), -d.id))
    else:
        ordered_docs = sorted(
            visible_docs,
            key=lambda d: (-(len(out_links[d.id]) + len(backlinks[d.id])), -d.id),
        )

    kept_docs = ordered_docs[:lim]
    kept_ids = {d.id for d in kept_docs}
    kept_edges = [e for e in edges if e["source"] in kept_ids and e["target"] in kept_ids]

    nodes = [
        {
            "id": d.id,
            "title": d.title,
            "category": d.category,
            "subcategory": d.subcategory,
            "tags": list(d.tags or []),
            "in_degree": len(backlinks[d.id]),
            "out_degree": len(out_links[d.id]),
            "backlink_ids": sorted(backlinks[d.id])[:20],
            "matched": d.id in hit_ids,
        }
        for d in kept_docs
    ]
    hubs = sorted(nodes, key=lambda n: (-(n["in_degree"] + n["out_degree"]), n["id"]))[:5]
    categories = dict(Counter(d.category for d in visible_docs))
    wikilink_count = sum(1 for e in edges if e["type"] == "wikilink")

    summary = (
        f"知识库图谱（仅含当前账号可见文档）：可见已发布文档 {len(visible_docs)} 篇，"
        f"双向链接 {wikilink_count} 条，关联边共 {len(edges)} 条"
        + (f"，关键词「{query}」命中 {len(hits)} 篇" if query else "")
        + "。"
    )
    return {
        "summary": summary,
        "data": {
            "stats": {
                "visible_docs": len(visible_docs),
                "shown_nodes": len(nodes),
                "total_edges": len(edges),
                "wikilink_edges": wikilink_count,
                "categories": categories,
            },
            "nodes": nodes,
            "edges": kept_edges,
            "hubs": [{"id": h["id"], "title": h["title"], "in_degree": h["in_degree"], "out_degree": h["out_degree"]} for h in hubs],
            "search_hits": [
                {**h, "snippet": h["snippet"].replace("<mark>", "").replace("</mark>", "")}
                for h in hits
            ],
        },
    }


def t_jc_xiaoju_brief(db, p, period: str | None = None):
    """生成当前用户视角的高管/部门只读经营快报（严格按已授权模块拼装）。"""
    from decimal import Decimal
    from sqlalchemy import func
    from app.core.timeutil import month_of, month_range, today
    from app.models import CsTicket
    from app.services import business_workbook, collection_service, operations_service, project_service, xiaoju_access

    if not xiaoju_access.can_access(p):
        raise ToolDenied("denied", "当前账号未开通小聚，无法生成经营快报")

    T = today()
    per = (period or month_of(T)).strip()
    if len(per) != 7 or per[4] != "-":
        raise BizError(40001, "period 格式应为 YYYY-MM")
    start_d, end_d = month_range(per)

    access_info = xiaoju_access.summary(db, p)
    sections: dict[str, Any] = {}
    lines: list[str] = [
        f"### 经营只读快报（{per}）",
        f"- 视角：{p.user.name}（{'、'.join(access_info['roles'])}｜默认范围：{access_info['scope_label']}）",
    ]

    # 1. 经营看板（仅限有权访问看板数据源的用户）
    if p.has_menu("board"):
        try:
            wb = business_workbook.configured_source(db)
            if wb is None or business_workbook.can_access_view(p, wb.config, "board"):
                from app.services import board_service
                sign = board_service.metric_value(db, "sign", per, principal=p)
                sign_amt, sign_cnt = sign["amount"], sign["count"]
                payment = board_service.metric_value(db, "payment", per, principal=p)
                pay_amt, target_sum, rate = payment["amount"], payment["target"], payment["rate"]
                sections["board"] = {
                    "period": per,
                    "month_sign_amount": sign_amt,
                    "month_sign_count": sign_cnt,
                    "month_payment_amount": pay_amt,
                    "month_payment_target": target_sum,
                    "payment_rate": rate,
                }
                rate_str = f"（达成率 {rate * 100:.1f}%）" if rate is not None else ""
                signed = f"{sign_cnt} 份 ¥{sign_amt:,.0f}" if sign_amt is not None else "待核实"
                paid = f"¥{pay_amt:,.0f}" if pay_amt is not None else "待核实"
                lines.append(f"- **经营看板**：{per} 签约 {signed}，回款 {paid}{rate_str}")
        except Exception:  # noqa: BLE001
            pass

    # 2. 回款概况（按负责人范围隔离）
    if p.has_menu("collections"):
        receipts = collection_service.monthly_receipts(db, p, page=1, size=1)
        board = collection_service.board(
            db, p, year=start_d.year, basis="due", bucket="", keyword="", owner_id=None, state="open", page=1, size=1
        )
        outstanding = next((row["amount"] for row in board["totals"] if row["key"] == "all"), Decimal("0"))
        sections["collections"] = {
            "scope": "all" if p.can_view_all_business else "owner",
            "month_received": receipts["amount"],
            "month_count": receipts["count"],
            "open_count": board["total"],
            "outstanding_total": outstanding,
        }
        lines.append(
            f"- **回款情况**：实收 ¥{float(receipts['amount']):,.0f}（{receipts['count']} 笔），待收 ¥{float(outstanding):,.0f}（{board['total']} 项）"
        )

    # 3. 运营项目与待办
    if p.has_menu("operations"):
        ops_data = operations_service.list_projects(db, p)
        sections["operations"] = {
            "projects_count": len(ops_data.get("items") or []),
            "todos_count": len(ops_data.get("todos") or []),
        }
        lines.append(
            f"- **运营项目**：可见项目 {sections['operations']['projects_count']} 个，当前待办 {sections['operations']['todos_count']} 项"
        )

    # 4. 项目进度与延期提醒
    if p.has_menu("projects") or p.has_menu("market"):
        projs = project_service.list_projects(db, p, scope="all")
        delayed_projects = sum(1 for x in projs if (x.get("delayed_nodes") or 0) > 0)
        key_count = sum(1 for x in projs if x.get("is_key"))
        sections["projects"] = {
            "total": len(projs),
            "key_projects": key_count,
            "delayed_projects": delayed_projects,
        }
        lines.append(
            f"- **项目交付**：可见项目 {len(projs)} 个（重点项目 {key_count} 个），存在延期节点项目 {delayed_projects} 个"
        )

    # 5. 客服工单
    if p.has_menu("service"):
        open_tickets = int(
            db.scalar(select(func.count(CsTicket.id)).where(CsTicket.status.in_((1, 2)))) or 0
        )
        sections["service"] = {"open_tickets": open_tickets}
        lines.append(f"- **客服工单**：待处理/排查中工单 {open_tickets} 单")

    # 6. 车辆提醒
    if p.has_section("hr", "vehicles"):
        from app.services import vehicle_report
        v_dash = vehicle_report.dashboard(db, p, start=start_d, end=end_d)
        v_tot = v_dash.get("totals") or {}
        sections["vehicles"] = {
            "vehicle_count": len(v_dash.get("vehicles") or []),
            "expense_total": v_tot.get("expense_total", Decimal("0")),
            "alerts_count": len(v_dash.get("alerts") or []),
        }
        lines.append(
            f"- **车辆管理**：{sections['vehicles']['vehicle_count']} 辆车，本月费用 ¥{float(v_tot.get('expense_total') or 0):,.2f}，到期告警 {sections['vehicles']['alerts_count']} 项"
        )

    return {
        "summary": "\n".join(lines),
        "data": {
            "period": per,
            "viewer": {
                "id": p.id,
                "name": p.user.name,
                "dept_code": p.dept_code,
                "roles": access_info["roles"],
                "data_scope": p.data_scope,
            },
            "covered_sections": list(sections.keys()),
            "sections": sections,
        },
    }


def t_jc_my_permissions(db, p):
    """查询当前 MCP Token 持有人的角色、可见模块、数据范围与可调用工具清单。"""
    from app.services import xiaoju_access

    access_info = xiaoju_access.summary(db, p)
    tools = list(db.scalars(select(McpTool).order_by(McpTool.id)).all())
    callable_tools = []
    for t in tools:
        allowed = set(t.allowed_roles or [])
        if t.enabled and ("*" in allowed or p.is_admin or bool(allowed & set(p.role_codes)) or p.dept_code in allowed):
            callable_tools.append({"tool_code": t.tool_code, "name": t.name})

    dept_name = p.user.department.name if p.user.department else None
    data = {
        "user": {
            "id": p.id,
            "wecom_userid": p.user.wecom_userid,
            "name": p.user.name,
            "dept_code": p.dept_code,
            "dept_name": dept_name,
            "position": p.user.position,
            "is_admin": p.is_admin,
        },
        "role_codes": list(p.role_codes),
        "roles": access_info["roles"],
        "data_scope": p.data_scope,
        "scope_label": access_info["scope_label"],
        "project_scope": access_info["project_scope"],
        "business_scope": access_info["business_scope"],
        "menu_keys": sorted(p.menus),
        "pages": access_info["pages"],
        "actions": access_info["actions"],
        "restricted_sources": access_info.get("restricted_sources", []),
        "business_views": access_info.get("business_views", []),
        "callable_tools_count": len(callable_tools),
        "callable_tools": callable_tools,
    }
    summary = (
        f"当前令牌持有人：{p.user.name}（{dept_name or '未分配部门'}｜角色：{'、'.join(access_info['roles'])}），"
        f"默认数据范围：{access_info['scope_label']}，项目范围：{access_info['project_scope']}，"
        f"经营负责人范围：{access_info['business_scope']}，可见模块 {len(access_info['pages'])} 个，"
        f"当前启用可调用 MCP 工具 {len(callable_tools)} 个。"
    )
    return {"summary": summary, "data": data}


def _register():
    async def ops_task_create(ctx: Context, project_id: int, title: str, owner_id: int, due_date: str,
                              source: str = "company", plan_month: str | None = None, description: str = "",
                              cadence: str = "daily", department_reviewer_id: int | None = None,
                              company_reviewer_id: int | None = None, nodes: list[dict] | None = None,
                              feedback_due_at: str | None = None) -> str:
        """用户明确要求安排任务后执行。先查询项目、团队与真实ID。source=company|self，due_date=YYYY-MM-DD，plan_month=YYYY-MM，cadence=daily|every_2_days|every_3_days|weekly|node。feedback_due_at 可选，须携带时区，如 2026-11-25T16:00:00+08:00；self需两位不同审核人。节点格式{name,due_date}。"""
        params = {"project_id": project_id, "title": title, "owner_id": owner_id, "due_date": due_date, "source": source,
                  "plan_month": plan_month, "description": description, "cadence": cadence,
                  "department_reviewer_id": department_reviewer_id, "company_reviewer_id": company_reviewer_id, "nodes": nodes,
                  "feedback_due_at": feedback_due_at}
        return await anyio.to_thread.run_sync(lambda: _run("ops.task_create", ctx, params, t_ops_create))

    async def ops_task_review(ctx: Context, task_id: int, decision: str, comment: str, expected_revision: int) -> str:
        """仅在当前用户明确要求审核时执行。先读task确认内容和revision。decision=approve|reject；必须提供审核意见及expected_revision，不能跳过审批或替别人批准。"""
        return await anyio.to_thread.run_sync(lambda: _run("ops.task_review", ctx, {"task_id": task_id, "decision": decision,
            "comment": comment, "expected_revision": expected_revision}, t_ops_review))
    async def ops_project_status(ctx: Context, project_id: int | None = None, task_id: int | None = None,
                                 month: str | None = None, owner_id: int | None = None) -> str:
        """不传 ID 时列出项目与待办；project_id 汇总项目；task_id 读取任务记录；month=YYYY-MM 读取月度任务，可按owner_id筛选。先查询取得 ID，不能猜测。"""
        return await anyio.to_thread.run_sync(lambda: _run("ops.project_status", ctx, {"project_id": project_id, "task_id": task_id, "month": month, "owner_id": owner_id}, t_ops_status))

    async def ops_task_feedback(ctx: Context, task_id: int, content: str, status: str, progress: int | None = None,
                                next_step: str = "", completed_node_ids: list[int] | None = None, incomplete_reason: str = "",
                                node_id: int | None = None, expected_revision: int | None = None) -> str:
        """仅在用户要求汇报时提交。先查询任务确认 ID、审核状态和节点；status: todo/doing/blocked/done。progress 可省略，按已完成节点更新。受阻或逾期未完成须提供 incomplete_reason。不得推断完成节点。"""
        return await anyio.to_thread.run_sync(lambda: _run("ops.task_feedback", ctx, {"task_id": task_id, "content": content,
            "status": status, "progress": progress, "next_step": next_step, "completed_node_ids": completed_node_ids,
            "incomplete_reason": incomplete_reason, "node_id": node_id, "expected_revision": expected_revision}, t_ops_feedback))

    async def fin_daily_expense_report(ctx: Context, date: str | None = None, project_code: str | None = None) -> str:
        """每日支出报表。date: YYYY-MM-DD（默认昨日）；project_code: 项目编码（可选，如 JC-XY-2026-001）"""
        return await anyio.to_thread.run_sync(lambda: _run("fin.daily_expense_report", ctx, {"date": date, "project_code": project_code}, t_daily_expense))

    async def fin_project_profit(ctx: Context, week: str | None = None) -> str:
        """每周项目利润表。week: ISO 周如 2026-W42（默认上周）"""
        return await anyio.to_thread.run_sync(lambda: _run("fin.project_profit", ctx, {"week": week}, t_project_profit))

    async def fin_bank_flow_sync(ctx: Context, file_date: str | None = None) -> str:
        """解析收件目录中的最新银行流水文件并返回核对报告。file_date: 只看某日的待核对流水（可选）"""
        return await anyio.to_thread.run_sync(lambda: _run("fin.bank_flow_sync", ctx, {"file_date": file_date}, t_bank_flow_sync))

    async def oa_pending_approvals(ctx: Context, type: str = "submitted", template: str | None = None) -> str:
        """我的审批。type: submitted（我提交的）| todo（待处理）；template: contract|expense|opportunity（可选）"""
        return await anyio.to_thread.run_sync(lambda: _run("oa.pending_approvals", ctx, {"type": type, "template": template}, t_pending_approvals))

    async def crm_contract_register(ctx: Context, approval_no: str | None = None) -> str:
        """合同登记。approval_no: 企微审批单号（可选，默认自动发现审批通过但未登记的合同）"""
        return await anyio.to_thread.run_sync(lambda: _run("crm.contract_register", ctx, {"approval_no": approval_no}, t_contract_register))

    async def board_executive_daily(ctx: Context, date: str | None = None) -> str:
        """经营晨报。date: YYYY-MM-DD（默认今日）"""
        return await anyio.to_thread.run_sync(lambda: _run("board.executive_daily", ctx, {"date": date}, t_executive_daily))

    async def board_compare(ctx: Context, metric: str = "payment_rate", a: str | None = None, b: str | None = None) -> str:
        """经营对比。metric: payment_rate（回款完成率）|payment|sign|opportunity；a/b: 月份 YYYY-MM（默认本月 vs 上月）"""
        return await anyio.to_thread.run_sync(lambda: _run("board.compare", ctx, {"metric": metric, "a": a, "b": b}, t_compare))

    async def kb_search(ctx: Context, query: str, category: str | None = None) -> str:
        """知识库检索。query: 关键词或问题；category: 制度|售前|方案模板|案例|资质|客服（可选）"""
        return await anyio.to_thread.run_sync(lambda: _run("kb.search", ctx, {"query": query, "category": category}, t_kb_search))

    async def kb_bid_check(ctx: Context, file_url: str | None = None, requirement_url: str | None = None,
                           bid_doc_id: int | None = None, tender_doc_id: int | None = None) -> str:
        """标书合规检查。file_url: 投标文件（文档 id/标题关键字/文件链接）；requirement_url: 招标需求书（同上）"""
        return await anyio.to_thread.run_sync(lambda: _run("kb.bid_check", ctx, {"file_url": file_url, "requirement_url": requirement_url,
                                                                                  "bid_doc_id": bid_doc_id, "tender_doc_id": tender_doc_id}, t_bid_check))

    async def hr_attendance_summary(ctx: Context, period: str | None = None) -> str:
        """考勤汇总。period: 月份 YYYY-MM（默认上月）"""
        return await anyio.to_thread.run_sync(lambda: _run("hr.attendance_summary", ctx, {"period": period}, t_attendance))

    async def proj_milestone_update(ctx: Context, project_code: str, node_name: str | None = None, action: str = "query",
                                    status: str | None = None, finish_date: str | None = None, note: str | None = None) -> str:
        """项目节点。project_code: 项目编码或项目名称关键字；action: query|update；status: 未开始|进行中|已完成|延期；finish_date: YYYY-MM-DD；note: 进展说明"""
        return await anyio.to_thread.run_sync(lambda: _run("proj.milestone_update", ctx, {"project_code": project_code, "node_name": node_name, "action": action,
                                                                                           "status": status, "finish_date": finish_date, "note": note}, t_milestone))

    async def cs_ticket_register(ctx: Context, text: str | None = None, customer_name: str | None = None,
                                 problem: str | None = None, channel: str | None = None, device: str | None = None) -> str:
        """客服工单登记。text: 一句话描述（如『登记客户 XX 学校反馈：教室大屏无信号』）；或分别传 customer_name/problem/channel/device"""
        return await anyio.to_thread.run_sync(lambda: _run("cs.ticket_register", ctx, {"text": text, "customer_name": customer_name, "problem": problem,
                                                                                        "channel": channel, "device": device}, t_ticket))

    async def market_weekly_report(ctx: Context, period_type: str = "weekly", period: str | None = None) -> str:
        """重点项目周报/月报。period_type: weekly|monthly；period: 2026-W43 或 2026-10（默认本周/本月）"""
        return await anyio.to_thread.run_sync(lambda: _run("market.weekly_report", ctx, {"period_type": period_type, "period": period}, t_market_weekly))

    async def jc_vehicle_summary(ctx: Context, start: str | None = None, end: str | None = None,
                                 vehicle_id: int | None = None) -> str:
        """车辆管理汇总。start/end: YYYY-MM-DD（默认本月）；vehicle_id: 指定车辆ID（可选）"""
        return await anyio.to_thread.run_sync(lambda: _run("jc_vehicle_summary", ctx, {"start": start, "end": end, "vehicle_id": vehicle_id}, t_jc_vehicle_summary))

    async def jc_tender_overview(ctx: Context, keyword: str | None = None, limit: int = 20) -> str:
        """招投标项目台账与中标/在跟概况。keyword: 项目或文档关键字（可选）；limit: 返回项目上限（默认20）"""
        return await anyio.to_thread.run_sync(lambda: _run("jc_tender_overview", ctx, {"keyword": keyword, "limit": limit}, t_jc_tender_overview))

    async def jc_finance_ledger_summary(ctx: Context, period: str | None = None) -> str:
        """财务账套与收支台账汇总。period: 月份 YYYY-MM（默认本月）"""
        return await anyio.to_thread.run_sync(lambda: _run("jc_finance_ledger_summary", ctx, {"period": period}, t_jc_finance_ledger_summary))

    async def jc_hikvision_patrol(ctx: Context, include_incidents: bool = True, limit: int = 10) -> str:
        """海康离线巡检最新态势与告警汇总。include_incidents: 是否附带当前未恢复告警；limit: 告警返回条数（默认10）"""
        return await anyio.to_thread.run_sync(lambda: _run("jc_hikvision_patrol", ctx, {"include_incidents": include_incidents, "limit": limit}, t_jc_hikvision_patrol))

    async def jc_kb_wiki_graph(ctx: Context, query: str | None = None, category: str | None = None,
                               max_nodes: int = 30) -> str:
        """知识库双向链接图谱摘要与检索。query: 检索关键词（可选）；category: 一级分类（可选）；max_nodes: 节点数上限（默认30）"""
        return await anyio.to_thread.run_sync(lambda: _run("jc_kb_wiki_graph", ctx, {"query": query, "category": category, "max_nodes": max_nodes}, t_jc_kb_wiki_graph))

    async def jc_xiaoju_brief(ctx: Context, period: str | None = None) -> str:
        """生成当前用户视角的高管/部门只读经营快报。period: 月份 YYYY-MM（默认本月）"""
        return await anyio.to_thread.run_sync(lambda: _run("jc_xiaoju_brief", ctx, {"period": period}, t_jc_xiaoju_brief))

    async def jc_my_permissions(ctx: Context) -> str:
        """查询当前 MCP Token 持有人的角色、可见模块、数据范围与可调用 MCP 工具清单。"""
        return await anyio.to_thread.run_sync(lambda: _run("jc_my_permissions", ctx, {}, t_jc_my_permissions))

    for code, fn in [("ops.task_create", ops_task_create), ("ops.task_review", ops_task_review),
                     ("ops.project_status", ops_project_status), ("ops.task_feedback", ops_task_feedback),
                     ("fin.daily_expense_report", fin_daily_expense_report), ("fin.project_profit", fin_project_profit),
                     ("fin.bank_flow_sync", fin_bank_flow_sync), ("oa.pending_approvals", oa_pending_approvals),
                     ("crm.contract_register", crm_contract_register), ("board.executive_daily", board_executive_daily),
                     ("board.compare", board_compare), ("kb.search", kb_search), ("kb.bid_check", kb_bid_check),
                     ("hr.attendance_summary", hr_attendance_summary), ("proj.milestone_update", proj_milestone_update),
                     ("cs.ticket_register", cs_ticket_register), ("market.weekly_report", market_weekly_report),
                     ("jc_vehicle_summary", jc_vehicle_summary), ("jc_tender_overview", jc_tender_overview),
                     ("jc_finance_ledger_summary", jc_finance_ledger_summary), ("jc_hikvision_patrol", jc_hikvision_patrol),
                     ("jc_kb_wiki_graph", jc_kb_wiki_graph), ("jc_xiaoju_brief", jc_xiaoju_brief),
                     ("jc_my_permissions", jc_my_permissions)]:
        mcp_server.tool(name=code, description=f"{TOOL_META[code]['name']}：{TOOL_META[code]['desc']}\n\n{fn.__doc__}")(fn)


_register()


# =========================== HTTP 接入（鉴权包装） ===========================
def _lookup_user(token: str) -> int | None:
    db = SessionLocal()
    try:
        u = db.scalar(select(SysUser).where(SysUser.access_token == hash_token(token)))
        from app.core.accounts import resolve_account
        u = resolve_account(db, u)
        return u.id if u and u.status == 1 and not u.is_deleted and u.workbench_enabled else None
    except BizError:
        return None
    finally:
        db.close()


def _audit_unauth(ip: str | None, reason: str) -> None:
    db = SessionLocal()
    try:
        _audit(db, None, "-", {}, "unauthorized", reason, 0, ip)
    finally:
        db.close()


class McpAuthApp:
    """Bearer Token 校验后把 user_id 放入 scope.state，再交给 Streamable HTTP 处理。"""

    def __init__(self, inner: Any):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode()
        ip = (scope.get("client") or [None])[0]
        uid = None
        if auth.lower().startswith("bearer "):
            uid = await anyio.to_thread.run_sync(_lookup_user, auth[7:].strip())
        if not uid:
            await anyio.to_thread.run_sync(_audit_unauth, ip, "缺少令牌" if not auth else "令牌无效或已吊销")
            body = json.dumps({"jsonrpc": "2.0", "id": None, "error": {
                "code": -32001, "message": "未认证：请在工作台「WorkBuddy 接入」页获取个人 Access Token"}}, ensure_ascii=False).encode()
            await send({"type": "http.response.start", "status": 401, "headers": [
                (b"content-type", b"application/json"), (b"www-authenticate", b'Bearer realm="jucheng-portal"')]})
            await send({"type": "http.response.body", "body": body})
            return
        scope.setdefault("state", {})["mcp_user_id"] = uid
        scope["path"] = "/"
        scope["raw_path"] = b"/"
        return await self.inner(scope, receive, send)


def build_asgi():
    mcp_server.streamable_http_app()  # 初始化 session manager
    return McpAuthApp(StreamableHTTPASGIApp(mcp_server.session_manager))
