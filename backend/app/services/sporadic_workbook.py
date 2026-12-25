"""Sporadic amounts from the two collection sheets, linked to their contract feedback."""
from decimal import Decimal

from app.core.response import not_found
from app.services import business_record_access as access, business_workbook as source, contract_workbook_layout as layout

KIND = "workbook-sporadic"
COLLECTION = "workbook-collections"


def sheet_entries(sheet):
    if len(sheet.sporadic_columns) != 1:
        reason = "缺少" if not sheet.sporadic_columns else "存在多个"
        return [], None, f"「{sheet.name}」{reason}「小额零星回款」列，请核对表头。"
    col = sheet.sporadic_columns[0]
    column = source.get_column_letter(col)
    fields = sheet.fields
    entries = []
    unreadable = 0
    for n, row in sorted(sheet.rows.items()):
        if n <= sheet.header or n in sheet.removed_rows or (n, col) in sheet.anchors:
            continue
        name = layout.present(sheet.value(n, fields["name"], inherit=True))
        if not name or layout.TOTAL.match(name) or layout.TOTAL.match(layout.text(sheet.value(n, 1))):
            continue
        value = sheet.value(n, col)
        raw = sheet.raw(n, col)
        has_error = isinstance(raw, dict) and raw.get("error")
        amount = None if has_error else source.number(value)
        if amount is None:
            if layout.present(value) or (isinstance(raw, dict) and (raw.get("error") or raw.get("formula"))):
                unreadable += 1
            continue
        root = sheet.rows.get(row.get("parent"), row)
        identity = source.workbook_identity(root)
        entries.append({"id": f"{sheet.id}:{n}", "amount": source.decimal_text(amount),
                        "name": name, "customer": sheet.display(n, fields["customer"], inherit=True),
                        "owner_name": sheet.project(row).get("owner"),
                        "sheet_id": sheet.id, "sheet_name": sheet.name, "cell": f"{column}{n}",
                        "feedback_row": root["row"] if identity else None, "identity": identity})
    warning = f"「{sheet.name}」有 {unreadable} 个非数值或公式异常的单元格，合计仅含可读取的数值。" if unreadable else None
    return entries, column, warning


def total_amount(entries):
    return source.decimal_text(sum((Decimal(row["amount"]) for row in entries), Decimal("0.00")))


def visible_entries(db, p, sheet):
    rows, column, warning = sheet_entries(sheet)
    rows = access.workbook_rows(db, p, rows, owner_field="owner_name")
    # An amount on a continuation row can have a different owner from the
    # parent contract. Sharing feedback requires visibility of both.
    roots = {item["row"] for item in access.workbook_rows(db, p, sheet.items)}
    for row in rows:
        if row["feedback_row"] not in roots:
            row["feedback_row"] = None
    return rows, column, warning


def listing(db, p, *, sheet_id="", keyword="", page=1, size=30):
    from app.services.collection_workbook import _add_followups

    workbook = source.active_source(db, p, "collections")
    if workbook is None:
        return {"active": False}

    sheets = source.collection_sheets(workbook)
    if sheet_id and sheets and sheet_id not in {sheet.id for sheet in sheets}:
        raise not_found("零星回款来源子表")
    warnings = [] if sheets else ["回款情况的两张固定来源子表尚未完整同步。"]
    term = layout.norm(keyword)
    entries, briefs = [], []
    complete = bool(sheets)
    for sheet in sheets:
        rows, column, warning = visible_entries(db, p, sheet)
        briefs.append({"id": sheet.id, "name": sheet.name, "column": column})
        if sheet_id and sheet.id != sheet_id:
            continue
        if warning:
            warnings.append(warning)
        complete = complete and column is not None
        entries.extend(row for row in rows if not term or any(
            term in layout.norm(row[key]) for key in ("name", "customer", "owner_name")))

    total = len(entries)
    if size is None:
        size = max(1, total)
    page = min(page, max(1, (total + size - 1) // size))
    items = entries[(page - 1) * size:page * size]
    for row in items:
        row.pop("identity")
        row["latest_feedback"] = None
        row["row"] = row["group_row"] = row["feedback_row"]
    _add_followups(db, workbook, p, [row for row in items if row["feedback_row"]])
    return {"active": True, "source": source.source_info(workbook, p), "sheets": briefs, "warnings": warnings,
            "amount": total_amount(entries) if complete else None, "total": total, "page": page, "size": size, "items": items}
