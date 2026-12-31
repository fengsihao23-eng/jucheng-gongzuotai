"""从主站同步报表用到的企微收支。副站独立储存，不写原审批、回款、凭证或权限。"""
from datetime import date, datetime, timedelta
from decimal import Decimal
import secrets

import httpx
from sqlalchemy import select

from app.core.audit import log_op
from app.core.config import settings
from app.core.deps import Principal
from app.core.response import encode, forbidden
from app.core.timeutil import today, utcnow
from app.models import FinProfitMirror, SysUser
from app.services import operating_approvals as oa, profit_approvals, profit_positions, profit_service
from app.services.finance_ledger_fields import can_read
from app.services.operating_equipment import Payment
from app.services.operating_projects import Directory

URL = "https://juchengcc.com/api/v1/reports/profit/operating/source-feed"
LEDGERS = {"开票台账", "收款记录明细"}
SOURCES = LEDGERS | {"运营项目日收入", "报销归集", *oa.TEMPLATES}


def _directory(db):
    # Fixed, non-login reporting context. No independent contracts, payroll, people or unassigned approvals.
    reader = Principal(SysUser(workbench_enabled=True, all_project_access=True), [],
                       menus={"profit", "receivables"}, buttons={"profit:operations_read"}, data_scope="all")
    return reader, Directory(db, reader, reading=True)


def feed(db, key):
    expected = settings.profit_feed_key.get_secret_value()
    if (settings.scheduler_sync_only or len(expected) < 32
            or not secrets.compare_digest(expected.encode(), key.encode())):
        raise forbidden()
    if db.bind.dialect.name == "postgresql":
        db.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
    return collect(db)


def collect(db):
    from app.services.operating_report import report

    reader, directory = _directory(db)
    day = today()
    active = profit_service.project_profit(db, day, day, profit_positions.active_scope(db, None))
    keys = {"biz:" + row["project_code"] for row in active["rows"]}
    keys.update(k for k, v in directory.projects.items() if v.operation)
    rows = {}
    for key in sorted(keys):
        project = directory.require(key)
        events = []
        checks = {}
        def capture(on, metric, amount, source, identity, note, fallback):
            # Include prior receipts once, so opening balances use the same history on both sites.
            if year == oa.START.year or on.year == year:
                events.append(dict(day=on, metric=metric, amount=amount, source=source,
                                   identity=identity, note=note, fallback=fallback))

        for year in range(oa.START.year, max(oa.START.year, day.year) + 1):
            data = report(db, reader, directory, project, year, collect_source=capture)
            checks[str(year)] = data["review"]
        rows[key] = dict(name=project.name, events=events, checks=checks, costs=[])
    for line in profit_approvals.supplements(db, day, active["caliber"]["cost_sources"]):
        if (key := "biz:" + line["code"]) in rows:
            rows[key]["costs"].append(line)
    return encode({"version": 1, "checked_at": utcnow(), "projects": rows})


def install(db, snapshot):
    checked = datetime.fromisoformat(snapshot["checked_at"])
    projects = snapshot["projects"]
    if (snapshot["version"] != 1 or not projects or checked.tzinfo is None
            or abs(utcnow() - checked) > timedelta(minutes=15)):
        raise ValueError("invalid finance snapshot")
    _, directory = _directory(db)
    current = {r.project_key: r for r in db.scalars(select(FinProfitMirror).with_for_update())}
    if any(r.checked_at > checked for r in current.values()):
        raise ValueError("stale finance snapshot")
    required = {k for k, v in directory.projects.items() if v.operation}
    if not required.issubset(projects):
        raise ValueError("incomplete operations data")
    count = 0
    for key, payload in projects.items():
        project = directory.projects.get(key)
        if not project or project.name != payload["name"]:
            raise ValueError("project identity mismatch")
        identities = set()
        for item in payload["events"]:
            date.fromisoformat(item["day"])
            if (item["identity"] in identities or item["source"] not in SOURCES
                    or not Decimal(item["amount"]).is_finite()):
                raise ValueError("invalid financial event")
            identities.add(item["identity"])
        # Operating exclusions are distinct from reviewed weekly links. Do not restore removed entries.
        linked = set()
        for cost in payload["costs"]:
            date.fromisoformat(cost["day"])
            link = cost["number"], cost["index"]
            if (cost["code"] not in project.codes or cost["kind"] not in ("project_cost", "expense")
                    or not Decimal(cost["amount"]).is_finite() or link in linked):
                raise ValueError("unverified approval")
            linked.add(link)
        row = current.pop(key, None) or FinProfitMirror(project_key=key)
        row.payload, row.checked_at, row.name = payload, checked, project.name
        db.add(row)
        count += len(identities)
    # Only remove stale copies of feed entries, never any locally authored financial record.
    for prior in current.values():
        db.delete(prior)
    db.flush()
    log_op(db, None, "profit.source.sync", "fin_profit_mirror", after={
        "projects": len(projects), "events": count, "checked_at": checked})
    return count


def sync(db):
    key = settings.profit_feed_key.get_secret_value()
    if not settings.scheduler_sync_only or len(key) < 32:
        return {"status": "skipped", "rows": 0, "message": "本站未启用利润表副站同步"}
    try:
        response = httpx.get(URL, headers={"X-Profit-Feed-Key": key}, follow_redirects=False,
                             trust_env=False, timeout=75)
        response.raise_for_status()
        count = install(db, response.json()["data"])
        db.commit()
        return {"rows": count, "message": f"已校验并同步 {count} 条项目收支明细"}
    except (httpx.HTTPError, ValueError, ArithmeticError, TypeError, KeyError, AttributeError):
        db.rollback()
        return {"status": "failed", "rows": 0, "message": "项目收支同步校验失败，已保留上次数据"}


def for_report(db, project, year):
    if settings.scheduler_sync_only and settings.profit_feed_key.get_secret_value():
        mirror = db.get(FinProfitMirror, project.key)
        if mirror and mirror.name == project.name and str(year) in mirror.payload["checks"]:
            return mirror.payload
    return None


def replay(payload, year, p, add, payments, review):
    review.update(payload["checks"][str(year)])
    ledger = can_read(p, "invoice")
    for event in payload["events"]:
        day, amount = date.fromisoformat(event["day"]), Decimal(event["amount"])
        if event["source"] in LEDGERS and not ledger:
            continue
        if event["fallback"]:
            if day.year == year:
                # Replay the already deduplicated equipment candidates through the local review rules.
                parts = event["identity"].split(":")
                assigned = int(parts[1]) if parts[0] == "assigned" else None
                no, index = (event["note"].split(" · ")[0], 0) if assigned else (parts[1], int(parts[2]))
                payments[0].append(Payment(event["source"], no, index, day, amount, "", frozenset(), assigned))
        else:
            add(day, event["metric"], amount, event["source"], event["identity"], event["note"])
