"""Local corrections for a uniquely identified contract. Keep the raw cells and follow-up keys intact."""
from datetime import date
from decimal import Decimal
from hashlib import sha256
import re

from sqlalchemy import select

from app.core.audit import log_op
from app.core.deletion import verify_deletion
from app.core.permissions import COLLECTION_PROJECT_EDIT, PERFORMANCE_PROJECT_EDIT
from app.core.response import BizError, bad_request, conflict, forbidden, not_found
from app.models import SysUser, WorkbookCollectionEdit
from app.services import business_record_access as access, business_workbook as source

EDIT_BUTTONS = {"collections": COLLECTION_PROJECT_EDIT, "contracts": PERFORMANCE_PROJECT_EDIT}
TEXT_LIMITS = {"name": 500, "customer": 300, "owner": 64, "note": 2000, "region": 80}
FIELDS = {*TEXT_LIMITS, "date_value", *source.METRICS}
LABELS = {"name": "合同名称", "customer": "客户", "owner": "负责人", "date_value": "签订日期",
          "amount": "合同金额", "received": "已收金额", "outstanding": "未收金额", "note": "备注", "region": "区域"}


def row_key(wb, sheet, number):
    identity = source.workbook_identity(sheet.rows.get(number))
    if not identity:
        return None
    # The displayed name/customer may change. Always match against the unmodified source identity.
    parts = [str(wb.id), wb.source_key, wb.config.get("docid") or "", sheet.id, identity]
    return sha256("\n".join(parts).encode()).hexdigest()


def load(db, wb):
    rows = db.scalars(select(WorkbookCollectionEdit).where(
        WorkbookCollectionEdit.workbook_id == wb.id).execution_options(populate_existing=True))
    wb._collection_edits = {item.row_key: item for item in rows}


def project(wb, sheet, item):
    """Apply only display fields. Receipt reconciliation and row identity use the original records."""
    number = item["row"]
    key = row_key(wb, sheet, number)
    edit = getattr(wb, "_collection_edits", {}).get(key)
    if not edit or not edit.changes:
        return item
    # A later source version can merge cells that used to be independent.
    locked = _locked_money(sheet, item)
    changes = {k: v for k, v in edit.changes.items() if k not in locked}
    result = {**item, **changes, "edited_fields": sorted(edit.changes),
              "source_changed": len(changes) != len(edit.changes) or
                                any(item.get(k) != value for k, value in edit.original.items())}
    if "date_value" in changes:
        result["date"] = changes["date_value"]
    if changes.keys() & set(source.METRICS):
        issues = list(result["issues"])
        for field in source.METRICS:
            if field in changes:
                result[field + "_text"] = changes[field]
                label = sheet.label(sheet.fields[field])
                issues = [msg for msg in issues if msg != f"{label}未填写数值，未计入金额合计"]
        mismatch = "原表合同金额与已收、未收之和不同，按原值分别展示"
        issues = [msg for msg in issues if msg != mismatch]
        if _inconsistent(result):
            issues.append("合同金额与已收、未收之和不同，请核对工作台修改和最新原表")
        result["issues"] = issues
    columns = {sheet.fields[k if k != "date_value" else "date"]: str(v or "") for k, v in changes.items()}
    result["_search"] = source.layout.norm(" ".join(
        columns[c] if c in columns else (sheet.display(number, c, inherit=True) or "") for c in sheet.search_columns))
    return result


def _inconsistent(row):
    total, paid, due = (row.get(k) for k in source.METRICS)
    return None not in (total, paid, due) and Decimal(total) != Decimal(paid) + Decimal(due)


def _locked_money(sheet, item):
    number = item["row"]
    shared = set(sheet.anchors.values())
    locked = []
    for field in source.METRICS:
        position = number, sheet.fields[field]
        if position in sheet.anchors or position in shared:
            locked.append(field)
    if item.get("collection_amount_state") in {"excluded", "review"} and "amount" not in locked:
        locked.append("amount")
    return locked


def _performance_items(wb, items):
    # Revenue uses the full contract amount. Preserve shared amount locks from the collection review.
    from app.services import collection_amounts
    if not wb.config.get(collection_amounts.CONFIG):
        return items
    try:
        reviewed = collection_amounts.apply(wb, items)
    except BizError:
        # Invalid collection configuration must not interrupt reads or unlock a disputed amount.
        return [{**item, "collection_amount_state": "review"} for item in items]
    return [{**item, "collection_amount_state": review.get("collection_amount_state")}
            for item, review in zip(items, reviewed, strict=True)]


def attach_performance_controls(wb, items, p):
    if not p.has_menu("contracts") or not p.can(PERFORMANCE_PROJECT_EDIT) or not items:
        return
    sheets = {s.id: s for s in source.performance_sources(wb).values()}
    for item, reviewed in zip(items, _performance_items(wb, items), strict=True):
        item["edit"] = controls(wb, sheets[item["sheet_id"]], reviewed, p, view="contracts")


def controls(wb, sheet, item, p, *, view="collections"):
    key = row_key(wb, sheet, item["row"])
    if not key:
        return None
    edit = getattr(wb, "_collection_edits", {}).get(key)
    version = edit.version if edit else 0
    # Both pages update one row version, but an edit request must come from the authorized page.
    prefix = "contracts:" if view == "contracts" else ""
    token = sha256(f"{prefix}{key}:{version}".encode()).hexdigest()
    can_region = view == "contracts" and "region" in sheet.fields
    fields = set(edit.changes) if edit else set()
    if not can_region:
        fields.discard("region")
    original = next(r for r in sheet.source_items if r["row"] == item["row"]) if fields else {}
    return {"token": token, "locked_amounts": _locked_money(sheet, item), "can_reassign": p.can_view_all_business,
            "can_edit_region": can_region,
            "originals": {k: original.get(k) for k in fields if k != "owner" or p.can_view_all_business},
            "can_restore": bool(fields and (p.can_view_all_business or "owner" not in fields))}


