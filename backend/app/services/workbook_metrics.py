"""Metrics owned by the source-backed contract/collection/opportunity modules.

The board consumes these same module records and supplies their filters as
drilldowns. It does not query the old, mixed-source financial/business ledgers.
"""
import re
from collections import Counter
from datetime import date
from decimal import Decimal

from app.core.response import bad_request
from app.services import business_workbook as source


def between(rows, start, end):
    return [r for r in rows if r.get("date_value") and str(start) <= r["date_value"] <= str(end)]


def amount(rows, field="amount"):
    values = [Decimal(r[field]) for r in rows if r.get(field) is not None]
    return sum(values, Decimal(0)) if values or not rows else None


def contract_metrics(wb, start, end):
    rows = between(source.performance_rows(wb), start, end)
    return {"amount": amount(rows), "count": len(rows), "missing_amount": sum(r.get("amount") is None for r in rows),
            "drill": {"path": "/contracts", "query": {"sheet": "all", "start": str(start), "end": str(end)}},
            "rows": rows}


def opportunity_metrics(wb, start, end, *, rows=None):
    sheet = source.opportunity_sheet(wb)
    rows = between(sheet.items if rows is None else rows, start, end) if sheet else []
    sid = sheet.id if sheet else ""
    return {"amount": None, "count": len(rows),
            "drill": {"path": "/opportunities", "query": {"sheet": sid, "start": str(start), "end": str(end)}}}


COMPLETED_PAYMENT = r"已完成本月回款|已回款|已收到|已收款|已到账"
PAYMENT_EVENT = re.compile(
    r"(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日(?:" + COMPLETED_PAYMENT + r")([\d,.]+)(万元|元)"
)


def _receipt_rows(wb, sheet, row, col, period, payments):
    number = row["row"]
    text = sheet.display(number, col)
    identity = source.workbook_identity(sheet.rows.get(row["group_row"]))
    occurrences = Counter()
    for index, (when, payment) in enumerate(payments):
        signature = (when or "", format(payment.normalize(), "f"))
        occurrences[signature] += 1
        receipt_key = (source.workbook_deletion_key(wb.id, sheet.id, "\n".join(
            (identity, period, *signature, str(occurrences[signature])))) if identity else None)
        value = source.decimal_text(payment)
        yield {**row, "id": f"{sheet.id}:{number}:{col}:{index}", "date": when, "date_value": when,
               "amount": value, "received": value, "outstanding": None, "progress": text,
               "receipt_cell": f"{source.get_column_letter(col)}{number}", "deletion_key": receipt_key, "issues": []}


def _progress_receipts(wb, sheet, col, period):
    rows, unresolved = [], False
    for row in sheet.source_items:
        value = sheet.value(row["row"], col)
        numeric = source.number(value)
        text = source.layout.norm(sheet.display(row["row"], col))
        events = []
        if numeric is not None:
            events = [(None, numeric)]
        else:
            for year, month, day, amount_text, unit in PAYMENT_EVENT.findall(text):
                try:
                    when = date(int(year or period[:4]), int(month), int(day))
                except ValueError:
                    continue
                payment = source.number(amount_text + unit)
                if when.strftime("%Y-%m") == period and payment is not None:
                    events.append((when.isoformat(), payment))
            unresolved |= not events and bool(re.search(COMPLETED_PAYMENT, text))
        rows.extend(_receipt_rows(wb, sheet, row, col, period, events))
    return rows, unresolved


def _same_day_settlements(wb, sheet, period):
    trailing = source.layout.contract_trailing_columns(sheet.source, sheet.profile)
    col = trailing.get("paid_on")
    if col is None:
        return []
    rows = []
    for row in sheet.source_items:
        record = sheet.rows[row["row"]]["record"]
        paid_on = record.get("paid_on")
        received = record.get("received")
        # The date may be the last instalment. Only a fully settled contract
        # signed and paid that day can use the cumulative amount as one receipt.
        if (paid_on and paid_on.startswith(period + "-") and paid_on == record.get("sign_date")
                and received and received == record.get("amount") and record.get("outstanding") == "0.00"
                and record.get("receipt_events") == [{"date": paid_on, "amount": received}]):
            rows.extend(_receipt_rows(wb, sheet, row, col, period, [(paid_on, Decimal(received))]))
    return rows


