"""Monthly cash profit, separate from the accrual-based weekly project profit."""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256

from sqlalchemy import select

from app.core.timeutil import now
from app.models import (BizContract, BizExpenseReport, BizPayment, BizProjectCost, FinLedgerEntry,
                        FinOperatingAmount, FinProjectReportEntry, FinSalesInvoice, OpsDailyReceipt,
                        SyncWecomApproval)
from app.services import operating_approvals as approvals, operations_daily_income as daily
from app.services import operating_access, operating_equipment, operating_review
from app.services.finance_ledger_fields import can_read
from app.services.operating_approvals import clean

ZERO = Decimal("0.00")
LABELS = {
    "contract": "合同金额", "invoiced": "已开票金额", "received": "已收金额",
    "equipment": "设备", "other_cost": "其他成本", "payroll": "工资、社保", "traffic": "交通费",
    "meals": "外出餐费", "courier": "快递费", "entertainment": "招待费", "tea_wine": "茶叶/酒/其他",
    "project_expense": "项目费用", "bonus": "奖金池", "tax": "税费",
}
DEDUCTIONS = ("equipment", "other_cost", "payroll", "traffic", "meals", "courier",
              "entertainment", "project_expense", "tax")
UPLOAD = ("payroll", "tax")


def cash_profit(row):
    return row["received"] - sum((row[key] for key in (*DEDUCTIONS, "tea_wine", "bonus")), ZERO)


def permission(metric):
    return "tax:upload" if metric == "tax" else "cost:write"


def stored_amounts(db, project, end):
    return db.scalars(select(FinOperatingAmount).where(
        FinOperatingAmount.project_key == project.key, FinOperatingAmount.entry_date <= end
    ).execution_options(populate_existing=True)).all()


def _income(db, p, directory, project, end, add, *, mirrored=False):
    ids = project.contracts
    for c in db.scalars(select(BizContract).where(BizContract.id.in_(ids), BizContract.sign_date <= end)):
        add(c.sign_date, "contract", c.amount, "合同台账", f"contract:{c.id}", c.contract_no)

    # The same bank deposit may be represented by a receipt, payment and journal.
    # Use one canonical stream. Deduplicate invoice imports by ID, or occurrence when no number exists.
    invoice_numbers, invoice_approvals, issued = set(), set(), Counter()
    for inv in db.scalars(select(FinSalesInvoice).where(FinSalesInvoice.contract_id.in_(ids))):
        if inv.invoice_no:
            invoice_numbers.add(clean(inv.invoice_no))
        if inv.approval_no:
            invoice_approvals.add(clean(inv.approval_no))
        if inv.state == "issued" and inv.issued_on and inv.issued_on <= end:
            net = inv.issued_amount - inv.reduced_amount
            issued[inv.issued_on, inv.issued_amount] += 1
            add(inv.issued_on, "invoiced", net, "确认开票", f"issued:{inv.id}")

    received = Counter()
    if project.operation and not mirrored:
        op = project.operation
        for row in db.scalars(select(OpsDailyReceipt).where(
                OpsDailyReceipt.project_id == op.id, OpsDailyReceipt.received_on <= end,
                OpsDailyReceipt.source.in_(daily.receipt_sources(op)), daily.included_receipts(db, {op.id: op}))):
            add(row.received_on, "received", row.amount, "运营项目日收入",
                f"daily:{row.source}:{row.sheet_id}:{row.fingerprint}", f"{row.sheet_name} · 第 {row.source_row} 行")
    elif not project.operation:
        for pay in db.scalars(select(BizPayment).where(BizPayment.contract_id.in_(ids), BizPayment.payment_date <= end)):
            received[pay.payment_date, pay.amount] += 1
            add(pay.payment_date, "received", pay.amount, "合同回款", f"payment:{pay.id}")

    if mirrored or not (operating_access.all_statements(p) or can_read(p, "invoice")):
        return
    ledger = FinLedgerEntry
    kinds = ["invoice"] if project.operation else ["invoice", "collection_receipt"]
    for row in db.scalars(select(ledger).where(ledger.deleted_at.is_(None), ledger.kind.in_(kinds),
                                               ledger.ledger_date <= end, ledger.inflow.is_not(None))
                          .order_by(ledger.id)):
        v = row.values
        number = clean(v.get("contract_no"))
        owner = directory.numbers.get(number) if number else directory.match(row.project or v.get("name"))
        if owner != project.key:
            continue
        invoice = row.kind == "invoice"
        no, approval = clean(v.get("invoice_no")), clean(v.get("approval_no"))
        match = row.ledger_date, row.inflow
        duplicates = issued if invoice else received
        known = invoice and (no in invoice_numbers or approval in invoice_approvals)
        if known or (duplicates[match] and not (invoice and no)):
            if duplicates[match]:
                duplicates[match] -= 1
            continue
        add(row.ledger_date, "invoiced" if invoice else "received", row.inflow,
            "开票台账" if invoice else "收款记录明细", "ledger:" + row.identity,
            f"{row.source_sheet} · 第 {row.source_row} 行")


