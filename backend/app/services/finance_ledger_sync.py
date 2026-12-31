"""Reconcile verified WeCom originals with the same independent finance ledgers."""
import logging
from collections import Counter, defaultdict
from uuid import uuid4

from sqlalchemy import and_, or_, select

from app.core.audit import log_op
from app.core.data_sync import SYNC_MINUTES
from app.core.response import BizError, conflict
from app.core.timeutil import utcnow
from app.models import FinLedgerEntry, FinLedgerImport, FinLedgerOnlineSource
from app.services import finance_ledger_fields as fields
from app.services import finance_ledger_online as online, finance_ledgers as ledger
from app.services import invoice_register

log = logging.getLogger(__name__)
JOB = "finance_ledger_wecom_sync"
ISSUE_LIMIT = 60
ANCHORS = {
    "bank_receipt": ("date", "account", "payer"),
    "bank_expense": ("date", "account", "payee", "approval_no"),
    "cash_journal": ("date", "account", "counterparty", "summary", "approval_no"),
    "invoice": ("date", "issuer", "customer", "project"),
    "collection_receipt": ("date", "invoice_date", "issuer", "name"),
}


def source_url(source):
    return f"https://doc.weixin.qq.com/sheet/{source.docid}"


def anchor(kind, values):
    if kind == "cash_journal":
        if fields.is_opening(values):
            period = (values.get("date") or values.get("period") or "")[:7]
            return ("opening", period) if period else None
        if not (values.get("summary") or values.get("approval_no")):
            return None
    if kind == "bank_expense" and not values.get("approval_no"):
        return None
    if not values.get("date"):
        return None
    return tuple(values.get(key) or "" for key in ANCHORS[kind])


def location(entry):
    position = entry.online_position or {}
    return position.get("sheet", entry.source_sheet), position.get("row", entry.source_row)


def cohort(db, source):
    entry = FinLedgerEntry
    imported = FinLedgerImport
    stmt = select(entry).join(imported, imported.id == entry.import_id).where(
        entry.kind == source.kind,
        or_(entry.online_source_id == source.id if source.id is not None else False,
            and_(entry.online_source_id.is_(None), imported.filename == source.legacy_filename)),
    ).order_by(entry.id.desc())
    entries = list(db.scalars(stmt))
    # Earlier revoked uploads of the same workbook are superseded by its latest
    # import for that tab. A deletion from a current batch is retained.
    last_batch = {}
    for row in entries:
        last_batch[row.source_sheet] = max(last_batch.get(row.source_sheet, 0), row.import_id)
    return [row for row in entries if row.deleted_at is None or row.online_source_id is not None
            or row.import_id == last_batch[row.source_sheet]]


def _index_bank_project(projects, row):
    # The project can be filled in after posting. It is deliberately separate
    # from the transaction identity and the original accounting values.
    if projects is not None and row["values"].get("project"):
        projects[row["identity"]] = [row["sheet"], row["row"], row["values"]["project"]]


