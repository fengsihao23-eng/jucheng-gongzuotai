"""Metrics owned by the source-backed contract/collection/opportunity modules.

The board consumes these same module records and supplies their filters as
drilldowns. It does not query the old, mixed-source financial/business ledgers.
"""
import re
from collections import Counter
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import object_session

from app.core.response import bad_request
from app.core.timeutil import today
from app.services import business_workbook as source, collection_receipt_review as review


def between(rows, start, end):
    return [r for r in rows if r.get("date_value") and str(start) <= r["date_value"] <= str(end)]


def amount(rows, field="amount"):
    values = [Decimal(r[field]) for r in rows if r.get(field) is not None]
    return sum(values, Decimal(0)) if values or not rows else None


def contract_metrics(wb, start, end, *, rows=None):
    notice = source.performance_notice(wb, start.year, end.year)
    rows = between(source.performance_rows(wb) if rows is None else rows, start, end)
    return {"amount": None if notice else amount(rows), "available": not notice, "note": notice,
            "count": len(rows), "missing_amount": sum(r.get("amount") is None for r in rows),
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
SPORADIC_PROGRESS = re.compile(r"(?:属于?|已计入|计入)?小额零星回款:?(" + MONEY + r")")
FORECAST = re.compile(r"预计|预估|计划(?:回款|到账|收款)|拟(?:回款|到账)|尚未|暂未|还没|未(?:实际)?(?:收到|收款|回款|到账|入账|到帐)|待(?:付|到账|收款)|(?:如果|若)已|到账后|款未到|未打款")
PROGRESS_DATE = re.compile(r"(?:20\d{2}[-/])?\d{1,2}[-/]\d{1,2}")

ACTUAL_RECEIPT = re.compile(
    COMPLETED_PAYMENT + rf"|已完成(?:{REPORT_MONTH})?回款|收到|收讫|到账|到帐|入账|进账|到款|款已到|已打款|打款成功|已收(?!票)|实收|"
    r"零星(?:回|收)款|回款已完成|计划外回款"
)
PROGRESS_SEPARATOR = r"[;；。\n、]|(?<!\d)[,，]|[,，](?!\d{3}(?!\d))"
REMAINING_BALANCE = re.compile(
    rf"({MONEY}(?:[ \t]*[（(][^()（）\n]*[）)])?)[ \t]*"
    r"(?=(?:剩余|其余)(?:未(?:实际)?(?:回款|收款|到账)|"
    r"(?:款项?|余额|尾款|部分|金额)(?:尚未|暂未|未|待|计划|预计)))"
)
CLUE_DATE = re.compile(
    r"(?<!\d)(?:(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})(?:日|号)|"
    r"(?:(20\d{2})[-/])?(\d{1,2})[-/](\d{1,2}))(?!\d)"
)
CLUE_MONEY = re.compile(r"(?<![\d,./+-])(?:" + MONEY + r"|¥[0-9][0-9,]*(?:\.\d+)?)")
DISPUTED_RECEIPT = re.compile(
    r"退款|退回|退还|原路退|已退[¥￥\d]|冲正|冲销|红冲|(?:收款|回款|入账)(?:已)?作废|"
    r"撤销(?:收款|回款|入账)|金额(?:有误|录错)|实际未(?:到账|收到|入账)"
)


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


def _receipt_rows(wb, sheet, row, col, period, payments, *, evidence=None):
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
        kind, detail = (evidence or {}).get((when, payment), ("source", None))
        yield {**row, "id": f"{sheet.id}:{number}:{col}:{period}:{index}:{kind}", "date": when, "date_value": when,
               "amount": value, "received": value, "outstanding": None, "progress": text,
               "receipt_cell": f"{source.get_column_letter(col)}{number}", "deletion_key": receipt_key,
               "receipt_evidence": kind, "receipt_evidence_label": detail, "issues": []}


def _progress_evidence(text, period, confirmed, note):
    """Read explicit receipts, then test alternate wording against independent records."""
    clue_events, clues = [], []
    # Keep an adjacent amount label with its dated receipt, e.g. “已入账，实收金额…”.
    remark = re.sub(r"[,，][ \t]*(?=(?:实收(?:金额)?|到账金额|入账金额|回款金额|收款金额|金额)[：:\s¥￥]*\d)", "", text or "")
    # The same cell can report cash received and an unpaid balance. Preserve
    # the first clause and keep the remaining balance out of receipt matching.
    remark = REMAINING_BALANCE.sub(r"\1；", remark)
    for clause in re.split(PROGRESS_SEPARATOR, remark):
        part = source.layout.norm(clause)
        if FORECAST.search(part):
            continue
        if paid := _dated_payments(clause, period):
            clue_events.extend(paid)
            continue
        if not ACTUAL_RECEIPT.search(part):
            continue
        when, date_status = _clue_date(part, period)
        if date_status == "other":
            continue
        # A completed-month clause may itemize the components of a single
        # deposit. A separate unpaid clause must not prevent matching its sum.
        if date_status == "missing" and (total := _month_payment(clause, period)) is not None:
            if total > 0:
                clues.append((None, total))
            continue
        remaining = CLUE_DATE.sub("", part)
        amounts = [source.number(value) for value in CLUE_MONEY.findall(remaining)]
        # A bare number can be a shorthand amount or reference. Ask for
        # confirmation rather than borrowing a different amount by date alone.
        if date_status == "ambiguous" or len(amounts) > 1 or (not amounts and re.search(r"[\d元万圆¥￥]", remaining)):
            clues.append((None, None))
        else:
            value = amounts[0] if amounts else None
            if value != 0:  # An explicit zero must not match a positive bank receipt by date alone.
                clues.append((when, value))

    if not clue_events:
        if (value := _month_payment(text, period)) is not None:
            supporting = {when for when, amount_ in _dated_payments(note, period, require_year=True) if amount_ == value}
            supporting.update(row["date"] for row in confirmed if Decimal(row["amount"]) == value and row["date"])
            clue_events = [(next(iter(supporting)) if len(supporting) == 1 else None, value)]
            clues = []
    if not clue_events and len(clues) == 1 and (sporadic := SPORADIC_PROGRESS.match(source.layout.norm(text))):
        value = source.number(sporadic[1])
        supporting = [row for row in confirmed if Decimal(row["amount"]) == value]
        if len(supporting) == 1:
            clue_events, clues = [(supporting[0]["date"], value)], []
    clue_events = [event for event in clue_events if event[1] > 0]
    unique = list(dict.fromkeys(clue_events))
    if len(unique) != len(clue_events):
        clues.append((None, None))
    return unique, clues


def _clue_date(clause, period):
    dates = list(CLUE_DATE.finditer(clause))
    if not dates:
        declared = re.search(r"(?:(20\d{2})年)?(\d{1,2})月", clause)
        if declared and (int(declared[2]) != int(period[5:]) or (declared[1] and declared[1] != period[:4])):
            return None, "other"
        return None, "missing"
    if len(dates) != 1:
        return None, "ambiguous"
    year, month, day, iso_year, iso_month, iso_day = dates[0].groups()
    try:
        when = date(int(year or iso_year or period[:4]), int(month or iso_month), int(day or iso_day))
    except ValueError:
        return None, "ambiguous"
    return when.isoformat(), "exact" if when.strftime("%Y-%m") == period else "other"


def _matching_receipt(first, second):
    return (Decimal(first["amount"]) == Decimal(second["amount"])
            and (not first["date"] or not second["date"] or first["date"] == second["date"]))


def _uncovered(rows, confirmed):
    remaining = list(confirmed)
    unmatched = []
    for row in rows:
        matches = [i for i, other in enumerate(remaining) if _matching_receipt(row, other)]
        if matches:
            index = next((i for i in matches if remaining[i]["date"] == row["date"]), matches[0])
            remaining.pop(index)
        else:
            unmatched.append(row)
    return unmatched


def _progress_claims(sheet, row, col, period, confirmed, note_col):
    number = row["row"]
    text = sheet.display(number, col)
    numeric = source.number(sheet.value(number, col))
    if numeric is not None:
        if numeric <= 0:
            return [], []
        if len(confirmed) > 1 and numeric == amount(confirmed):
            # A numeric month total can cover several individually dated instalments.
            events = [(r["date"], Decimal(r["amount"])) for r in confirmed]
        else:
            events = [(None, numeric)]
        clues = []
    else:
        events, clues = _progress_evidence(text, period, confirmed, sheet.display(number, note_col))
        if not events and len(clues) == 1 and len(confirmed) == 1:
            when, value = clues[0]
            if value == Decimal(confirmed[0]["amount"]) and (not when or when == confirmed[0]["date"]):
                events, clues = [(confirmed[0]["date"], value)], []
    return events, clues


def _matched_progress(wb, sheet, row, col, period, original, events, clues, candidates, claims):
    matches = [rows[0] if len(rows) == 1 and claims[rows[0]] == 1 else None for rows in candidates]
    payments, evidence = [], {}
    for index, (clue, bank) in enumerate(zip(events + clues, matches)):
        if bank:
            when, value, label = bank
            payments.append((when, value))
            evidence[when, value] = ("bank", label)
        elif index < len(events):
            payments.append(clue)
    unresolved = [clue for clue, match in zip(clues, matches[len(events):]) if match is None]
    if any(claims[receipt] > 1 for rows in candidates[:len(events)] for receipt in rows):
        # A subtotal can agree even if two rows claim the same bank receipt.
        unresolved.append((None, None))
    progress = list(_receipt_rows(wb, sheet, row, col, period, payments, evidence=evidence))
    for item in progress:
        if not item["date"]:
            proofs = [r for r in original if _matching_receipt(item, r)]
            if len(proofs) == 1:
                proof = proofs[0]
                item["date"] = item["date_value"] = proof["date"]
                # The original undated row may already be removed. A subtotal
                # mismatch must not resurrect it via its dated counterpart.
                if item["deletion_key"] in getattr(wb, "_removed_receipt_keys", ()):
                    proof["deletion_key"] = item["deletion_key"]
                else:
                    item["deletion_key"] = proof["deletion_key"]
    return progress, unresolved


def _single_payment_matches(text, note, period, event):
    """A cumulative received value is usable only when the actual remark identifies that payment."""
    numeric = source.number(text)
    events, clues = ([(None, numeric)], []) if numeric is not None else _progress_evidence(text, period, [], note)
    if len(events) + len(clues) != 1:
        return False
    when, value = (events or clues)[0]
    if value != event[1] or (when and when != event[0]):
        return False
    # A yearless note can agree with the posted day. Never assign that year
    # to an unrelated old instalment or a contradictory receipt breakdown.
    noted, extra = _progress_evidence(note, period, [], None)
    if noted or extra:
        return noted + extra == [event]
    return (when == event[0] or numeric is not None) and not ACTUAL_RECEIPT.search(source.layout.norm(note))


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
            text = sheet.display(number, col)
            mark = SPORADIC_PROGRESS.match(source.layout.norm(text))
            sporadic = (mark and sporadic_col and source.number(mark[1]) == payment
                        and source.number(sheet.value(number, sporadic_col)) == payment)
            if same_day or sporadic or _single_payment_matches(text, note, period, event):
                rows[number] = list(_receipt_rows(wb, sheet, row, paid_col, period, [event]))
                continue
        if payments and (not paid_on or history[-1]["date"] == paid_on):
            rows[number] = list(_receipt_rows(wb, sheet, row, note_col, period, payments))
    return rows


def _receipt_totals(sheet, col):
    values = []
    for number, raw in sheet.rows.items():
        if number > sheet.header and not raw.get("record") and not raw.get("parent") and (
            sheet.value(number, sheet.fields["name"]) in (None, "")
        ):
            total = source.number(sheet.value(number, col))
            if total is not None:
                values.append((number, total))
    return values


def _receipt_conflict(sheet, row, col, progress, original):
    """A matching subtotal alone cannot settle conflicting evidence about the same cash."""
    number = row["row"]
    value = sheet.value(number, col)
    if not progress and not original and value in (None, ""):
        return None
    if (numeric := source.number(value)) is not None and numeric < 0:
        return "进度为负数，请核对退款或冲正凭据和实际到账金额"
    if DISPUTED_RECEIPT.search(source.layout.norm(value)) or (
            (progress or original) and DISPUTED_RECEIPT.search(source.layout.norm(row.get("note")))):
        return "进度或备注含退款、冲正或更正信息，请核实实际到账日期和金额"
    record = sheet.rows[number]["record"]
    received, paid_on = record.get("received"), record.get("paid_on")
    if not received or Decimal(received) <= 0 or not progress:
        return None
    if (len(progress) == 1 and paid_on and progress[0]["date"] and progress[0]["date"] != paid_on
            and Decimal(progress[0]["amount"]) == Decimal(received)
            and record.get("receipt_events") == [{"date": paid_on, "amount": received}]):
        return f"回款明细日期 {progress[0]['date']} 与已收款时间 {paid_on} 不一致，请核对同一笔到账的日期"
    if original and amount(progress) + amount(_uncovered(original, progress)) > Decimal(received):
        return "进度和收款凭据合并后超过合同累计已收，请核对是否重复"
    return None


def _review_row(sheet, row, col, period, progress, confirmed, unresolved, decisions, dispute=None):
    number = row["row"]
    letters = source.get_column_letter(col)
    cell = f"{letters}{number}"
    text = sheet.display(number, col)
    evidence = [text, row["received"], row["outstanding"], row.get("paid_on"),
                [(r["date"], r["amount"], r["receipt_evidence"]) for r in progress],
                [(r["date"], r["amount"]) for r in confirmed]]
    identity = source.workbook_identity(sheet.rows.get(number))
    raw = sheet.rows[number]
    if dispute:
        evidence.extend([dispute, raw["record"].get("paid_on"), row.get("note")])
        if row.get("note"):
            text = f"{text or ''}\n备注：{row['note']}"
    if raw.get("parent") or not identity:
        # Continuations may share a contract identity with other source cells.
        identity = f"{identity}:{number}"
    verified = [{"date": r["date"], "amount": r["amount"]} for r in confirmed]
    suggestions = [(r["date"], Decimal(r["amount"])) for r in _uncovered(progress, confirmed)]
    covered = {(r["date"], Decimal(r["amount"])) for r in confirmed}
    suggestions.extend(clue for clue in unresolved if clue[1] is not None and clue not in covered)
    suggested = [{"date": when, "amount": source.decimal_text(payment)} for when, payment in dict.fromkeys(suggestions)]
    return review.issue("remark", sheet, period, [cell], evidence, decisions, identity=identity, row=number,
                        name=row["name"], customer=row["customer"], text=text,
                        verified=[] if dispute else verified, suggested=[] if dispute else suggested,
                        reason=dispute or ("实际回款备注需要补充依据" if unresolved else "这笔明细缺少可独立核实的到账依据"),
                        actions=["confirm", "exclude"])


def _reviewed_progress(wb, sheet, row, col, period, progress, confirmed, decision):
    unverified = {r["id"] for r in _uncovered(progress, confirmed)}
    verified = [r for r in progress if r["id"] not in unverified]
    if decision.action == "exclude":
        return verified
    payments = [(p["date"], Decimal(p["amount"])) for p in decision.payments]
    evidence = {signature: ("manual", None) for signature in payments}
    return verified + list(_receipt_rows(wb, sheet, row, col, period, payments, evidence=evidence))


def _verified_subtotal(rows, sheet, removed):
    """Require a complete one-to-one proof for every line before preferring the detail sum."""
    cutoff = today().isoformat()
    seen = set()
    bank_count = 0
    for progress, confirmed in rows:
        if len(progress) != len(confirmed) or _uncovered(progress, confirmed):
            return None
        for row in confirmed:
            if (not row["date"] or row["date"] > cutoff or Decimal(row["amount"]) <= 0
                    or row["row"] in sheet.removed_rows or row["deletion_key"] in removed):
                return None
            key = (source.layout.norm(row["name"]), row["date"], Decimal(row["amount"]))
            if key in seen:
                return None
            seen.add(key)
            bank_count += row["receipt_evidence"] == "bank"
    return {"count": len(seen), "bank_count": bank_count} if seen else None


def _receipt_progress(wb, columns, period, bank_rows, names):
    bank = review.project_receipts(period, bank_rows, names)
    claims = Counter()
    prepared = {}
    for sheet, cols in columns.items():
        if len(cols) != 1:
            continue
        col = cols[0]
        independent = _corroborated_receipts(wb, sheet, col, period)
        note_col = source.layout.contract_trailing_columns(sheet.source, sheet.profile)["note"]
        inputs = []
        for row in sheet.source_items:
            original = independent.get(row["row"], [])
            events, clues = _progress_claims(sheet, row, col, period, original, note_col)
            bank_rows_for_project = bank.get(source.layout.norm(row["name"]), ())
            options = [review.candidates(clue, bank_rows_for_project) for clue in events + clues]
            claims.update(receipt for choices in options for receipt in choices)
            inputs.append((row, original, events, clues, options))
        prepared[sheet] = (col, inputs)

    groups = {}
    for sheet, (col, inputs) in prepared.items():
        rows = []
        for row, original, events, clues, options in inputs:
            progress, unresolved = _matched_progress(wb, sheet, row, col, period, original,
                                                      events, clues, options, claims)
            matched = [r for r in progress if r["receipt_evidence"] == "bank"]
            confirmed = matched + _uncovered(original, matched)
            dispute = _receipt_conflict(sheet, row, col, progress, original)
            rows.append((row, progress, unresolved, confirmed, dispute))
        groups[sheet] = rows
    return groups


def _collection_month(wb, sheet, col, period, groups, decisions):
    totals = _receipt_totals(sheet, col)
    prelim = sum((amount(progress) for _, progress, _, _, _ in groups), Decimal(0))
    uncertain = any(unresolved for _, _, unresolved, _, _ in groups) or len(totals) != 1 or prelim != totals[0][1]
    rows, issues = [], []
    for row, progress, unresolved, confirmed, dispute in groups:
        needs_review = dispute or unresolved or (uncertain and _uncovered(progress, confirmed))
        if row["row"] not in sheet.removed_rows and needs_review:
            item = _review_row(sheet, row, col, period, progress, confirmed, unresolved, decisions, dispute)
            issues.append((item, bool(unresolved or dispute)))
            if dispute:
                # The reviewer confirms the actual net receipt(s) in place of the disputed evidence.
                confirmed = []
            if saved := item["decision"]:
                progress = _reviewed_progress(wb, sheet, row, col, period, progress, confirmed, saved)
                manual = [r for r in progress if r["receipt_evidence"] == "manual"]
                confirmed = confirmed + _uncovered(manual, confirmed)
        rows.append((progress, confirmed))

    calculated = sum((amount(progress) for progress, _ in rows), Decimal(0))
    ties = len(totals) == 1 and calculated == totals[0][1]
    review_items = [item for item, unresolved in issues if unresolved or not ties or item["decision"]]
    has_pending = any(item["decision"] is None for item in review_items)
    needs_control = not ties and bool(totals or calculated)
    control = None
    if len(totals) == 1:
        n, total = totals[0]
        control = {"field": "received", "cell": f"{sheet.name} · {source.get_column_letter(col)}{n}",
                   "source": source.decimal_text(total), "calculated": source.decimal_text(calculated),
                   "difference": source.decimal_text(calculated - total), "matches": ties and not has_pending}

    control_reviewed = False
    automatic = None
    if needs_control:
        totals_text = [source.decimal_text(total) for _, total in totals]
        signatures = sorted((r["name"] or "", r["customer"] or "", r["date"] or "", r["amount"])
                            for pair in rows for r in pair[0] + _uncovered(pair[1], pair[0]))
        values = [totals_text, source.decimal_text(calculated), signatures]
        letters = source.get_column_letter(col)
        cells = [f"{letters}{n}" for n, _ in totals] or [letters]
        issue = review.issue("control", sheet, period, cells, values, decisions, control=control,
                             reason="原表合计与逐笔金额有差额" if control else "原表缺少唯一的月度回款合计",
                             actions=["detail"] if not has_pending and (signatures or review_items) else [])
        control_reviewed = bool(issue["decision"] and not has_pending)
        if not control_reviewed:
            issue["decision"] = None
        # A higher subtotal could indicate a missing receipt. A lower one
        # cannot reduce fully verified cash. Respect explicit manual reopens.
        if control and 0 < totals[0][1] < calculated and not issues and issue["version"] is None:
            automatic = _verified_subtotal(rows, sheet, getattr(wb, "_removed_receipt_keys", frozenset()))
            if automatic:
                issue.update(automatic=automatic, actions=[])
                control_reviewed = True
        review_items.append(issue)

    ready = not has_pending and (ties or control_reviewed or not needs_control)
    accepted = []
    for progress, confirmed in rows:
        accepted.extend(progress + _uncovered(confirmed, progress) if ready and not automatic else confirmed)
    dated = any(_uncovered(confirmed, progress) for progress, confirmed in rows)
    return accepted, review_items, control, ready, dated or control_reviewed


def collection_periods(wb, *, period=None):
    """Compare the monthly progress, bank journal and reviews against the exact source snapshot."""
    sheets = source.collection_sheets(wb)
    years = {m[1] for sheet in sheets if sheet.profile == "sales" and (m := re.search(r"(20\d{2})年", sheet.name))}
    if len(years) != 1:
        return {}
    year = int(next(iter(years)))
    columns = {}
    for sheet in sheets:
        for col in sheet.columns:
            month, label = source.layout.month_column(sheet.label(col), year)
            if label == "回款进度" and (period is None or period == month):
                columns.setdefault(month, {}).setdefault(sheet, []).append(col)
    decisions, bank_rows = review.inputs(object_session(wb), wb, columns)
    names = Counter(source.layout.norm(row["name"]) for sheet in sheets for row in sheet.source_items)
    removed = getattr(wb, "_removed_receipt_keys", frozenset())
    periods = {}
    for month, sheet_columns in columns.items():
        bucket = {"rows": [], "controls": [], "review_items": [], "available": False, "dated": False}
        ready = True
        groups = _receipt_progress(wb, sheet_columns, month, bank_rows, names)
        for sheet, choices in sheet_columns.items():
            if len(choices) != 1:
                cells = [source.get_column_letter(col) for col in choices]
                bucket["review_items"].append(review.issue("layout", sheet, month, cells, cells, decisions,
                                                           reason="原表存在重复的月度回款进度列", actions=[]))
                ready = False
                continue
            rows, issues, control, sheet_ready, dated = _collection_month(
                wb, sheet, choices[0], month, groups[sheet], decisions)
            if control:
                bucket["controls"].append(control)
            bucket["review_items"].extend(issues)
            bucket["dated"] |= dated
            ready &= sheet_ready
            for row in rows:
                if row["row"] in sheet.removed_rows or row["deletion_key"] in removed:
                    continue
                # Only relabel after the unmodified receipt evidence has been reconciled.
                edit = sheet.edited_items.get(row["row"])
                if edit:
                    row = {**row, **{k: edit.get(k) for k in ("name", "owner", "customer", "note", "_search")}}
                bucket["rows"].append(row)
        bucket["available"] = ready and bool(bucket["controls"] or bucket["dated"] or bucket["rows"])
        periods[month] = bucket
    return periods


def _receipt_issues(data, allowed_rows):
    messages = []
    remarks = {}
    permitted_sheets = None if allowed_rows is None else {sid for sid, _ in allowed_rows}
    for issue in data["review_items"]:
        if review.resolved(issue) or (permitted_sheets is not None and issue["sheet_id"] not in permitted_sheets):
            continue
        sheet = issue["sheet_name"]
        if issue["kind"] == "remark":
            if allowed_rows is None or (issue["sheet_id"], issue["row"]) in allowed_rows:
                remarks.setdefault(sheet, []).extend(issue["cells"])
        elif (control := issue.get("control")) and allowed_rows is None:
            difference = abs(Decimal(control["difference"]))
            messages.append(f'{control["cell"]} 原表合计 {Decimal(control["source"]):,.2f} 元，'
                            f'逐笔合计 {Decimal(control["calculated"]):,.2f} 元，相差 {difference:,.2f} 元')
        elif control:
            messages.append(f'{control["cell"]} 的月度回款合计待核对')
        else:
            messages.append(f"「{sheet}」{issue['reason']}")
    for sheet, cells in remarks.items():
        where = "、".join(cells[:5])
        more = f"等 {len(cells)} 处" if len(cells) > 5 else ""
        messages.append(f"{sheet}的 {where}{more} 有实际回款备注待核对")
    return messages


def collection_metrics(wb, period, end=None, *, allowed_rows=None, include_partial=False, data=None):
    if data is None:
        data = collection_periods(wb, period=period).get(period)
    issues = _receipt_issues(data, allowed_rows) if data else []
    rows = [r for r in data["rows"] if (not end or not r["date_value"] or r["date_value"] <= str(end))
            and (allowed_rows is None or (r["sheet_id"], r["row"]) in allowed_rows)] if data else []
    partial = bool(include_partial and data and not data["available"] and rows)
    if not data or not (data["available"] or partial):
        return {"amount": None, "count": None, "rows": [], "available": False,
                "status": "review" if issues else "unreported",
                "note": "；".join(issues) if issues else "原表尚未登记该月实际到账明细"}
    note = "按已核实的实际到账明细统计"
    if partial:
        note = "；".join(issues) if issues else "原表仍有部分内容待核对"
    return {"rows": rows, "available": data["available"], "amount": amount(rows), "count": len(rows),
            "status": "partial" if partial else "ready", "controls": data["controls"] if allowed_rows is None else [],
            "note": note}


def validate_collection_period(period):
    if not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", period or ""):
        raise bad_request("请选择有效回款月份")


def collection_page(wb, period, page, size, *, allowed_rows, end='', full_access=False, data=None):
    validate_collection_period(period)
    result = collection_metrics(wb, period, end, allowed_rows=None if full_access else allowed_rows,
                                include_partial=True, data=data)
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
