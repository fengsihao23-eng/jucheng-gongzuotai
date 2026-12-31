"""利润表只补明确核对过的企微明细。审批撤销、明细变化或原账入账后自动停止补计。"""
from collections import Counter
from datetime import date
from decimal import Decimal
import re

from sqlalchemy import select

from app.core.audit import log_op
from app.core.config import settings
from app.core.response import conflict
from app.models import (BizExpenseReport as Expense, BizProject, BizProjectCost as Cost,
                        FinProfitApproval as Link, FinProfitMirror, FinProjectReport, FinProjectReportEntry,
                        FinVoucher as Voucher, SyncWecomApproval as Approval)
from app.services import operating_approvals as oa


def _lines(approval, project):
    if (not approval or approval.status != 2 or approval.dispatch_status == 2 or not approval.apply_time
            or approval.apply_time < oa.START or approval.sp_name not in oa.TEMPLATES):
        return
    labels = {oa.clean(project.project_code), oa.clean(project.name)}
    for index, (label, metric, day, amount, category, key) in enumerate(oa.lines(approval)):
        if not day or not amount or not key or oa.clean(label) not in labels:
            continue
        if approval.sp_name in oa.PERSONAL and metric:
            kind = "expense"
        elif approval.sp_name in (oa.PURCHASE, oa.PAYMENT) and metric == "equipment":
            kind = "project_cost"
        else:
            continue
        yield key, dict(code=project.project_code, number=approval.sp_no, index=index, template=approval.sp_name,
                        day=day, amount=amount, category=category, kind=kind)


def confirm(db, project, approval, key, actor_id=None):
    if project.is_deleted or key not in dict(_lines(approval, project)):
        raise conflict("项目或审批明细已变化，请重新核对")
    previous = db.get(Link, key)
    if previous:
        if (previous.project_code, previous.sp_no) != (project.project_code, approval.sp_no):
            raise conflict("该明细已由其他项目归集")
        return
    db.add(Link(line_key=key, project_code=project.project_code, sp_no=approval.sp_no))
    log_op(db, actor_id, "profit.approval.link", "project", project.project_code,
           after={"approval_no": approval.sp_no, "line_key": key})
    db.flush()


def confirmed(db, codes=None):
    if settings.scheduler_sync_only and settings.profit_feed_key.get_secret_value():
        query = select(FinProfitMirror, BizProject).join(
            BizProject, FinProfitMirror.project_key == "biz:" + BizProject.project_code
        ).where(BizProject.is_deleted.is_(False), BizProject.name == FinProfitMirror.name,
                FinProfitMirror.payload["costs"].as_string() != "[]")
        if codes is not None:
            query = query.where(BizProject.project_code.in_(codes))
        for snapshot, project in db.execute(query):
            for line in snapshot.payload["costs"]:
                if line["code"] == project.project_code:
                    yield {**line, "day": date.fromisoformat(line["day"]), "amount": Decimal(line["amount"])}
        return
    query = (select(Link, Approval, BizProject).select_from(Link)
             .join(Approval, Approval.sp_no == Link.sp_no)
             .join(BizProject, BizProject.project_code == Link.project_code)
             .where(BizProject.is_deleted.is_(False)))
    if codes is not None:
        query = query.where(Link.project_code.in_(codes))
    for link, approval, project in db.execute(query):
        if line := dict(_lines(approval, project)).get(link.line_key):
            yield line


def supplements(db, end, sources, codes=None):
    lines = [r for r in confirmed(db, codes) if r["kind"] in sources and r["day"] <= end]
    if not lines:
        return []
    numbers = {r["number"] for r in lines}
    projects = {r["code"] for r in lines}
    # A posted approval wins even when finance has reassigned it to a different project or public expenses.
    posted = set(db.scalars(select(Expense.approval_no).where(Expense.status == 4, Expense.approval_no.in_(numbers))))
    booked = Counter()

    def record(code, day, amount, reference):
        # A specific posting must not also consume an unrelated same-day, same-amount line.
        matched = numbers.intersection(re.findall(r"[A-Za-z0-9_-]+", reference or ""))
        if matched:
            posted.update(matched)
        else:
            booked[code, day, amount] += 1

    for code, day, amount, category, note in db.execute(select(
            Cost.project_code, Cost.cost_date, Cost.amount, Cost.cost_type, Cost.summary
    ).where(Cost.project_code.in_(projects), Cost.cost_date <= end)):
        if ("expense" if category == "历史报销" else "project_cost") in sources:
            record(code, day, amount, note)
    if "lemon_aux" in sources:
        for code, day, amount, note in db.execute(select(
                Voucher.aux_project, Voucher.voucher_date, Voucher.amount, Voucher.summary
        ).where(Voucher.aux_project.in_(projects), Voucher.direction == 1,
                Voucher.subject_code.like("5%"), Voucher.voucher_date <= end)):
            record(code, day, amount, note)
    if "report_payable" in sources:
        for code in projects:
            latest = select(FinProjectReport.id).where(FinProjectReport.primary_project_code == code,
                FinProjectReport.period <= end.strftime("%Y-%m")).order_by(
                    FinProjectReport.period.desc(), FinProjectReport.id.desc()).limit(1).scalar_subquery()
            for item in db.scalars(select(FinProjectReportEntry.data).where(
                    FinProjectReportEntry.report_id == latest, FinProjectReportEntry.kind == "payable")):
                if isinstance(item, dict):
                    record(code, None, Decimal(str(item.get("amount") or 0)), str(item))
    result = []
    for row in sorted(lines, key=lambda r: (r["number"], r["index"])):
        code, day, amount = row["code"], row["day"], row["amount"]
        if row["number"] in posted:
            continue
        match = next((k for k in ((code, day, amount), (code, None, amount)) if booked[k]), None)
        if match:
            booked[match] -= 1
        else:
            result.append(row)
    return result
