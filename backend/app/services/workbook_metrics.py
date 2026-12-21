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


COMPLETED_PAYMENT = r"已完成(?:本月)?回款|已回款|已收到|已收款|已到账"
MONEY = r"[¥￥]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:万元|万|元)"
AMOUNT_TOKEN = re.compile(r"(?<![\d,.-])" + MONEY)
PAYMENT_EVENT = re.compile(
    r"(?:((?:20)?\d{2})年)?(\d{1,2})月(\d{1,2})日(" + COMPLETED_PAYMENT + r"|收到|到账|回款):?(" + MONEY + r")"
)
REPORT_MONTH = r"本月|(?:(?:20)?\d{2}年)?\d{1,2}月"
MONTH_PAYMENT = re.compile(
    rf"(?:已完成(?P<completed>{REPORT_MONTH})回款|"
    rf"(?P<stated>{REPORT_MONTH})(?:回款已完成|已完成回款|已回款|已收款|已到账|计划外回款)):?(?P<detail>.+)"
)
COMPLETED_MONTH = re.compile(rf"已完成(?:{REPORT_MONTH})回款|(?:{REPORT_MONTH})(?:回款已完成|计划外回款)")
SPORADIC_PROGRESS = re.compile(r"(?:属于?|已计入|计入)?小额零星回款:?(" + MONEY + r")")
FORECAST = re.compile(r"预计|计划回款|拟回款|尚未|未到账|待付|待到账")
PROGRESS_DATE = re.compile(r"(?:20\d{2}[-/])?\d{1,2}[-/]\d{1,2}")


def _dated_payments(text, period, *, require_year=False, allow_bare_return=False):
    events = []
    for sentence in re.split(r"[;；。\n]", text or ""):
        normalized = source.layout.norm(sentence)
        for match in PAYMENT_EVENT.finditer(normalized):
            if FORECAST.search(normalized[:match.start()]):
                continue
            year, month, day, verb, amount_text = match.groups()
            if (require_year and not year) or (verb == "回款" and not allow_bare_return):
                continue
            calendar_year = int(year or period[:4])
            if calendar_year < 100:
                calendar_year += 2000
            try:
                when = date(calendar_year, int(month), int(day))
            except ValueError:
                continue
            payment = source.number(amount_text)
            if when.strftime("%Y-%m") == period and payment is not None:
                events.append((when.isoformat(), payment))
    return events


def _month_payment(text, period):
    # A date on its own line is the progress entry date. Read the declared
    # payment month and amounts here, and use receipt evidence for the day.
    lines = [source.layout.norm(line) for line in (text or "").splitlines() if line.strip()]
    if len(lines) > 1 and PROGRESS_DATE.fullmatch(lines[-1]):
        lines.pop()
    match = MONTH_PAYMENT.fullmatch("".join(lines))
    if not match:
        return None
    label = match["completed"] or match["stated"]
    if label != "本月" and source.layout.month_column(label + "回款进度", int(period[:4]))[0] != period:
        return None
    detail = match["detail"]
    if FORECAST.search(detail):
        return None
    total = Decimal(0)
    for part in detail.split("+"):
        amounts = AMOUNT_TOKEN.findall(part)
        if len(amounts) != 1 or (value := source.number(amounts[0])) is None:
            return None
        total += value
    return total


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


def _progress_receipts(wb, sheet, col, period, corroborated):
    rows, unresolved = [], []
    note_col = source.layout.contract_trailing_columns(sheet.source, sheet.profile).get("note")
    for row in sheet.source_items:
        number = row["row"]
        numeric = source.number(sheet.value(number, col))
        text = sheet.display(number, col)
        sporadic = SPORADIC_PROGRESS.match(source.layout.norm(text))
        if numeric is not None:
            events = [(None, numeric)]
        else:
            events = _dated_payments(text, period)
            if not events and (payment := _month_payment(text, period)) is not None:
                note = sheet.display(number, note_col) if note_col else None
                days = {when for when, amount_ in _dated_payments(note, period, require_year=True) if amount_ == payment}
                days.update(r["date"] for r in corroborated.get(number, []) if Decimal(r["amount"]) == payment)
                events = [(next(iter(days)) if len(days) == 1 else None, payment)]
            if not events and sporadic:
                payment = source.number(sporadic[1])
                matches = [r for r in corroborated.get(number, []) if Decimal(r["amount"]) == payment]
                if len(matches) == 1:
                    events = [(matches[0]["date"], payment)]
            if not events:
                normalized = source.layout.norm(text)
                if sporadic or re.search(COMPLETED_PAYMENT, normalized) or COMPLETED_MONTH.search(normalized):
                    unresolved.append(number)
        rows.extend(_receipt_rows(wb, sheet, row, col, period, events))
    return rows, unresolved


