"""Match recorded receipts against the existing bank journal and retain review decisions."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import json
import re

from sqlalchemy import select

from app.core.audit import log_op
from app.core.permissions import COLLECTION_RECEIPT_REVIEW
from app.core.response import bad_request, conflict, forbidden, not_found
from app.core.timeutil import today
from app.models import FinLedgerEntry, FinLedgerOnlineSource, SysUser, WorkbookCollectionReceiptReview as Review
from app.services import business_record_access as access, business_workbook as source

BANK_TITLE = "收款记录明细表"
PAYMENT_SUFFIX = re.compile(
    r"[-–—_:：·](?:第[一二两三四五六七八九十百\d]+[期笔次]|首期)?"
    r"(?:维保|维护|运维|服务|终验|初验|验收|进度|结算|设备|安装|集成|质保|履约|预付|合同)?"
    r"(?:尾款|回款|款项|款)$"
)


def inputs(db, wb, periods):
    if db is None or wb.id is None or not periods:
        return {}, {}
    decisions = {review.issue_key: review for review in db.scalars(
        select(Review).where(Review.workbook_id == wb.id, Review.period.in_(periods)).order_by(Review.id)
    )}
    bank_sources = db.scalars(select(FinLedgerOnlineSource).where(
        FinLedgerOnlineSource.kind == "bank_receipt", FinLedgerOnlineSource.title == BANK_TITLE,
        FinLedgerOnlineSource.enabled.is_(True), FinLedgerOnlineSource.source_version.is_not(None),
    )).all()
    if len(bank_sources) != 1:
        return decisions, {}
    [bank] = bank_sources
    projects = bank.summary.get("bank_projects")
    issues = bank.summary.get("issues", [])
    counts = bank.summary.get("counts", {})
    # The ledger intentionally retains posted rows while source corrections are
    # pending. Those rows must not be used as fresh proof.
    issue_count = sum(counts.get(kind, 0) for kind in ("corrections", "missing", "conflicts", "invalid"))
    if projects is None and issue_count > len(issues):
        return decisions, {}
    disputed = {(item["sheet"], item["row"]) for item in issues}
    first, last = min(periods), max(periods)
    ledger = FinLedgerEntry
    cols = (ledger.identity, ledger.ledger_date, ledger.values["project"].as_string(), ledger.inflow,
            ledger.source_sheet, ledger.source_row)
    receipts = defaultdict(list)
    for identity, day, project, amount, sheet, row in db.execute(select(*cols).join(
        FinLedgerOnlineSource, ledger.online_source_id == FinLedgerOnlineSource.id,
    ).where(
        ledger.online_source_id == bank.id, FinLedgerOnlineSource.source_version == bank.source_version,
        ledger.kind == "bank_receipt", ledger.deleted_at.is_(None), ledger.inflow > 0,
        ledger.ledger_date <= today(), ledger.period.between(first, last),
    )):
        if projects is not None:
            # New snapshots only index rows with a verified identity and
            # signature. Removed labels and disputed transactions drop out.
            if identity not in projects:
                continue
            sheet, row, project = projects[identity]
        elif (sheet, row) in disputed:
            continue
        if day and project:
            receipts[day.strftime("%Y-%m"), source.layout.norm(project)].append(
                (day.isoformat(), amount, f"{BANK_TITLE} · {sheet} 第 {row} 行"))
    return decisions, receipts


def project_receipts(period, bank_rows, project_counts):
    """Index exact project names and names followed by a bank payment description."""
    projects = defaultdict(list)
    for (month, label), receipts in bank_rows.items():
        if month != period:
            continue
        name = label if label in project_counts else PAYMENT_SUFFIX.sub("", label, count=1)
        if name in project_counts:
            # A qualified name or a name used on several worksheet rows needs
            # the exact amount as well as any date stated in the receipt clue.
            require_amount = name != label or project_counts[name] > 1
            projects[name].extend((receipt, require_amount) for receipt in receipts)
    return projects


def candidates(clue, bank_rows):
    day, amount = clue
    return [receipt for receipt, require_amount in bank_rows
            if (amount is not None or (day and not require_amount))
            and (day is None or receipt[0] == day)
            and (amount is None or receipt[1] == amount)]


def issue(kind, sheet, period, cells, evidence, decisions, *, identity="", row=None, **details):
    key = sha256(json.dumps([kind, sheet.id, period, identity, evidence], ensure_ascii=False,
                            sort_keys=True, default=str).encode()).hexdigest()
    saved = decisions.get(key)
    return {"key": key, "kind": kind, "sheet_id": sheet.id, "sheet_name": sheet.name, "cells": cells, "row": row,
            "version": saved.id if saved else None, "decision": saved if saved and saved.action != "reopen" else None,
            **details}


def can_manage(p):
    return p.has_menu("collections") and (
        p.can(COLLECTION_RECEIPT_REVIEW) or (access.unrestricted(p) and p.can("receivables:correct"))
    )


def visible(items, allowed):
    if allowed is None:
        return items
    return [item for item in items if (item["sheet_id"], item["row"]) in allowed]


def resolved(item):
    return item["decision"] is not None or bool(item.get("automatic"))


def summary(period, data, allowed):
    items = visible(data["review_items"], allowed) if data else []
    pending = [item for item in items if not resolved(item)]
    return {"period": period, "pending": len(pending), "handled": len(items) - len(pending),
            "only_subtotals": bool(pending) and all(item.get("control") for item in pending)}


def listing(db, wb, p, period):
    from app.services import workbook_metrics

    workbook_metrics.validate_collection_period(period)
    bucket = workbook_metrics.collection_periods(wb, period=period).get(period)
    allowed = source.collection_row_scope(db, wb, p)
    items = visible(bucket["review_items"], allowed) if bucket else []
    author_ids = {item["decision"].author_id for item in items if item["decision"]}
    names = dict(db.execute(select(SysUser.id, SysUser.name).where(SysUser.id.in_(author_ids))).all()) if author_ids else {}
    result = []
    for item in items:
        item = {**item}
        saved = item.pop("decision")
        if saved:
            item["decision"] = {"action": saved.action, "reason": saved.reason, "payments": saved.payments,
                                "author": names.get(saved.author_id), "at": saved.created_at}
        else:
            item["decision"] = None
        result.append(item)
    result.sort(key=lambda item: (resolved(item), item["kind"] == "control"))
    return {**summary(period, bucket, allowed), "revision": wb.revision, "can_manage": can_manage(p),
            "source_url": source.source_info(wb, p)["url"], "items": result}


def save(db, p, period, key, body, *, ip=None):
    from app.services import contract_workbook_sync, workbook_metrics

    wb = source.active_source(db, p, "collections")
    if wb is None:
        raise not_found("回款来源")
    if not can_manage(p):
        raise forbidden("处理回款核对需要回款核对管理权限")
    workbook_metrics.validate_collection_period(period)
    contract_workbook_sync.lock(db, wb.source_key)
    db.refresh(wb)
    if wb.revision != body.revision:
        raise conflict("企微原表已更新，请刷新后重新核对")
    bucket = workbook_metrics.collection_periods(wb, period=period).get(period)
    allowed = source.collection_row_scope(db, wb, p)
    items = visible(bucket["review_items"], allowed) if bucket else []
    item = next((item for item in items if item["key"] == key), None)
    if item is None or item["version"] != body.expected_review_id:
        raise conflict("核对依据或处理状态已更新，请刷新后重试")

    if body.action == "reopen":
        if not resolved(item) or body.payments:
            raise bad_request("该项当前无法重新打开")
    elif resolved(item) or body.action not in item["actions"]:
        raise bad_request("该项当前无法执行这个处理")
    if body.action == "confirm":
        if not body.payments or any(payment.date.strftime("%Y-%m") != period or payment.date > today()
                                    for payment in body.payments):
            raise bad_request("请填写该月已实际到账的日期和金额")
        signatures = {(payment.date.isoformat(), payment.amount) for payment in body.payments}
        covered = {(r["date"], Decimal(r["amount"])) for r in item.get("verified", [])}
        if len(signatures) != len(body.payments) or any((day, value) in covered or (None, value) in covered
                                                       for day, value in signatures):
            raise bad_request("该笔金额和日期已列入核对明细，请检查是否重复")
    elif body.payments:
        raise bad_request("此处理无需填写到账明细")

    payments = [{"date": payment.date.isoformat(), "amount": source.decimal_text(payment.amount)}
                for payment in body.payments]
    evidence = {k: v for k, v in item.items() if k not in {"decision", "actions"}}
    decision = Review(workbook_id=wb.id, period=period, issue_key=key, source_revision=wb.revision,
                      author_id=p.id, action=body.action, reason=body.reason, evidence=evidence, payments=payments)
    db.add(decision)
    db.flush()
    log_op(db, p.id, "collections.receipt_review", "workbook_receipt_review", decision.id,
           after={"period": period, "cells": item["cells"], "sheet": item["sheet_name"], "action": body.action}, ip=ip)
    db.commit()
    return listing(db, wb, p, period)