def _clean(db, changes, item, sheet, control):
    if not changes or changes.keys() - FIELDS:
        raise bad_request("请只提交可修改的项目字段")
    if "region" in changes and not control["can_edit_region"]:
        raise forbidden("只有经营业绩的区域列可以修改区域")
    values = {}
    for field, raw in changes.items():
        value = raw.strip()
        if field in TEXT_LIMITS:
            if not value and field in {"name", "owner"}:
                raise bad_request(f"{LABELS[field]}不能为空")
            if len(value) > TEXT_LIMITS[field] or "\x00" in value:
                raise bad_request(f"{LABELS[field]}内容无效或过长")
            if field == "owner":
                if not control["can_reassign"]:
                    raise forbidden("仅查看本人记录时不能更换负责人")
                ids = access.owner_ids(db, value)
                if not ids or db.get(SysUser, ids[0]).status != 1:
                    raise bad_request("请填写能唯一匹配在职员工的姓名或企业账号")
            values[field] = value or None
        elif field == "date_value":
            try:
                signed = date.fromisoformat(value)
            except ValueError:
                raise bad_request("请填写有效的签订日期") from None
            if (sheet.sales_year and signed.year != sheet.sales_year) or (
                    sheet.profile == "older" and signed.year >= source.FIRST_SALES_YEAR):
                raise bad_request("签订日期超出来源子表年份，跨年度调整请在企微原表处理")
            values[field] = signed.isoformat()
        else:
            if field in control["locked_amounts"]:
                raise bad_request("合并金额或核对中排除的金额不能按单行修改")
            if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", value):
                raise bad_request(f"{LABELS[field]}请填非负数，最多 6 位小数")
            amount = Decimal(value)
            if field == "amount" and amount == 0:
                raise bad_request("合同金额须大于零")
            values[field] = format(amount, ".2f") if amount == amount.quantize(Decimal(".01")) else format(amount, "f")
    if values.keys() & set(source.METRICS):
        candidate = {**item, **values}
        if _inconsistent(candidate):
            raise bad_request("已收金额与未收金额之和应等于合同金额")
        if not control["locked_amounts"] and candidate.get("amount") is not None:
            if any(Decimal(candidate.get(field) or 0) > Decimal(candidate["amount"])
                   for field in ("received", "outstanding")):
                raise bad_request("已收或未收金额不能大于合同金额")
    return values


def save(db, p, view, sheet_id, number, body, *, ip=None):
    from app.services import collection_amounts

    if view not in EDIT_BUTTONS or not p.has_menu(view) or not p.can(EDIT_BUTTONS[view]):
        raise forbidden("未授权修改该模块的项目数据")
    verify_deletion(db, body)
    # Serialize with sync, removal and other editors before rechecking visibility and both revisions.
    wb = source.active_source(db, p, view, lock=True)
    if not wb:
        raise not_found("固定来源")
    if wb.revision != body.revision:
        raise conflict("表格已更新，请刷新后重新打开")
    if view == "contracts":
        sheets = source.performance_sources(wb).values()
        rows = source.visible_performance_rows(db, wb, p)
    else:
        sheets = source.collection_sheets(wb)
        rows = access.workbook_rows(db, p, (r for s in sheets if s.id == sheet_id for r in s.items))
    sheet = next((s for s in sheets if s.id == sheet_id), None)
    current = next((r for r in rows if r["sheet_id"] == sheet_id and r["row"] == number), None)
    if not sheet or not current:
        raise not_found("项目合同")
    item = (_performance_items(wb, [current]) if view == "contracts" else collection_amounts.apply(wb, [current]))[0]
    control = controls(wb, sheet, item, p, view=view)
    if not control or control["token"] != body.edit_token:
        raise conflict("项目已修改或无法唯一识别，请刷新后重新打开")
    key = row_key(wb, sheet, number)
    edit = getattr(wb, "_collection_edits", {}).get(key)
    original = next(r for r in sheet.source_items if r["row"] == number)
    if (view == "collections" and not (edit and edit.changes) and item.get("outstanding") is not None
            and Decimal(item["outstanding"]) == 0):
        raise conflict("项目已结清，请刷新未收项目清单")
    if body.restore:
        if body.changes or not control["can_restore"]:
            raise forbidden("当前项目无法恢复原表值")
        values = control["originals"]
        patch = {k: v for k, v in edit.changes.items() if k not in values}
    else:
        values = _clean(db, body.changes, item, sheet, control)
        patch = {**(edit.changes if edit else {}), **values}
        patch = {k: v for k, v in patch.items() if k not in values or v != original.get(k)}
        if patch == (edit.changes if edit else {}):
            raise bad_request("项目数据没有变化")
    if not edit:
        edit = WorkbookCollectionEdit(workbook_id=wb.id, row_key=key, version=0)
        db.add(edit)
    # Changing an unrelated field should not acknowledge an earlier upstream conflict.
    baseline = edit.original or {}
    edit.changes = patch
    edit.original = {k: original.get(k) if k in values else baseline.get(k) for k in patch}
    edit.updated_by = p.id
    edit.version += 1
    log_op(db, p.id, f"{view}.project.restore" if body.restore else f"{view}.project.edit",
           "workbook_collection_edit", key, before={k: current.get(k) for k in values},
           after={"workbook": wb.id, "sheet": sheet.id, "row": number, "revision": wb.revision,
                  "version": edit.version, "fields": values}, ip=ip)
    db.commit()
    return {"saved": True, "version": edit.version, "restored": not patch}