def _corroborated_receipts(wb, sheet, col, period):
    """Read payments whose dates and amounts can be verified outside the progress subtotal."""
    trailing = source.layout.contract_trailing_columns(sheet.source, sheet.profile)
    paid_col, note_col = trailing.get("paid_on"), trailing["note"]
    sporadic_col = sheet.sporadic_columns[0] if len(sheet.sporadic_columns) == 1 else None
    rows = {}
    for row in sheet.source_items:
        number = row["row"]
        record = sheet.rows[number]["record"]
        received, outstanding, total = (record.get(key) for key in ("received", "outstanding", "amount"))
        if not received or outstanding is None or not total:
            continue
        payment, balance = Decimal(received), Decimal(outstanding)
        if payment <= 0 or balance < 0 or payment + balance != Decimal(total):
            continue
        paid_on = record.get("paid_on")
        note = sheet.display(number, note_col)
        history = source.layout.receipt_events(received, None, note)
        supported = {(r["date"], Decimal(r["amount"])) for r in history}
        payments = [event for event in _dated_payments(note, period, require_year=True, allow_bare_return=True)
                    if event in supported]
        if (paid_col is not None and paid_on and paid_on.startswith(period + "-")
                and record.get("receipt_events") == [{"date": paid_on, "amount": received}]):
            event = (paid_on, payment)
            same_day = paid_on == record.get("sign_date") and (not balance or event in payments)
            mark = SPORADIC_PROGRESS.match(source.layout.norm(sheet.display(number, col)))
            sporadic = (mark and sporadic_col and source.number(mark[1]) == payment
                        and source.number(sheet.value(number, sporadic_col)) == payment)
            if same_day or sporadic:
                rows[number] = list(_receipt_rows(wb, sheet, row, paid_col, period, [event]))
                continue
        if payments and (not paid_on or history[-1]["date"] == paid_on):
            rows[number] = list(_receipt_rows(wb, sheet, row, note_col, period, payments))
    return rows


def collection_periods(wb):
    """Read reconciled monthly progress and independently corroborated receipts."""
    sheets = source.collection_sheets(wb)
    years = {m[1] for s in sheets if s.profile == "sales" and (m := re.search(r"(20\d{2})年", s.name))}
    if len(years) != 1:
        return {}
    year = int(next(iter(years)))
    periods = {}
    for sheet in sheets:
        columns = {}
        for col in sheet.columns:
            period, label = source.layout.month_column(sheet.label(col), year)
            if label == "回款进度":
                columns.setdefault(period, []).append(col)
        for period, choices in columns.items():
            bucket = periods.setdefault(period, {"rows": [], "controls": [], "issues": [], "dated": False})
            if len(choices) != 1:
                bucket["issues"].append(f"{sheet.name}有重复的月度回款进度列")
                continue
            [col] = choices
            totals = []
            for n, raw in sheet.rows.items():
                if n <= sheet.header:
                    continue
                value = sheet.value(n, col)
                if not raw.get("record") and not raw.get("parent") and sheet.value(n, sheet.fields["name"]) in (None, ""):
                    total = source.number(value)
                    if total is not None:
                        totals.append((n, total))
            corroborated = _corroborated_receipts(wb, sheet, col, period)
            rows, unresolved = _progress_receipts(wb, sheet, col, period, corroborated)
            calculated = amount(rows)
            progress_rows = {row["row"] for row in rows}.union(unresolved)
            if unresolved:
                cells = "、".join(f"{source.get_column_letter(col)}{number}" for number in unresolved[:5])
                rest = f"等 {len(unresolved)} 处" if len(unresolved) > 5 else ""
                bucket["issues"].append(f"{sheet.name}的 {cells}{rest} 有实际回款备注待核对")
            if len(totals) == 1:
                n, total = totals[0]
                bucket["controls"].append({"field": "received", "cell": f"{sheet.name} · {source.get_column_letter(col)}{n}",
                    "source": source.decimal_text(total), "calculated": source.decimal_text(calculated),
                    "difference": source.decimal_text(calculated - total), "matches": calculated == total and not unresolved})
            mismatched = bool(totals or rows) and not (len(totals) == 1 and calculated == totals[0][1])
            if mismatched and len(totals) != 1:
                bucket["issues"].append(f"「{sheet.name}」未找到唯一的月度回款合计")
            if unresolved or mismatched:
                rows = []
                progress_rows = set()
            dated = [row for number, receipts in corroborated.items() if number not in progress_rows for row in receipts]
            bucket["dated"] |= bool(dated)
            rows.extend(dated)
            removed = getattr(wb, "_removed_receipt_keys", frozenset())
            bucket["rows"].extend(row for row in rows
                                  if row["row"] not in sheet.removed_rows and row["deletion_key"] not in removed)
    for bucket in periods.values():
        bucket["available"] = (not bucket["issues"] and all(c["matches"] for c in bucket["controls"])
                               and bool(bucket["controls"] or bucket["dated"]))
    return periods


