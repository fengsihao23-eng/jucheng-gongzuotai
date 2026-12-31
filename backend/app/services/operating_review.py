"""按月记录人工核对差额。保留原始凭证，新增流水仍按原口径累计。"""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.audit import log_op
from app.core.response import bad_request, conflict, forbidden
from app.models import FinOperatingReview, SysUser

ZERO = Decimal("0.00")
Money = Annotated[Decimal, Field(max_digits=14, decimal_places=2, allow_inf_nan=False)]


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    month: int = Field(ge=1, le=12)
    revision: int = Field(ge=0)
    source_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    amounts: dict[str, Money | None] = Field(max_length=15)
    note: str = Field(min_length=1, max_length=300)


def history(db, project, year):
    items = defaultdict(list)
    query = (select(FinOperatingReview, SysUser.name)
             .join(SysUser, SysUser.id == FinOperatingReview.operator_id)
             .where(FinOperatingReview.project_key == project.key, FinOperatingReview.period <= f"{year}-12")
             .order_by(FinOperatingReview.period, FinOperatingReview.revision.desc()))
    for review, name in db.execute(query):
        items[review.period].append((review, name))
    return items


def prior_balance(items, year):
    delta = ZERO
    for period, values in items.items():
        if period < f"{year}-01":
            adjustments = values[0][0].adjustments
            delta += Decimal(adjustments.get("invoiced", 0)) - Decimal(adjustments.get("received", 0))
    return delta


def apply_month(project, period, row, supplied, opening, versions, equipment_basis):
    from app.services.operating_report import UPLOAD
    month = int(period[-2:])
    original = {k: None if k in UPLOAD and (month, k) not in supplied else v for k, v in row.items()}
    fingerprint = [project.key, period, format(opening, ".2f"),
                   {k: format(v, ".2f") if v is not None else None for k, v in original.items()}]
    if equipment_basis:
        fingerprint.append(equipment_basis)
    digest = sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
    latest = versions[0][0] if versions else None
    changes = latest.adjustments if latest else {}
    for key, change in changes.items():
        if key != "profit":
            row[key] += Decimal(change)
            supplied.add((month, key))
    return {"source": original, "source_hash": digest, "revision": latest.revision if latest else 0,
            "equipment_basis": equipment_basis,
            "stale": bool(latest and latest.source_hash != digest), "adjustments": changes,
            "opening": opening, "history": [
                {"revision": review.revision, "author": name, "note": review.note, "at": review.created_at,
                 "adjustments": review.adjustments} for review, name in versions]}


def reconcile(db, p, directory, project, year, body, ip):
    from app.services import operating_access, operating_entries as entries, operating_report as statement
    if not operating_access.can_review(p):
        raise forbidden("没有财务核对权限")
    entries.lock(db, project)
    current = statement.report(db, p, directory, project, year)
    month = current["reconciliation"][body.month - 1]
    if month["source_hash"] != body.source_hash or month["revision"] != body.revision:
        raise conflict("该月来源或核对记录已变化，请刷新后重新核对")
    original = month["source"]
    adjustments = dict(month["adjustments"])
    for key, target in body.amounts.items():
        if key == "profit":
            if not operating_access.writable(p, "profit"):
                raise forbidden("没有调整利润的权限")
            continue
        entries.writable(p, key)
        if target is None:
            adjustments.pop(key, None)
        else:
            diff = target - (original[key] or ZERO)
            if diff or original[key] is None:
                adjustments[key] = format(diff, ".2f")
            else:
                adjustments.pop(key, None)

    # 招待费的两个其中项在分析表中合并展示，核对输入使用拆分前的独立金额。
    values = {k: (v or ZERO) + Decimal(adjustments.get(k, 0)) for k, v in original.items()}
    if "profit" in body.amounts:
        target = body.amounts["profit"]
        calculated = statement.cash_profit(values)
        if target is None or target == calculated:
            adjustments.pop("profit", None)
        else:
            adjustments["profit"] = format(target - calculated, ".2f")
    period = f"{year}-{body.month:02d}"
    revision = body.revision + 1
    db.add(FinOperatingReview(project_key=project.key, period=period, revision=revision,
                              equipment_basis=month["equipment_basis"] if "equipment" in adjustments else None,
                              adjustments=adjustments, source_hash=body.source_hash, note=body.note, operator_id=p.id))
    db.flush()
    # 企微项目的 label: 前缀加上完整标识超过审计索引的 64 字符上限。
    log_op(db, p.id, "operating.reconcile", "fin_operating_review", project.key[-64:],
           before={"period": period, "revision": body.revision, "adjustments": month["adjustments"]},
           after={"project": project.key, "period": period, "revision": revision,
                  "adjustments": adjustments, "note": body.note}, ip=ip)
    db.commit()
    return {"period": period, "revision": revision}
