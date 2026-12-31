"""Synchronize the two pinned receipt originals into project-scoped daily income."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
import logging
from time import sleep
import zlib

from sqlalchemy import and_, extract, func, select, text, true, tuple_

from app.core.audit import log_op
from app.core.config import settings
from app.core.data_sync import SYNC_MINUTES
from app.core.deps import build_principal
from app.core.response import BizError, bad_request, conflict, forbidden
from app.core.timeutil import month_range, today, utcnow
from app.models import FinLedgerOnlineSource, OpsDailyReceipt, OpsProject, SysUser
from app.services import contract_workbook_source as workbook, dict_service, operations_daily_receipts as receipts
from app.services import finance_ledger_online, wecom_cli_service as cli, wecom_sync_catalog as catalog, wecom_sync_reader as reader
from app.services import operations_service as ops
from app.services import operations_xiyou as xiyou

JOB = "operations_daily_income_sync"
CONFIG = "primary"
EXCLUSIONS = "operations_income_exclusions"
PAUSED_SOURCE_PROJECTS = frozenset(("阳光饭堂", "阳光饭堂运营", "oa无纸化办公"))
ZERO = Decimal("0.00")
LOG = logging.getLogger(__name__)
RETRY_MINUTES = (5, 10, 20)


def config(db):
    return dict_service.get(db, JOB, CONFIG) or {}


def lock(db):
    if db.bind.dialect.name == "postgresql" and not db.scalar(
        text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": zlib.crc32(JOB.encode()) + 2**32}
    ):
        raise conflict("运营项目日收入正在同步")


def source_reader(db, source):
    user = db.get(SysUser, source["reader_id"])
    if not user or user.is_deleted or user.status != 1:
        raise forbidden("企微同步读取账号已停用")
    principal = build_principal(user)
    catalog.require_manager(principal)
    if not principal.has_menu("operations"):
        raise forbidden("企微同步读取账号缺少运营项目权限")
    return principal


def discover(db):
    if settings.source_mode("wecom") != "live":
        raise bad_request("当前站点未启用真实企微数据源")
    bank = db.scalars(select(FinLedgerOnlineSource).where(
        FinLedgerOnlineSource.kind == "bank_receipt", FinLedgerOnlineSource.enabled.is_(True),
        FinLedgerOnlineSource.title == receipts.TITLES["bank"])).all()
    if len(bank) != 1:
        raise bad_request("无法唯一核对出纳已绑定的《收款记录明细表》")
    bank = bank[0]
    principal = finance_ledger_online.authorized_reader(db, bank)
    result = reader.search(principal, "doc", receipts.TITLES["qr"])
    matches = [item for item in result["items"] if item["title"] == receipts.TITLES["qr"] and item["kind"] == "sheet"]
    if len(matches) != 1 or result["next_cursor"]:
        raise bad_request("无法唯一识别《二维码收款记录明细表》企微原表")
    target = reader.location(url=matches[0]["url"])
    if target["docid"] == bank.docid:
        raise bad_request("两份明细必须对应不同企微原表")
    return {"reader_id": bank.reader_id, "binding_id": bank.binding_id,
            "documents": {"bank": bank.docid, "qr": target["docid"]}}


def snapshots(db, source, *, force=False):
    principal = source_reader(db, source)
    documents = source["documents"]
    # Older snapshots have no per-project review scope. Rebuild those once.
    prior = {} if force or "label_updates" not in source else source.get("versions") or {}
    with reader._request(principal, source["binding_id"]) as (_, fetch):
        def request(method, params):
            try:
                return fetch(method, params)
            except BizError as exc:
                if exc.code != 42901:
                    raise
                sleep(12)
                return fetch(method, params)

        versions, sheets = {}, {}
        for kind in receipts.TITLES:
            version, tabs = workbook.read_online(
                request, documents[kind], previous=prior.get(kind),
                select_sheets=lambda tabs: receipts.selected_tabs(kind, tabs)
            )
            versions[kind] = version
            if tabs is None:
                continue
            declared = {tab["id"]: receipts.tab_year(kind, tab["name"]) for tab in tabs}
            if any(declared.get(tab_id) != year for tab_id, year in source.get("tabs", {}).get(kind, {}).items()):
                raise bad_request(f"「{receipts.TITLES[kind]}」已同步子表缺失或所属年份变化")
            sheets[kind] = tabs
        if not sheets:
            return versions, None
        if any(workbook._version(request, documents[kind]) != versions[kind] for kind in receipts.TITLES):
            raise BizError(40901, "收款原表在读取期间发生变化", {"retryable": True})
    return versions, sheets


def prepare(db, sheets, previous=None):
    projects = db.execute(select(OpsProject.id, OpsProject.name).where(OpsProject.status != "deleted")).all()
    names = dict(projects)
    xiyou_projects = {project_id for project_id, name in projects if name.strip() == xiyou.PROJECT}
    paused = {project_id for project_id, name in projects if income_source_paused(name)}
    previous = previous or {}
    state = previous.get("summary") or {}
    counts = {kind: {**stats, "new": 0} for kind, stats in state.get("sources", {}).items() if kind not in sheets}
    retained = [issue for issue in state.get("issues", []) if issue["source"] not in sheets]
    label_updates = {k: v for k, v in previous.get("label_updates", {}).items() if v["source"] not in sheets}
    tabs = dict(previous.get("tabs", {}))
    parsed, issues = [], []
    for kind in sheets:
        rows, stats, problems = receipts.report_rows(kind, sheets[kind], projects)
        parsed.extend(row for row in rows if row.project_id not in paused and
                      (kind != "qr" or row.project_id not in xiyou_projects))
        counts[kind] = stats
        issues.extend(problems)
        tabs[kind] = {tab["id"]: receipts.tab_year(kind, tab["name"]) for tab in sheets[kind]}
    # No changed row may replace a previously published receipt.
    posted = select(OpsDailyReceipt).where(OpsDailyReceipt.source.in_(receipts.TITLES))
    active = (row for row in db.scalars(posted) if row.project_id not in paused and
              (row.source != "qr" or row.project_id not in xiyou_projects))
    additions, changes = receipts.reconcile(parsed, active, refreshed=sheets, label_updates=label_updates)
    issues.extend(changes)
    for issue in issues:
        counts[issue["source"]]["review"] += 1
    issues.extend(retained)
    for row in additions:
        counts[row.source]["new"] += 1
    amounts, numbers = defaultdict(lambda: ZERO), Counter()
    for row in additions:
        amounts[row.project_id] += row.amount
        numbers[row.project_id] += 1
    return additions, {"sources": counts, "tabs": tabs, "review_count": len(issues),
                       "issues": issues, "label_updates": label_updates, "projects": [
                           {"name": names[ident], "count": numbers[ident], "amount": money(amounts[ident])}
                           for ident in sorted(numbers)]}


def preview(db, source, *, force=False):
    versions, sheets = snapshots(db, source, force=force)
    if sheets is None:
        return versions, None, None
    additions, summary = prepare(db, sheets, previous=source)
    return versions, additions, summary


def apply(db, source, versions, additions, summary):
    checked = utcnow().isoformat()
    updated = {**source, "enabled": True, "versions": versions, "last_error": None, "checked_at": checked,
               "retry_at": None, "retry_count": 0}
    if summary is not None:
        updated.update(tabs=summary["tabs"], synced_at=checked, label_updates=summary["label_updates"],
                       summary={key: summary[key] for key in ("sources", "review_count", "issues")})
        db.add_all(OpsDailyReceipt(
            project_id=row.project_id, received_on=row.received_on, amount=row.amount, source=row.source,
            sheet_id=row.sheet_id, sheet_name=row.sheet_name, source_row=row.row, fingerprint=row.fingerprint,
            project_label=row.project, memo=row.memo,
        ) for row in additions)
        if additions:
            log_op(db, source["reader_id"], "operations.daily_income.sync", "ops_daily_receipt", None,
                   after={"versions": versions, "sources": summary["sources"]})
    dict_service.put(db, JOB, CONFIG, updated, "运营项目收款原表只读同步")
    db.commit()
    return len(additions or [])


def _retryable(exc):
    if isinstance(exc, BizError):
        data = exc.data if isinstance(exc.data, dict) else {}
        return (exc.code == 42901 or data.get("binding_state") == "unavailable"
                or data.get("retryable") is True)
    return isinstance(exc, (TimeoutError, ConnectionError))


def scheduled(db, *, retry=False):
    if settings.source_mode("wecom") != "live":
        return {"rows": 0, "message": "当前站点使用测试数据源"}
    try:
        lock(db)
    except BizError as exc:
        if exc.code == 40901:
            return {"status": "skipped", "rows": 0, "message": exc.message}
        raise
    source = config(db)
    if not source.get("enabled"):
        return {"rows": 0, "message": "尚未绑定运营项目日收入原表"}
    if retry and (not source.get("retry_at") or utcnow() < datetime.fromisoformat(source["retry_at"])):
        return {"status": "skipped", "rows": 0, "message": "暂无待重试的日收入同步"}
    try:
        if retry:
            cli.recover_sync_reader(source["reader_id"], source["binding_id"])
        versions, additions, summary = preview(db, source)
        count = apply(db, source, versions, additions, summary)
        message = "企微原表版本未变" if summary is None else f"日收入新增 {count} 笔，{summary['review_count']} 项待核对"
        return {"rows": count, "message": message}
    except Exception as exc:
        if not isinstance(exc, BizError):
            LOG.warning("运营项目日收入同步失败: %s", type(exc).__name__)
        message = exc.message.rstrip("。") if isinstance(exc, BizError) else "读取或保存收款明细失败"
        db.rollback()
        lock(db)
        latest = config(db)
        if latest == source:
            checked = utcnow()
            attempt = latest.get("retry_count", 0) if retry else 0
            retry_at = None
            if _retryable(exc) and attempt < len(RETRY_MINUTES):
                retry_at = (checked + timedelta(minutes=RETRY_MINUTES[attempt])).isoformat()
            dict_service.put(db, JOB, CONFIG, {**latest, "checked_at": checked.isoformat(), "last_error": message,
                                             "retry_at": retry_at, "retry_count": attempt + 1})
            db.commit()
        return {"status": "failed", "rows": 0, "message": f"{message}，保留上次日收入"}


def money(value):
    return f"{value:.2f}"


def receipt_sources(project):
    return ("bank", xiyou.SOURCE if xiyou.enabled(project) else "qr")


def income_source_paused(name):
    return "".join(receipts.normalized(name).split()).casefold() in PAUSED_SOURCE_PROJECTS


def included_receipts(db, projects):
    """Use the same reporting scope for daily details and monthly totals."""
    configured = dict_service.items(db, EXCLUSIONS)
    keys = [
        (project_id, row["source"], row["sheet_id"], row["fingerprint"])
        for project_id in projects
        for row in configured.get(str(project_id), [])
    ]
    entry = OpsDailyReceipt
    filters = [tuple_(entry.project_id, entry.source, entry.sheet_id, entry.fingerprint).not_in(keys)] if keys else []
    paused = [ident for ident, project in projects.items() if income_source_paused(project.name)]
    if paused:
        filters.append(entry.project_id.not_in(paused))
    english = [ident for ident, project in projects.items() if xiyou.enabled(project)]
    if english:
        bank_rows = db.execute(select(entry.id, entry.project_label, entry.memo)
                               .where(entry.project_id.in_(english), entry.source == "bank"))
        outside_scope = [ident for ident, label, memo in bank_rows if not receipts.english_c_end(label, memo)]
        if outside_scope:
            filters.append(entry.id.not_in(outside_scope))
    return and_(true(), *filters)


def monthly_performance(db, principal, project=None, *, owned_only=False):
    projects = {project.id: project} if project is not None else {
        row.id: row for row in db.scalars(ops.visible_projects(principal).order_by(OpsProject.id))
        if (not owned_only or row.owner_id == principal.id) and ops.content_scope.can(db, principal, row, "income")
    }
    result = {"report": None, "source": {"title": "按项目日收入汇总"}}
    if not projects:
        return result
    paused = {ident for ident, row in projects.items() if income_source_paused(row.name)}
    if project is not None and project.id in paused:
        result["source"]["title"] = "收入来源暂停，暂按 0 统计"
    entry = OpsDailyReceipt
    year = extract("year", entry.received_on)
    month = extract("month", entry.received_on)
    rows = db.execute(select(entry.project_id, entry.source, year, month, func.sum(entry.amount))
                      .where(entry.project_id.in_(projects), included_receipts(db, projects))
                      .group_by(entry.project_id, entry.source, year, month).order_by(year.desc()))
    allowed = {ident: receipt_sources(row) for ident, row in projects.items()}
    amounts = defaultdict(lambda: defaultdict(lambda: ZERO))
    latest_year = None
    for ident, kind, yr, mo, value in rows:
        if latest_year is not None and yr != latest_year:
            break
        if kind not in allowed[ident]:
            continue
        latest_year = int(yr)
        amounts[ident][int(mo)] += value
    if not amounts and not paused:
        return result
    ref = today()
    latest_year = latest_year or ref.year
    last_month = max((max(values) for values in amounts.values()), default=0)
    if paused and latest_year == ref.year:
        last_month = max(last_month, ref.month)
    months = list(range(1, last_month + 1))

    def brief(name, values):
        return {"name": name, "amounts": [money(value) for value in values], "total": money(sum(values, ZERO))}

    totals = [sum((values.get(m, ZERO) for values in amounts.values()), ZERO) for m in months]
    breakdown = [brief(row.name, [amounts.get(ident, {}).get(m, ZERO) for m in months])
                 for ident, row in projects.items() if ident in amounts or ident in paused]
    result["report"] = {"year": latest_year, "months": months,
                        "summary": breakdown[0] if project is not None else brief("运营项目合计", totals),
                        "projects": breakdown}
    return result


def source_status(db, principal, project, secondary, month, source):
    if income_source_paused(project.name):
        return {"paused": True, "documents": []}
    state = source.get("summary") or {}
    checked, synced = source.get("checked_at"), source.get("synced_at")
    enabled = bool(source.get("enabled") and settings.source_mode("wecom") == "live"
                   and (settings.scheduler_enabled or settings.scheduler_sync_only))
    manage = catalog.can_manage(principal)
    retry_at = source.get("retry_at") if enabled else None
    recovering = bool(retry_at and utcnow() <= datetime.fromisoformat(retry_at) + timedelta(minutes=10))
    result = {
        "checked_at": checked, "synced_at": synced, "enabled": enabled, "poll_minutes": SYNC_MINUTES,
        "retry_at": retry_at if recovering else None,
        "error": "企微检查失败，当前显示上次同步数据" if source.get("last_error") and not recovering else "",
        "stale": bool(enabled and checked and utcnow() - datetime.fromisoformat(checked) > timedelta(minutes=SYNC_MINUTES + 10)),
        "documents": [{"kind": kind, "title": receipts.TITLES[kind]}
                      for kind in ("bank", secondary) if kind in receipts.TITLES],
    }
    if manage and source:
        if result["error"]:
            result["error_detail"] = source["last_error"]
        items = state.get("issues", [])
        if secondary == xiyou.SOURCE:
            items = [item for item in items if item["source"] == "bank"]
        scoped = [item for item in items if item.get("month") == month and project.id in item.get("project_ids", ())]
        result["review"] = {"count": len(scoped), "items": scoped[:1000],
                            "source_count": len(items), "source_items": items[:1000]}
        for item in result["documents"]:
            ident = source.get("documents", {}).get(item["kind"])
            if ident and workbook.SOURCE_ID.fullmatch(ident):
                item["url"] = f"https://doc.weixin.qq.com/sheet/{ident}"
    if secondary == xiyou.SOURCE:
        result["documents"].append({"kind": xiyou.SOURCE, "title": f"{xiyou.TITLE}（人工上传）"})
        result["xiyou_import"] = xiyou.status(db, principal, project)
    return result


def view(db, principal, project, month, day, page, size):
    entry = OpsDailyReceipt
    kinds = receipt_sources(project)
    secondary = kinds[1]
    scope = (entry.project_id == project.id, entry.source.in_(kinds), included_receipts(db, {project.id: project}))
    year, number = extract("year", entry.received_on), extract("month", entry.received_on)
    periods = db.execute(select(year, number).where(*scope).distinct().order_by(year.desc(), number.desc())).all()
    months = [f"{int(y):04d}-{int(m):02d}" for y, m in periods]
    if income_source_paused(project.name):
        months = [today().strftime("%Y-%m")]
    month = month or (months[0] if months else "")
    empty = {"bank": "0.00", secondary: "0.00", "total": "0.00"}
    source = config(db)
    result = {"months": months, "month": month, "days": [], "totals": empty, "secondary_source": secondary,
              "count": 0, "details": None, "source": source_status(db, principal, project, secondary, month, source)}
    has_school_totals = secondary == xiyou.SOURCE and day is None
    if has_school_totals:
        result["xiyou_schools"] = []
    if day and (not month or day.isoformat()[:7] != month):
        raise bad_request("收款日期须在所选月份内")
    if not month:
        return result
    start, end = month_range(month)
    groupings = db.execute(select(entry.received_on, entry.source, entry.school_name,
                                  func.sum(entry.amount), func.count(entry.id))
                           .where(*scope, entry.received_on.between(start, end))
                           .group_by(entry.received_on, entry.source, entry.school_name)
                           .order_by(entry.received_on.desc()))
    days, totals = {}, defaultdict(lambda: ZERO)
    school_amounts = defaultdict(lambda: ZERO)
    school_counts = Counter()
    daily_amounts = dict.fromkeys(kinds, ZERO)
    for on, kind, school, amount, count in groupings:
        item = days.setdefault(on, {"date": on.isoformat(), "count": 0, **daily_amounts})
        item[kind] += amount
        item["count"] += count
        totals[kind] += amount
        result["count"] += count
        if has_school_totals and kind == xiyou.SOURCE:
            school_amounts[school] += amount
            school_counts[school] += count
    for item in days.values():
        item["total"] = money(sum((item[kind] for kind in kinds), ZERO))
        for kind in kinds:
            item[kind] = money(item[kind])
    result["days"] = list(days.values())
    result["totals"] = {kind: money(totals[kind]) for kind in kinds}
    result["totals"]["total"] = money(sum(totals.values(), ZERO))
    if has_school_totals:
        schools = sorted(school_amounts, key=lambda name: (name is None, -school_amounts[name], name or ""))
        result["xiyou_schools"] = [{"school_name": name, "count": school_counts[name],
                                    "amount": money(school_amounts[name])} for name in schools]
    if day:
        rows = db.scalars(select(entry).where(*scope, entry.received_on == day)
                          .order_by(entry.source, entry.source_row, entry.id).offset((page - 1) * size).limit(size))
        updates = source.get("label_updates", {})
        result["details"] = {"date": day.isoformat(), "page": page, "size": size,
                             "count": days.get(day, {}).get("count", 0), "items": [
                                 {"id": row.id, "source": row.source, "amount": money(row.amount),
                                  "project_label": row.project_label, "memo": row.memo, "school_name": row.school_name,
                                  "sheet": row.sheet_name, "row": row.source_row,
                                  **updates.get(str(row.id), {})} for row in rows]}
    return result