def collection_metrics(wb, period, end=None, *, allowed_rows=None, include_partial=False):
    data = collection_periods(wb).get(period)
    issues = list(data["issues"]) if data else []
    if data:
        for control in data["controls"]:
            gap = abs(Decimal(control["difference"]))
            if gap and allowed_rows is None:
                issues.append(f'{control["cell"]} 原表合计 {Decimal(control["source"]):,.2f} 元，'
                              f'逐笔合计 {Decimal(control["calculated"]):,.2f} 元，相差 {gap:,.2f} 元')
            elif gap:
                issues.append(f'{control["cell"]} 的月度回款合计待核对')
    rows = [r for r in data["rows"] if (not end or not r["date_value"] or r["date_value"] <= str(end))
            and (allowed_rows is None or (r["sheet_id"], r["row"]) in allowed_rows)] if data else []
    partial = bool(include_partial and issues and rows)
    if not data or not (data["available"] or partial):
        return {"amount": None, "count": None, "rows": [], "available": False,
                "status": "review" if issues else "unreported",
                "note": "；".join(issues) if issues else "原表尚未登记该月实际到账明细"}
    note = "按原表已登记的实际到账统计" if data["dated"] else "按原表已核对的月度回款进度统计"
    return {**data, "rows": rows, "amount": amount(rows), "count": len(rows), "status": "partial" if partial else "ready",
            "controls": data["controls"] if allowed_rows is None else [],
            "note": "；".join(issues) if partial else note}


def collection_page(wb, period, page, size, *, allowed_rows, end='', full_access=False):
    if not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", period):
        raise bad_request("请选择有效回款月份")
    result = collection_metrics(wb, period, end, allowed_rows=None if full_access else allowed_rows, include_partial=True)
    rows = [r for r in result['rows'] if (r['sheet_id'], r['row']) in allowed_rows] if full_access else result['rows']
    status = "review" if result["status"] == "partial" and not rows else result["status"]
    value = source.decimal_text(amount(rows)) if status in {"ready", "partial"} else None
    summary = {"count": len(rows), "groups": len(rows), "review_count": 0,
               "amount": {"available": False}, "outstanding": {"available": False},
               "received": {"value": value, "available": value is not None, "numeric_count": len(rows), "missing_count": 0,
                            "label": "明确月度回款"}}
    page = min(page, max(1, (len(rows) + size - 1) // size))
    return {"sheet": {"id": "all", "name": f"{period} 月度回款明细", "profile": "monthly_receipts",
                       "summary": summary, "controls": result.get("controls", []),
                       "receipt_status": status, "receipt_note": result["note"],
                       "warning": result["note"] if status in {"review", "partial"} else None},
            "summary": summary, "items": [{k: v for k, v in r.items() if k != "_search"} for r in rows[(page-1)*size:page*size]],
            "total": len(rows), "page": page, "size": size, "years": [], "columns": []}
