"""开票台账展示企微当前清单。历史入账凭证单独保留，退出清单不表示确认收款。"""
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import secrets
from types import SimpleNamespace
import unicodedata

import httpx
from sqlalchemy import select

from app.core.audit import log_op
from app.core.config import settings
from app.core.data_sync import SYNC_MINUTES
from app.core.response import bad_request, forbidden, not_found, page_data
from app.core.timeutil import utcnow
from app.models import FinLedgerOnlineSource
from app.services import finance_ledger_fields as fields, finance_ledger_online as online, finance_ledgers as ledger

VIEW = "invoice_current"
FEED = "https://juchengcc.com/api/v1/finance-ledgers/invoice-feed"


def sources(db, *, lock=False):
    stmt = select(FinLedgerOnlineSource).where(FinLedgerOnlineSource.kind == "invoice").order_by(FinLedgerOnlineSource.id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    rows = list(db.scalars(stmt))
    # A paused or temporarily unavailable source keeps its last complete sheet.
    return [s for s in rows if s.enabled] or [s for s in rows if VIEW in (s.summary or {})]


def parse(source, tabs):
    if not tabs or {t["name"] for t in tabs} != {t["name"] for t in online.source_tabs(source, tabs)}:
        raise bad_request("开票原表子表不完整")
    parsed, sheets, _ = online.prepared_rows(source, tabs)
    current = []
    for row in parsed:
        values = dict(row["values"])
        if not any(values.values()):
            continue
        if (fields.header(values.get("date")) == "科目编码" and
                fields.header(values.get("customer")) == "科目名称" and not values.get("net")):
            continue
        if "net" in row["errors"] and values.get("net"):
            try:
                values["net"] = fields.parse_money(unicodedata.normalize("NFKC", values["net"]), source_precision=True)
            except (InvalidOperation, ValueError):
                raise bad_request(f"「{row['sheet']}」第 {row['row']} 行借方金额无法读取，保留上次完整清单") from None
        current.append({"sheet_id": sheets[row["group"]]["id"], "sheet": row["sheet"],
                        "row": row["row"], "values": values})
    return current, list(sheets.values())


def _anchor(row):
    values = row["values"]
    if values.get("invoice_no"):
        return (row["sheet"], "invoice", values["invoice_no"])
    return (row["sheet"], *(values.get(k) or "" for k in ("date", "issuer", "customer", "project")))


def _link(source, current, previous):
    # Keep existing feedback on reordering and unambiguous corrections. Never key a bill by row number.
    old_keys = Counter(map(_anchor, previous))
    keys = Counter(map(_anchor, current))
    def key(row):
        anchor = _anchor(row)
        if old_keys[anchor] <= 1 and keys[anchor] <= 1:
            return anchor
        return (*anchor, row["values"].get("net"), row["values"].get("note"))

    ids, occurrences = defaultdict(deque), Counter()
    for row in previous:
        ids[key(row)].append(row["id"])
    seen = set()
    for row in current:
        match = key(row)
        occurrences[match] += 1
        ident = ids[match].popleft() if ids[match] else "iv-" + ledger.digest(
            [source.docid, match, occurrences[match]])[:32]
        if ident in seen:
            raise bad_request("开票明细标识重复，请检查原表")
        row["id"] = ident
        seen.add(ident)
    return seen


def snapshot(db, source, rows, sheets):
    from app.services.finance_ledger_sync import cohort
    previous = (source.summary or {}).get(VIEW)
    if previous is None:
        previous = [{"id": r.id, "sheet": r.source_sheet, "values": r.values}
                    for r in cohort(db, source) if not r.deleted_at]
    existing = {r["id"] for r in previous}
    current = _link(source, rows, previous)
    return {VIEW: rows, "sheets": sheets, "counts": {"sheets": len(sheets), "rows": len(rows),
            "new": len(current - existing), "existing": len(current & existing),
            "left": len(existing - current)}, "issues": []}


def records(sources):
    for source in sources:
        for row in (source.summary or {}).get(VIEW, []):
            yield source, row


def _key():
    key = settings.invoice_register_key.get_secret_value()
    if len(key) < 32 or key in {settings.secret_key, settings.profit_feed_key.get_secret_value(),
                                settings.profit_statement_key.get_secret_value()}:
        raise forbidden("未配置开票台账只读同步")
    return key


def feed(db, key):
    if settings.scheduler_sync_only or not secrets.compare_digest(_key().encode(), key.encode()):
        raise forbidden()
    current = sources(db)
    if len(current) != 1:
        raise bad_request("请检查开票台账的企微来源")
    source = current[0]
    if (not source.enabled or source.last_error or source.config.get("invoice_replica")
            or not source.checked_at or utcnow() - source.checked_at > timedelta(minutes=SYNC_MINUTES + 30)
            or VIEW not in source.summary):
        raise bad_request("企微开票台账还未完成核对")
    # No uploader, local row key, binding, manual feedback or other ledger crosses sites.
    return {"docid": source.docid, "title": source.title, "version": source.source_version,
            "checked_at": source.checked_at.isoformat(), "sheets": source.summary["sheets"],
            "rows": [{k: row[k] for k in ("sheet_id", "sheet", "row", "values")} for row in source.summary[VIEW]]}


def fetch():
    if not settings.scheduler_sync_only:
        raise forbidden()
    try:
        response = httpx.get(FEED, headers={"X-Invoice-Register-Key": _key()}, timeout=20,
                             follow_redirects=False, trust_env=False)
        response.raise_for_status()
        return response.json()["data"]
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise bad_request("暂时无法读取主站开票清单") from None


def pull(db, source):
    from app.services.finance_ledger_sync import public_summary
    data = fetch()
    db.refresh(source, with_for_update=True)
    if not source.enabled or source.kind != "invoice" or not source.config.get("invoice_replica"):
        db.rollback()
        return {}
    version, rows, sheets = data["version"], data["rows"], data["sheets"]
    checked = datetime.fromisoformat(data["checked_at"])
    tabs = {s["id"]: s["name"] for s in sheets}
    if (data["docid"] != source.docid or data["title"] != source.title
            or set(tabs.values()) != set(source.config["tabs"]) or not tabs
            or abs(utcnow() - checked) > timedelta(minutes=SYNC_MINUTES + 30)
            or int(version) < int(source.source_version or 0)
            or len({(r["sheet_id"], r["row"]) for r in rows}) != len(rows)):
        raise bad_request("开票原表版本、子表或明细行校验失败")
    for row in rows:
        values = row["values"]
        if (tabs.get(row["sheet_id"]) != row["sheet"] or not all(isinstance(v, str) for v in values.values())
                or (values.get("net") and not Decimal(values["net"]).is_finite())):
            raise bad_request("开票原表明细不完整")
    summary = {}
    if source.source_version != version or VIEW not in (source.summary or {}):
        ledger.lock_ledger(db)
        source.summary = snapshot(db, source, rows, sheets)
        source.source_version, source.synced_at = version, utcnow()
        summary = public_summary(source)
        log_op(db, None, "finance_ledger.invoice_replica", "fin_ledger_online_source", source.id,
               after={"version": version, **summary["counts"]})
    source.checked_at, source.last_error = checked, None
    db.commit()
    return summary


def find(db, ident, *, lock=False):
    bound = sources(db, lock=lock)
    if not bound:
        return None
    for _, row in records(bound):
        if str(row["id"]) == ident:
            return row["values"]
    raise not_found("当前开票台账记录")


def _issued_on(values):
    try:
        return fields.parse_date(values.get("date") or "")
    except ValueError:
        return None


def current_entries(bound):
    """为小聚核对提供当前表的只读明细，不把已经退出的历史行当成待收。"""
    for source, row in records(bound):
        v = row["values"]
        day = _issued_on(v)
        if not day:
            continue
        yield SimpleNamespace(id=str(row["id"]), kind="invoice", identity=str(row["id"]),
                              signature=ledger.digest(v), ledger_date=day,
                              source_row=row["row"], online_source_id=source.id, values=v, project=v.get("project"),
                              inflow=Decimal(v["net"]) if v.get("net") else None, outflow=None)


def listing(db, bound, period, account, keyword, project, page, size):
    from app.services.finance_ledger_sync import source_url
    found = []
    total = Decimal("0.00")
    for s, row in records(bound):
        v = row["values"]
        day = _issued_on(v)
        issued = day.isoformat() if day else ""
        if (account or (period and not issued.startswith(period)) or
                (project and v.get("project") != project) or
                (keyword and keyword.casefold() not in ledger.search_text(v).casefold())):
            continue
        total += Decimal(v.get("net") or "0")
        found.append((s, row, issued))
    # 先排完整筛选结果再分页。同日保留原表顺序，缺失或无效日期放最后。
    found.sort(key=lambda item: item[2], reverse=True)
    items = []
    for s, row, issued in found[(page - 1) * size:page * size]:
        origin = {"title": s.title, "url": source_url(s), "sheet": row["sheet"], "row": row["row"]}
        items.append({"id": row["id"], "kind": "invoice", "values": row["values"], "period": issued[:7],
                      "can_delete": False, "cash_category": None, "source": {"online": origin,
                      "filename": s.title, "sheet": row["sheet"], "row": row["row"],
                      "imported_at": s.synced_at, "batch": None}})
    ledger.attach_invoice_feedback(db, items)
    return page_data(items, len(found), page, size, accounts=[],
                     totals={"inflow": total.quantize(fields.CENT, rounding=ROUND_HALF_UP),
                             "outflow": fields.ZERO, "fee": fields.ZERO},
                     invoice_source={"title": "、".join(s.title for s in bound),
                        "checked_at": min((s.checked_at for s in bound if s.checked_at), default=None),
                        "ready": all(VIEW in (s.summary or {}) for s in bound),
                        "stale": any(s.last_error or not s.enabled for s in bound),
                        "columns": sorted({k for s in bound for sheet in (s.summary or {}).get("sheets", [])
                                           for k in sheet.get("columns", {})})})