def prepare(db, source, tabs, *, bank_projects=None):
    rows, sheets, placeholders = online.prepared_rows(source, tabs)
    old_rows = cohort(db, source)
    entries = {entry.id: entry for entry in old_rows}
    active = {entry.identity: entry for entry in old_rows if entry.deleted_at is None}
    removed = {}
    for entry in old_rows:
        if entry.deleted_at is not None:
            removed.setdefault(entry.identity, entry)
    identities = Counter(row["identity"] for row in rows if not row["errors"])
    occupied = dict(db.execute(select(FinLedgerEntry.identity, FinLedgerEntry.id).where(
        FinLedgerEntry.deleted_at.is_(None), FinLedgerEntry.identity.in_(identities.keys()))).all()) if identities else {}
    counts = Counter(sheets=len(sheets), rows=len(rows), placeholders=placeholders)
    issues, seen, candidates = [], set(), []
    labels = {field.key: field.label for field in fields.LEDGERS[source.kind].fields}

    def note(sheet, number, text):
        if len(issues) < ISSUE_LIMIT:
            issues.append({"sheet": sheet, "row": number, "message": text})

    def same_tab(entry, row):
        if entry.online_position:
            return entry.online_position["sheet_id"] == sheets[row["group"]]["id"]
        return entry.source_sheet == row["sheet"]

    for row in rows:
        if row["errors"]:
            counts["invalid"] += 1
            message = "；".join(f"{labels.get(key, key)} · {msg}" for key, msg in row["errors"].items())
            note(row["sheet"], row["row"], message)
            continue
        identity = row["identity"]
        if identities[identity] != 1:
            counts["conflicts"] += 1
            note(row["sheet"], row["row"], "在多处出现同一台账标识，请核对")
            continue
        prior = active.get(identity)
        if prior is not None and same_tab(prior, row):
            seen.add(prior.id)
            counts["existing"] += 1
            if prior.signature != row["signature"]:
                counts["corrections"] += 1
                note(row["sheet"], row["row"], "已入账的同一编号在原表有差异，请核对")
            elif prior.online_source_id is None:
                counts["verified_legacy"] += 1
            else:
                _index_bank_project(bank_projects, row)
        elif identity in occupied:
            counts["existing"] += 1
            if occupied[identity] not in entries:
                note(row["sheet"], row["row"], "工作台已有该记录，沿用已有来源")
        elif identity in removed and same_tab(removed[identity], row):
            counts["removed"] += 1
        else:
            candidates.append(row)

    old_anchors = defaultdict(list)
    for entry in old_rows:
        if (key := anchor(source.kind, entry.values)) is not None:
            old_anchors[(location(entry)[0], key)].append(entry)
    row_anchors = Counter((row["sheet"], anchor(source.kind, row["values"])) for row in rows if not row["errors"])
    new_rows = []
    for row in candidates:
        key = (row["sheet"], anchor(source.kind, row["values"]))
        prospects = old_anchors.get(key, [])
        if len(prospects) == 1 and row_anchors[key] == 1 and same_tab(prospects[0], row) and prospects[0].id not in seen:
            prior = prospects[0]
            if prior.deleted_at is None:
                seen.add(prior.id)
                counts["corrections"] += 1
                note(row["sheet"], row["row"], "与已入账记录相似且内容有变化，请核对")
            else:
                counts["removed"] += 1
        else:
            new_rows.append(row)

    # Keep prior posted rows when the source no longer identifies them. If any
    # row is unresolved on a tab, allow only transactions appended beyond its
    # existing dates and positions, so an uncertain correction cannot duplicate it.
    missing = [entry for entry in old_rows if entry.deleted_at is None and entry.id not in seen]
    missing_tabs = {location(entry)[0] for entry in missing}
    counts["missing"] = len(missing)
    ends = defaultdict(lambda: (0, ""))
    for entry in old_rows:
        name, number = location(entry)
        last_row, last_date = ends[name]
        day = entry.ledger_date.isoformat() if entry.ledger_date else ""
        ends[name] = max(number, last_row), max(day, last_date)
    for entry in missing:
        note(*location(entry), "原表未找到可唯一对应的记录，保留原台账")
    additions = []
    for row in new_rows:
        last_row, last_date = ends[row["sheet"]]
        if row["sheet"] in missing_tabs and (row["row"] <= last_row or row["values"]["date"] < last_date):
            counts["conflicts"] += 1
            note(row["sheet"], row["row"], "可能是既有记录的调整，待核对")
        else:
            additions.append((row, sheets[row["group"]]["id"]))
    counts["new"] = len(additions)
    meta = {"sheets": list(sheets.values()), "issues": issues, "counts": dict(counts)}
    return additions, meta


def publish(db, source, version, tabs, *, first=False):
    ledger.lock_ledger(db)
    # Respect the historical posting rules independently of the current receivables view.
    current = invoice_register.parse(source, tabs) if source.kind == "invoice" else None
    bank_projects = {} if source.kind == "bank_receipt" else None
    additions, summary = prepare(db, source, tabs, bank_projects=bank_projects)
    counts = summary["counts"]
    if first and not counts.get("verified_legacy"):
        raise conflict("在线文档还未与原导入批次核对出一致记录，无法启用自动入账")

    if additions:
        result = {"inserted": counts["new"], "skipped": 0, "inserted_by_kind": {source.kind: counts["new"]},
                  "selection": {source.kind: counts["new"]}, "online_source": source.title, "source_version": version}
        batch = FinLedgerImport(token=uuid4().hex, owner_id=source.reader_id, filename=f"企微同步 · {source.title}",
                                draft={}, result=result)
        db.add(batch)
        db.flush()
        for row, sheet_id in additions:
            _index_bank_project(bank_projects, row)
            entry = FinLedgerEntry(import_id=batch.id, source_sheet=row["sheet"], source_row=row["row"], kind=source.kind)
            ledger.apply_entry_values(entry, row)
            entry.online_source_id = source.id
            entry.online_position = {"sheet_id": sheet_id, "sheet": row["sheet"], "row": row["row"],
                                     "title": source.title, "url": source_url(source)}
            db.add(entry)

    if current is not None:
        db.flush()
        summary = invoice_register.snapshot(db, source, *current)
    source.checked_at = source.synced_at = utcnow()
    source.source_version, source.last_error = version, None
    source.summary = {**summary, "bank_projects": bank_projects} if bank_projects is not None else summary
    log_op(db, source.reader_id, "finance_ledger.online_sync", "fin_ledger_online_source", source.id,
           after={"version": version, **counts})
    return public_summary(source)