def _workbench_cost(kind, subject):
    if kind == "历史报销":
        for token, metric in (("招待", "entertainment"), ("交通", "traffic"), ("餐费", "meals"),
                              ("快递", "courier"), ("酒水", "tea_wine"), ("茶叶", "tea_wine"), ("奖金池", "bonus")):
            if token in subject:
                return metric
        return "project_expense"
    return {"采购": "equipment", "设备": "equipment", "分包": "other_cost", "其他": "other_cost",
            "人工": "project_expense", **approvals.HOSPITALITY}.get(kind, "project_expense")


def can_assign(p, directory):
    return directory.full and p.has_menu("expenses") and p.can("expense:allocate") and p.can("cost:write")


def _expenses(db, directory, project, start, end, add, review, unmatched, *, mirrored=False):
    candidates = []
    booked = defaultdict(list)

    def payment(approval, index, on, amount, metric, assignment_id=None):
        item = operating_equipment.candidate(approval, index, on, amount, assignment_id)
        if metric == "equipment" and approval.sp_name in (approvals.PURCHASE, approvals.PAYMENT):
            candidates.append(item)
            return
        if add(on, metric, amount, item.template, item.identity, item.note,
               "assignment" if assignment_id else "auto", assignment_id):
            booked[amount].append(item)

    cost = BizProjectCost
    subject = select(FinProjectReportEntry.data["subject"].as_string()).where(
        FinProjectReportEntry.cost_id == cost.id).limit(1).scalar_subquery()
    for row, account in db.execute(select(cost, subject).where(
            cost.project_code.in_(project.codes), cost.cost_date.between(start, end))):
        add(row.cost_date, _workbench_cost(row.cost_type, account or ""), row.amount,
            "项目成本", f"cost:{row.id}", row.cost_type)

    if mirrored:
        return candidates, booked

    # Explicit workbench allocation wins. A bank posting or an allocated copy of
    # a source approval is not another expense. A void approval cannot re-enter via that copy.
    a, expense = SyncWecomApproval, BizExpenseReport
    query = select(a, expense).outerjoin(expense, expense.approval_no == a.sp_no).where(
        a.sp_name.in_(approvals.TEMPLATES), a.apply_time >= approvals.START, a.status.in_((1, 2)))
    assignments = {r.entry_key: r for r in db.scalars(select(FinOperatingAmount).where(
        FinOperatingAmount.kind == "assignment", FinOperatingAmount.entry_date.between(start, end)))}
    for approval, allocated in db.execute(query):
        if allocated is not None and allocated.status != 4:
            allocated = None
        for index, (label, metric, on, amount, category, key) in enumerate(approvals.lines(approval, allocated)):
            if (on or approval.apply_time.astimezone(approvals.TZ).date()).year != start.year:
                continue
            target = directory.match(label)
            note = f"{approval.sp_no} · 第 {index + 1} 项"
            if not label and on and amount and approval.status == 2 and approval.dispatch_status != 2:
                assigned = assignments.get(key)
                if assigned and assigned.project_key == project.key:
                    payment(approval, index, on, amount, assigned.metric, assigned.id)
                elif not assigned and unmatched is not None:
                    unmatched.append({"key": key, "source": approval.sp_name, "note": note, "date": on,
                                      "amount": amount, "category": category,
                                      "choices": approvals.choices(approval.sp_name, metric, category)})
                continue
            if target != project.key:
                continue
            if approval.status != 2:
                review["pending"] += 1
            elif not metric or not on or not amount or approval.dispatch_status == 2:
                review["invalid"] += 1
            else:
                payment(approval, index, on, amount, metric)
    # Workbench-only allocations without a raw approval record. Do not resurrect deleted sources.
    existing = select(a.__table__.c.sp_no).where(a.__table__.c.sp_no == expense.approval_no).exists()
    for row in db.scalars(select(expense).where(expense.status == 4, expense.project_code.in_(project.codes),
            expense.expense_date.between(start, end), expense.approved_at >= approvals.START, ~existing)):
        metric = "equipment" if row.category == "采购" else approvals.category("个人报销", row.category)
        if metric:
            add(row.expense_date, metric, row.amount, "报销归集", f"expense:{row.id}", row.approval_no)
        else:
            review["invalid"] += 1
    return candidates, booked