def collection_periods(wb):
    """Read reconciled monthly progress and same-day settlements from the pinned source."""
    sheets = source.collection_sheets(wb)
    years = {m[1] for s in sheets if s.profile == "sales" and (m := re.search(r"(20\d{2})年", s.name))}
    if len(years) != 1:
        return {}
    year = int(next(iter(years)))
    periods = {}
    for sheet in sheets:
        seen = set()
        for col in sheet.columns:
            period, label = source.layout.month_column(sheet.label(col), year)
            if label != "回款进度":
                continue
            bucket = periods.setdefault(period, {"rows": [], "controls": [], "issues": [], "dated": False})
            if period in seen:
                bucket["issues"].append(f"{sheet.name}有重复的月度回款进度列")
                continue
            seen.add(period)
            totals = []
            for n, raw in sheet.rows.items():
                if n <= sheet.header:
                    continue
                value = sheet.value(n, col)
                if not raw.get("record") and not raw.get("parent") and sheet.value(n, sheet.fields["name"]) in (None, ""):
                    total = source.number(value)
                    if total is not None:
                        totals.append((n, total))
            rows, unresolved = _progress_receipts(wb, sheet, col, period)
            calculated = amount(rows)
            if not totals and not rows and not unresolved:
                rows = _same_day_settlements(wb, sheet, period)
                bucket["dated"] |= bool(rows)
            elif len(totals) != 1 or calculated != totals[0][1]:
                bucket["issues"].append(f"{sheet.name}月度回款明细与原表合计尚未核对一致")
            else:
                n, total = totals[0]
                bucket["controls"].append({"field": "received", "cell": f"{sheet.name} · {source.get_column_letter(col)}{n}",
                    "source": str(total), "calculated": str(calculated), "difference": "0.00", "matches": True})
            removed = getattr(wb, "_removed_receipt_keys", frozenset())
            bucket["rows"].extend(row for row in rows
                                  if row["row"] not in sheet.removed_rows and row["deletion_key"] not in removed)
    for bucket in periods.values():
        bucket["available"] = not bucket["issues"] and bool(bucket["controls"] or bucket["dated"])
    return periods


def collection_metrics(wb, period, end=None, *, allowed_rows=None):
    data = collection_periods(wb).get(period)
    if not data or not data["available"]:
        issues = data["issues"] if data else []
        return {"amount": None, "count": None, "rows": [], "available": False,
                "status": "review" if issues else "unreported",
                "note": "；".join(issues) if issues else "原表尚未登记该月实际到账明细"}
    rows = [r for r in data["rows"] if (not end or not r["date_value"] or r["date_value"] <= str(end))
            and (allowed_rows is None or (r["sheet_id"], r["row"]) in allowed_rows)]
    return {**data, "rows": rows, "amount": amount(rows), "count": len(rows), "status": "ready",
            "controls": data["controls"] if allowed_rows is None else [],
            "note": "按原表已登记的实际到账统计" if data["dated"] else "按原表已核对的月度回款进度统计"}


def collection_page(wb, period, page, size, *, allowed_rows, end='', full_access=False):
    if not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", period):
        raise bad_request("请选择有效回款月份")
    result = collection_metrics(wb, period, end, allowed_rows=None if full_access else allowed_rows)
    rows = [r for r in result['rows'] if (r['sheet_id'], r['row']) in allowed_rows] if full_access else result['rows']
    value = source.decimal_text(amount(rows)) if result["available"] else None
    summary = {"count": len(rows), "groups": len(rows), "review_count": 0,
               "amount": {"available": False}, "outstanding": {"available": False},
               "received": {"value": value, "available": result["available"], "numeric_count": len(rows), "missing_count": 0,
                            "label": "明确月度回款"}}
    page = min(page, max(1, (len(rows) + size - 1) // size))
    return {"sheet": {"id": "all", "name": f"{period} 月度回款明细", "profile": "monthly_receipts",
                       "summary": summary, "controls": result.get("controls", []),
                       "receipt_status": result["status"], "receipt_note": result["note"],
                       "warning": result["note"] if result["status"] == "review" else None},
            "summary": summary, "items": [{k: v for k, v in r.items() if k != "_search"} for r in rows[(page-1)*size:page*size]],
            "total": len(rows), "page": page, "size": size, "years": [], "columns": []}
