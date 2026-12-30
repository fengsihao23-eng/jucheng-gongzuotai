"""Snapshots are kept by report id/version; a later report cannot replace their source."""
from collections import defaultdict
from urllib.parse import urlencode

from sqlalchemy import select

from app import models as m
from app.core.deps import owner_scope
from app.core.timeutil import now
from app.services import project_service, report_service, submission_service as submissions
from .base import Edge, Target
from .finance import contract_target, digest, group


def _submissions(ctx):
    s = m.OaSubmission
    rows = ctx.db.execute(select(s.id, s.report_type, s.period, s.user_id, s.submit_time, s.stat_status)
                          .where(s.report_type.in_(submissions.TYPES), owner_scope(s.user_id, ctx.p)))
    submitted = defaultdict(set)
    for row in rows:
        kind, period = row.report_type, row.period
        submitted[kind, period].add(row.user_id)
        path = "/submissions?" + urlencode({"type": kind, "period": period})
        label = f"{period} · {submissions.TYPES[kind]}"
        yield Edge("submissions", f"submission:{row.id}", f"{label} #{row.id}", path,
                   "按原始提交记录的汇报类型和统计期间归档，保留原迟交状态。",
                   [Target(f"period:{kind}:{period}", label, path)],
                   digest(row.user_id, kind, period, row.submit_time, row.stat_status), auto=True, kind="汇报归档")
    if not ctx.all or not ctx.can("submissions:remind"):
        return
    for kind, label in submissions.TYPES.items():
        period = submissions.current_period(kind)
        if submissions.deadline_of(kind, period) >= now():
            continue
        expected = {u.id for u in submissions.required_users(ctx.db, kind, period) if u.id is not None}
        missing = expected - submitted[kind, period]
        if missing:
            yield Edge("submissions", f"due:{kind}:{period}", f"{period} · {label}有 {len(missing)} 人待核对",
                       f"/submissions?type={kind}&period={period}", "统计截止后尚无提交记录。请核对同步状态及应交名单，未发送催办。",
                       [], digest(sorted(missing)), native=True, reviewer=True, kind="提交核对")


def _project_sources(ctx, visible):
    """Apply project_report_service.can_view to every referenced project in bulk."""
    link = m.FinProjectReportContract
    links = group(ctx.db.execute(select(link.report_id, link.contract_id, m.BizContract.project_code)
                                 .join(m.BizContract, m.BizContract.id == link.contract_id)),
                  lambda r: r.report_id)
    src = m.FinProjectReport
    for ident, period, sha in ctx.db.execute(select(src.id, src.period, src.source_sha256)):
        rows = links.get(ident, [])
        if not rows or (visible is not None and any(r.project_code not in visible for r in rows)):
            continue
        for r in rows:
            contract = ctx.contracts.get(r.contract_id)
            if contract:
                yield Edge("profit", f"project-report:{ident}:{r.contract_id}", f"{period} · 项目来源报表 #{ident}",
                           "/profit", "原项目报表明确列出了该合同。", [contract_target(contract)],
                           digest(sha, period, r.contract_id, r.project_code), auto=True, kind="报表合同")


def _snapshots(ctx, selected, visible):
    if not ctx.menu("reports"):
        return
    kinds = {kind for kind in ("weekly_profit", "daily_expense")
             if ctx.p is None or report_service.allowed(ctx.p, kind)}
    if not ctx.all or "reports" not in selected:
        kinds.discard("daily_expense")
    if not kinds:
        return
    profits = group(ctx.db.scalars(select(m.RptProjectProfit)), lambda r: r.report_id) if "weekly_profit" in kinds else {}
    expenses = group(ctx.db.scalars(select(m.RptDailyExpense)), lambda r: r.report_id) if "daily_expense" in kinds else {}
    report = m.RptReport
    for r in ctx.db.scalars(select(report).where(report.report_type.in_(kinds))):
        metrics = r.metrics or {}
        period = r.period.split(":")[0]
        if r.report_type == "weekly_profit":
            rows = profits.get(r.id)
            if not rows:
                continue
            # The API checks project scope against snapshot metrics. Also require
            # coverage of the persisted detail rows before showing even a count.
            codes = {x.project_code for x in rows}
            if visible is not None:
                if not isinstance(metrics.get("rows"), list):
                    continue
                scope = set(metrics.get("project_codes") or [])
                scope.update(code for item in metrics["rows"] for code in
                             (item.get("group_codes") or [item.get("project_code")]) if code)
                if not scope or not (codes | scope).issubset(visible):
                    continue
            valid = (len(codes) == len(rows) == metrics.get("project_count", len(rows)) and
                     all(x.week_no == period and x.income - x.cost == x.gross_profit for x in rows))
            data = sorted((x.id, x.project_code, x.income, x.cost, x.gross_profit) for x in rows)
            target = Target(f"report:{r.id}", f"{period} · 项目利润表 v{r.version}", f"/reports?id={r.id}")
            if "profit" in selected and valid:
                yield Edge("profit", f"snapshot:{r.id}", f"{period} · {len(rows)} 条项目利润明细", "/profit",
                           "原报表编号及统计周一致，收入减成本与毛利相符。保留历史版本。",
                           [target], digest(r.version, data), auto=True, kind="利润来源")
        else:
            rows = expenses.get(r.id)
            if not rows:
                continue
            valid = all(str(x.stat_date) == period for x in rows)
            data = sorted((x.id, x.stat_date, x.dimension, x.dim_value, x.total_amount, x.expense_count) for x in rows)
        if "reports" in selected:
            name = report_service.REPORT_TYPES[r.report_type]["name"]
            path = f"/reports?id={r.id}"
            yield Edge("reports", f"report:{r.id}", f"{period} · {name} v{r.version}", path,
                       "明细快照与原报表编号和统计期间一致。" if valid else "快照的期间、项目数或毛利勾稽异常，请核对原报表。",
                       [Target(f"details:{r.id}", f"同版本快照 · {len(rows)} 条明细", path)],
                       digest(r.version, r.period, valid, data), auto=valid, native=not valid,
                       reviewer=ctx.can("report:generate"), kind="快照核对")


def collect(ctx, selected):
    if "submissions" in selected:
        yield from _submissions(ctx)
    if selected.intersection(("reports", "profit")):
        visible = None
        if ctx.p and not ctx.p.can_view_all_projects:
            visible = set(ctx.db.scalars(project_service.visible_query(ctx.p).with_only_columns(m.BizProject.project_code)))
        if "profit" in selected:
            yield from _project_sources(ctx, visible)
        yield from _snapshots(ctx, selected, visible)