def refresh(db, ident):
    source = db.get(FinLedgerOnlineSource, ident)
    if not source or not source.enabled:
        return {}
    previous = source.source_version
    if source.kind == "invoice" and source.config.get("invoice_replica"):
        return invoice_register.pull(db, source)
    # Existing installations also need the latest labels when the document
    # revision has not changed since the last accounting sync.
    backfill = bool(previous and source.kind == "bank_receipt" and "bank_projects" not in source.summary)
    invoice_backfill = source.kind == "invoice" and previous and invoice_register.VIEW not in (source.summary or {})
    version, tabs = online.read(db, source, force=bool(backfill or invoice_backfill))
    db.refresh(source, with_for_update=True)
    if not source.enabled or source.source_version != previous:
        db.rollback()
        return {}
    if tabs is not None and invoice_backfill and version == previous:
        ledger.lock_ledger(db)
        source.summary = invoice_register.snapshot(db, source, *invoice_register.parse(source, tabs))
        source.checked_at = source.synced_at = utcnow()
        source.last_error = None
        summary = public_summary(source)
        log_op(db, None, "finance_ledger.invoice_view", "fin_ledger_online_source", source.id,
               after={"version": version, **summary["counts"]})
    elif tabs is not None and backfill and version == previous:
        ledger.lock_ledger(db)
        projects = {}
        prepare(db, source, tabs, bank_projects=projects)
        source.summary = {**source.summary, "bank_projects": projects}
        source.checked_at, source.last_error = utcnow(), None
        summary = {}
    elif tabs is None:
        source.checked_at, source.last_error = utcnow(), None
        summary = {}
    else:
        summary = publish(db, source, version, tabs, first=previous is None)
    db.commit()
    return summary


def scheduled(db, source_id=None):
    query = select(FinLedgerOnlineSource.id).where(FinLedgerOnlineSource.enabled.is_(True)).order_by(FinLedgerOnlineSource.id)
    if source_id is not None:
        query = query.where(FinLedgerOnlineSource.id == source_id)
    ids = list(db.scalars(query))
    inserted, failures = 0, []
    for ident in ids:
        try:
            summary = refresh(db, ident)
            counts = summary.get("counts", {})
            inserted += counts.get("new", 0)
        except Exception as exc:
            db.rollback()
            source = db.get(FinLedgerOnlineSource, ident)
            if source is not None:
                reason = exc.message if isinstance(exc, BizError) else "企微财务表读取或校验失败"
                if not isinstance(exc, BizError):
                    log.exception("Finance source sync failed for source %s", ident)
                source.checked_at, source.last_error = utcnow(), reason[:500]
                failures.append(source.title)
                db.commit()
    return {"rows": inserted, "status": "failed" if failures else "success",
            "message": f"检查 {len(ids)} 份财务原表，新增 {inserted} 笔"
            + (f"，读取失败 {len(failures)} 份，沿用上次数据" if failures else "")}


def public_summary(source):
    return {key: value for key, value in (source.summary or {}).items()
            if key not in {"bank_projects", invoice_register.VIEW}}


def source_views(db, kind):
    return [{"title": source.title, "url": source_url(source), "enabled": source.enabled,
             "checked_at": source.checked_at, "synced_at": source.synced_at, "source_version": source.source_version,
             "interval_minutes": SYNC_MINUTES, "last_error": source.last_error, "summary": public_summary(source)}
            for source in db.scalars(select(FinLedgerOnlineSource).where(FinLedgerOnlineSource.kind == kind)
                                    .order_by(FinLedgerOnlineSource.id))]