def report(db, p, directory, project, year, *, details=False, collect_source=None):
    from app.services import profit_mirror
    start, end = date(year, 1, 1), date(year, 12, 31)
    rows = [dict.fromkeys(LABELS, ZERO) for _ in range(12)]
    supplied = set()
    counts = Counter()
    review = {"pending": 0, "invalid": 0, "excluded": 0}
    entries = []
    primary_equipment = set()
    withheld_entries = []
    saved = stored_amounts(db, project, end)
    excluded = {r.entry_key for r in saved if r.kind == "exclude"}
    opening = ZERO

    def add(on, metric, amount, source, identity, note="", kind="auto", stored_id=None, *,
            fallback=False, withheld=""):
        nonlocal opening
        if on > end or (on < start and metric not in ("invoiced", "received")):
            return False
        if metric == "equipment" and not fallback:
            # 冲减到零或人工移除的原账也不能通过另一来源自动补回。
            primary_equipment.add(on.month)
        # A changed source value is a new review decision. Exclusions are scoped to this report only.
        key = sha256(f"{identity}|{on}|{metric}|{amount:.2f}".encode()).hexdigest()
        hidden = key in excluded
        if start <= on and details:
            entry = {"key": key, "date": on, "metric": metric, "amount": amount, "source": source,
                     "kind": kind, "note": note, "excluded": hidden, "stored_id": stored_id}
            if fallback:
                entry["equipment_fallback"] = True
            if withheld and not hidden:
                withheld_entries.append({**entry, "reason": withheld})
            else:
                entries.append(entry)
        if hidden:
            review["excluded"] += int(on >= start)
            return False
        if withheld:
            return False
        if collect_source is not None and source in profit_mirror.SOURCES:
            collect_source(on, metric, amount, source, identity, note, fallback)
        if on < start:
            opening += amount if metric == "invoiced" else -amount
        else:
            rows[on.month - 1][metric] += amount
            supplied.add((on.month, metric))
            counts[source] += 1
        return True

    mirror = profit_mirror.for_report(db, project, year)
    _income(db, p, directory, project, end, add, mirrored=mirror is not None)
    unmatched = [] if details and can_assign(p, directory) else None
    payments = _expenses(db, directory, project, start, end, add, review, unmatched, mirrored=mirror is not None)
    for row in saved:
        if row.kind in {"manual", "upload"}:
            add(row.entry_date, row.metric, row.amount, "Excel 导入" if row.kind == "upload" else "手工新增",
                f"local:{row.id}:{row.updated_at.isoformat()}", row.note, row.kind, row.id)

    versions = operating_review.history(db, project, year)
    if mirror is not None:
        profit_mirror.replay(mirror, year, p, add, payments, review)
    fallback, equipment_basis = operating_equipment.resolve(payments, primary_equipment, versions, add)
    opening += operating_review.prior_balance(versions, year)
    balance = opening
    reconciliation = []
    total = dict.fromkeys([*LABELS, "profit"], ZERO)
    for month, row in enumerate(rows, 1):
        period = f"{year}-{month:02d}"
        review_info = operating_review.apply_month(project, period, row, supplied, balance, versions.get(period, []),
                                                   equipment_basis[month])
        reconciliation.append(review_info)
        row["profit_adjustment"] = Decimal(review_info["adjustments"].get("profit", 0))
        row["profit"] = cash_profit(row) + row["profit_adjustment"]
        row["month"] = month
        balance += row["invoiced"] - row["received"]
        row["unreceived"] = balance
        row["entertainment"] += row["tea_wine"] + row["bonus"]
        for key in total:
            total[key] += row[key]
        for key in UPLOAD:
            if (month, key) not in supplied:
                row[key] = None
    total["unreceived"] = balance
    total["profit_adjustment"] = sum((r["profit_adjustment"] for r in rows), ZERO)
    for key in UPLOAD:
        if all(row[key] is None for row in rows):
            total[key] = None
    result = {"project": project.brief(), "year": year, "rows": rows, "total": total, "opening": opening,
              "equipment_fallback": fallback,
              "review": review, "counts": counts, "generated_at": now(), "daily": bool(project.operation),
              "reconciliation": reconciliation, "ledger": operating_access.all_statements(p) or can_read(p, "invoice"),
              "has_data": bool(counts or opening or any(r["adjustments"] for r in reconciliation))}
    if details:
        result["withheld_equipment"] = withheld_entries
        result["entries"] = sorted(entries, key=lambda row: (row["date"], row["source"], row["key"]), reverse=True)
        if unmatched is not None:
            result["unmatched"] = sorted(unmatched, key=lambda row: (row["date"], row["note"]), reverse=True)
    return result
