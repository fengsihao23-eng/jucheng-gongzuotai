"""Workbook-backed performance statistics and project collection board.

When the fixed WeCom contract workbook is active, `/performance` (API, UI, Excel
export, and Xiaoju queries) reads the exact same source truth as `/contracts`,
`/collections`, and `/board` instead of the legacy `biz_contract` / `biz_payment` tables.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.response import BizError, bad_request
from app.core.timeutil import month_range, prev_month, today
from app.services import (
    business_record_access as access,
    business_workbook as source,
    collection_amounts,
    collection_plans,
    workbook_board,
    workbook_metrics as metrics,
)

ZERO = Decimal("0")


def _decimal(v) -> Decimal | None:
    return Decimal(str(v)) if v is not None else None


def _rate(a: Decimal | None, b: Decimal | None) -> float | None:
    if a is None or not b:
        return None
    return round(float(Decimal(str(a)) / Decimal(str(b))), 4)


def _yoy(cur: Decimal | None, last: Decimal | None) -> float | None:
    if cur is None or not last:
        return None
    return round(float((Decimal(str(cur)) - Decimal(str(last))) / Decimal(str(last))), 4)


def _same_day_last_year(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:
        return d.replace(year=d.year - 1, day=28)


def _period_window(period: str | None) -> tuple[str, date, date, date]:
    T = today()
    period = period or f"{T:%Y-%m}"
    ms, me = month_range(period)
    end = min(me, T) if ms <= T else me
    return period, ms, end, date(ms.year, 1, 1)


def _next_period(period: str) -> str:
    y, m = int(period[:4]), int(period[5:7])
    return f"{y + (m == 12)}-{m % 12 + 1:02d}"


def _group_sum(rows: list[dict], key_fn, value_field: str) -> dict:
    groups = defaultdict(list)
    for row in rows:
        groups[key_fn(row)].append(row)
    return {key: (metrics.amount(items, value_field), len(items)) for key, items in groups.items()}


def _region(row):
    return (row.get("region") or "").strip() or "未注明"


def _paid(metric):
    return metric["amount"] if metric["available"] else None


def _receipts(db, wb, end, months, principal):
    # Reconcile once so monthly, YTD, trend, owner and regional figures share a snapshot.
    allowed = source.collection_row_scope(db, wb, principal)
    periods = metrics.collection_periods(wb)
    result = {}
    key = f"{end:%Y-%m}"
    for _ in range(months):
        result[key] = metrics.collection_metrics(wb, key, end, data=periods.get(key, {}), allowed_rows=allowed)
        key = prev_month(key)
    return result


def _year_receipts(receipts, end):
    months = sorted(k for k, value in receipts.items() if k.startswith(f"{end.year}-") and value["available"])
    rows = [row for key in months for row in receipts[key]["rows"]]
    note = (f"截至 {end} 按核实到账月份累计，含往年合同。已覆盖 {len(months)}/{end.month} 个月。"
            "未提供或待核对的月份不计入。")
    return {"rows": rows, "amount": metrics.amount(rows) if months else None, "count": len(rows) if months else None,
            "available": bool(months), "complete": len(months) == end.month, "months": months, "note": note,
            "label": "年内已核实回款", "last_year": None, "yoy": None, "target": None, "rate": None}


def by_owner(db: Session, wb, period: str | None = None, *, principal=None) -> list[dict]:
    period, ms, end, ys = _period_window(period)
    sales = source.visible_performance_rows(db, wb, principal)
    receipts = _receipts(db, wb, end, end.month, principal)
    return _owners(metrics.contract_metrics(wb, ms, end, rows=sales), metrics.contract_metrics(wb, ys, end, rows=sales),
                   receipts[period], _year_receipts(receipts, end))


def _owners(month, year, pay_m, pay_y):
    m_rows, y_rows, m_pay_rows = month["rows"], year["rows"], pay_m["rows"]
    owner_key = lambda r: (r.get("owner") or "").strip() or "未注明"  # noqa: E731
    m_sign = _group_sum(m_rows, owner_key, "amount")
    y_sign = _group_sum(y_rows, owner_key, "amount")
    y_rec = _group_sum(pay_y["rows"], owner_key, "received")
    m_pay = _group_sum(m_pay_rows, owner_key, "received")

    names = sorted(set(y_sign) | set(m_pay) | set(y_rec))
    rows = []
    for idx, name in enumerate(names, start=1):
        rows.append({
            "owner_id": idx,
            "owner_name": name,
            "dept_code": None,
            "month_sign": m_sign.get(name, (ZERO, 0))[0] if month.get("available", True) else None,
            "month_sign_count": m_sign.get(name, (ZERO, 0))[1] if month.get("available", True) else None,
            "year_sign": y_sign.get(name, (ZERO, 0))[0] if year.get("available", True) else None,
            "year_sign_count": y_sign.get(name, (ZERO, 0))[1] if year.get("available", True) else None,
            "month_pay": m_pay.get(name, (ZERO, 0))[0] if pay_m["available"] else None,
            "year_pay": y_rec.get(name, (ZERO, 0))[0] if pay_y["available"] else None,
        })
    rows.sort(key=lambda r: (r["year_sign"] or ZERO, r["month_sign"] or ZERO), reverse=True)
    for n, r in enumerate(rows, start=1):
        r["rank"] = n
    return rows


def trend(db: Session, wb, period: str | None = None, months: int = 12, *, principal=None) -> list[dict]:
    _, _, end, _ = _period_window(period)
    sales = source.visible_performance_rows(db, wb, principal)
    return _trend(db, wb, end, _receipts(db, wb, end, months, principal), sales, principal)


def _trend(db, wb, end, receipts, sales, principal):
    out = []
    for p, pay in sorted(receipts.items()):
        ms, me = month_range(p)
        finish = min(me, end)
        s = metrics.contract_metrics(wb, ms, finish, rows=sales)
        plan = collection_plans.safe_plan(wb, p, db=db, p=principal)
        tgt = workbook_board.targets(db, p)
        pay_amt = _paid(pay)
        out.append({
            "period": p,
            "sign": s["amount"],
            "sign_count": s["count"], "sign_available": s.get("available", True), "sign_note": s.get("note"),
            "pay": pay_amt,
            "pay_available": pay["available"],
            "planned_pay": plan["amount"],
            "pay_target": tgt,
            "pay_rate": _rate(pay_amt, tgt) if tgt else None,
        })
    return out


def overview(db: Session, wb, period: str | None = None, *, principal=None) -> dict:
    period, ms, end, ys = _period_window(period)
    ly_ms, ly_end, ly_ys = _same_day_last_year(ms), _same_day_last_year(end), date(ms.year - 1, 1, 1)
    pm = prev_month(period)
    pms, pme = month_range(pm)
    next_p = _next_period(period)

    sales = source.visible_performance_rows(db, wb, principal)
    m_sign = metrics.contract_metrics(wb, ms, end, rows=sales)
    y_sign = metrics.contract_metrics(wb, ys, end, rows=sales)
    lm_sign = metrics.contract_metrics(wb, ly_ms, ly_end, rows=sales)
    ly_sign = metrics.contract_metrics(wb, ly_ys, ly_end, rows=sales)
    p_sign = metrics.contract_metrics(wb, pms, pme, rows=sales)

    receipts = _receipts(db, wb, end, 12, principal)
    m_pay, p_pay = receipts[period], receipts[pm]
    y_pay = _year_receipts(receipts, end)
    plan_cur = collection_plans.safe_plan(wb, period, db=db, p=principal)
    plan_next = collection_plans.safe_plan(wb, next_p, db=db, p=principal)
    tgt_m = workbook_board.targets(db, period)

    y_rows = y_sign["rows"]
    m_sign_amt, y_sign_amt = m_sign["amount"], y_sign["amount"]
    lm_sign_amt, ly_sign_amt, p_sign_amt = lm_sign["amount"], ly_sign["amount"], p_sign["amount"]
    m_pay_amt, p_pay_amt = _paid(m_pay), _paid(p_pay)

    m_by_reg = _group_sum(m_sign["rows"], _region, "amount")
    y_by_reg = _group_sum(y_rows, _region, "amount")
    ly_by_reg = _group_sum(ly_sign["rows"], _region, "amount")
    y_rec_by_reg = _group_sum(y_pay["rows"], _region, "received")
    m_pay_by_reg = _group_sum(m_pay["rows"] if m_pay["available"] else [], _region, "received")
    # A receipt may belong to a contract signed in an earlier year.
    regions = sorted(set(y_by_reg) | set(y_rec_by_reg) | set(m_pay_by_reg),
                     key=lambda k: (k == "未注明", -(y_by_reg.get(k, (ZERO, 0))[0] or ZERO), k))
    by_line = []
    for k in regions:
        ys_amt = y_by_reg.get(k, (ZERO, 0))[0] if y_sign.get("available", True) else None
        lys_amt = ly_by_reg.get(k, (ZERO, 0))[0] if ly_sign.get("available", True) else None
        by_line.append({
            "business_line": k,
            "name": k,
            "month_sign": m_by_reg.get(k, (ZERO, 0))[0] if m_sign.get("available", True) else None,
            "month_sign_target": None,
            "month_sign_rate": None,
            "year_sign": ys_amt,
            "year_sign_target": None,
            "year_sign_rate": None,
            "month_pay": m_pay_by_reg.get(k, (ZERO, 0))[0] if m_pay["available"] else None,
            "month_pay_target": None,
            "month_pay_rate": None,
            "year_pay": y_rec_by_reg.get(k, (ZERO, 0))[0] if y_pay["available"] else None,
            "year_pay_target": None,
            "year_pay_rate": None,
            "year_sign_last": lys_amt,
            "year_sign_yoy": _yoy(ys_amt, lys_amt),
            "year_pay_last": None,
            "year_pay_yoy": None,
        })

    return {
        "source_mode": "workbook",
        "source_revision": wb.revision,
        "dimension_label": "按所属区域",
        "dimension_col_label": "区域",
        "period": period,
        "start": ms,
        "end": end,
        "year_start": ys,
        "compare": {"month": [ly_ms, ly_end], "year": [ly_ys, ly_end], "prev_month": pm},
        "month_sign": {
            "available": m_sign.get("available", True), "note": m_sign.get("note"),
            "amount": m_sign_amt, "count": m_sign["count"],
            "last_year": lm_sign_amt, "yoy": _yoy(m_sign_amt, lm_sign_amt),
            "prev": p_sign_amt, "mom": _yoy(m_sign_amt, p_sign_amt),
            "target": None, "rate": None,
        },
        "year_sign": {
            "available": y_sign.get("available", True), "note": y_sign.get("note"),
            "amount": y_sign_amt, "count": y_sign["count"],
            "last_year": ly_sign_amt, "yoy": _yoy(y_sign_amt, ly_sign_amt),
            "target": None, "rate": None,
        },
        "month_pay": {
            "amount": m_pay_amt, "count": m_pay["count"], "available": m_pay["available"],
            "note": m_pay["note"],
            "last_year": None, "yoy": None,
            "prev": p_pay_amt, "mom": _yoy(m_pay_amt, p_pay_amt) if p_pay_amt is not None else None,
            "target": tgt_m, "rate": _rate(m_pay_amt, tgt_m) if tgt_m else None,
            "planned_amount": plan_cur["amount"], "planned_count": plan_cur["count"],
        },
        "planned_pay": {
            "title": "当月预估回款金额",
            "period": period,
            "amount": plan_cur["amount"],
            "count": plan_cur["count"],
            "available": plan_cur["available"], "note": plan_cur["note"],
            "next_available": plan_next["available"], "next_note": plan_next["note"],
            "next_title": "次月预估回款金额",
            "next_period": next_p,
            "next_amount": plan_next["amount"],
            "next_count": plan_next["count"],
        },
        "year_pay": {k: v for k, v in y_pay.items() if k != "rows"},
        "by_line": by_line,
        "by_owner": _owners(m_sign, y_sign, m_pay, y_pay),
        "trend": _trend(db, wb, end, receipts, sales, principal),
    }


def _plan_index(db, wb, period, principal):
    """Validate the full control totals before filtering; only count the original numeric cells."""
    try:
        plan = collection_plans.bucket(wb, period, db=db, p=principal)
    except BizError as exc:
        return None, str(exc)
    if not plan["available"]:
        return None, plan["note"]
    return {(r["sheet_id"], r["row"]): _decimal(r["plan_amount"]) for r in plan["items"]}, plan["note"]


def _summary(rows, plans):
    # An amount under review must not be reintroduced by summing its other parties.
    amount = None if any(r["amount_state"] == "review" for r in rows) else metrics.amount(rows, "contract_amount")
    received = metrics.amount(rows, "received")
    result = {
        "projects": len(rows), "contract_amount": amount, "received": received,
        "receivable": metrics.amount(rows, "receivable"), "pay_rate": _rate(received, amount),
        "overdue": None, "cost": None, "gross_profit": None, "gross_margin": None,
        "delayed_projects": None, "overdue_projects": None,
    }
    for key, index in plans.items():
        result[key] = (sum((r[key] for r in rows if r[key] is not None), ZERO) if index is not None else None)
        result[key + "_count"] = (sum((r["sheet_id"], r["row"]) in index for r in rows)
                                  if index is not None else None)
    return result


def board(db: Session, wb, region: str = "", ref: date | None = None, *, principal=None) -> dict:
    T = ref or today()
    period = f"{T:%Y-%m}"
    sheets = source.collection_sheets(wb)
    if not sheets:
        raise bad_request("回款情况的固定来源未完整同步，暂时无法汇总运营看板")
    all_rows = access.workbook_rows(db, principal, source.module_rows(wb, "collections"))
    regions = sorted({_region(r) for r in all_rows}, key=lambda k: (k == "未注明", k))
    wanted = {region} if region in regions else {x.strip() for x in region.split(",") if x.strip()}
    if wanted:
        all_rows = [r for r in all_rows if _region(r) in wanted]
    current, current_note = _plan_index(db, wb, period, principal)
    following, next_note = _plan_index(db, wb, _next_period(period), principal)
    plans = {"planned_month": current, "planned_next": following}
    rows, by_region, customers = [], defaultdict(list), defaultdict(list)
    for r in all_rows:
        amt, rec, balance = (_decimal(r.get(key)) for key in ("amount", "received", "outstanding"))
        name = _region(r)
        if balance is None:
            status, label = None, "未收未填写"
        elif balance < 0:
            status, label = None, "待核对"
        else:
            status, label = (2, "待回款") if balance else (5, "已结清")
        identity = (r["sheet_id"], r["row"])
        row = {
            "project_code": f"{r['sheet_id']}:{r['row']}", "sheet_id": r["sheet_id"], "row": r["row"],
            "detail_path": f"/collections/items/{r['sheet_id']}/{r['row']}/report",
            "name": r.get("name") or "—", "business_line": name, "line_name": name,
            "customer_name": r.get("customer") or "未注明", "status": status, "status_name": label,
            "is_key": False, "owner_name": r.get("owner") or "—", "contract_count": 1,
            "contract_amount": amt, "amount_state": r.get("collection_amount_state"),
            "received": rec, "receivable": balance, "pay_rate": _rate(rec, amt),
            **{k: index.get(identity) if index is not None else None for k, index in plans.items()},
            "overdue": None, "cost": None, "gross_profit": None, "gross_margin": None,
            "milestone_total": None, "milestone_done": None, "progress": None, "current_node": None,
            "delayed_count": None, "delayed_nodes": [], "alert": None,
        }
        rows.append(row)
        by_region[name].append(row)
        customers[row["customer_name"]].append(row)

    summary = _summary(rows, plans)
    summary.update(unpaid_projects=sum(r["receivable"] != 0 for r in rows),
                   unspecified_projects=sum(r["receivable"] is None for r in rows),
                   planned_month_note=current_note, planned_next_note=next_note)
    overall = collection_amounts.summary(sheets[0], all_rows)
    summary["missing"] = {k: overall[k]["missing_count"] for k in ("amount", "received", "outstanding")}
    summary["review_count"] = overall["amount"]["review_count"]
    by_line = [{"business_line": k, "name": k, **_summary(group, plans)} for k, group in by_region.items()]
    top = [{"customer_name": k, **_summary(group, {})} for k, group in customers.items()]

    def rank(item):
        return (item["contract_amount"] is not None, item["contract_amount"] or ZERO)

    return {
        "source_mode": "workbook", "source_revision": wb.revision,
        "dimension_label": "区域汇总", "dimension_col_label": "所属区域", "regions": regions,
        "selected_regions": sorted(wanted), "as_of": T, "summary": summary, "projects": rows,
        "by_line": sorted(by_line, key=rank, reverse=True),
        "top_customers": sorted(top, key=rank, reverse=True)[:10],
        "aging": {"available": False, "buckets": [], "total": None, "not_due": None, "detail": []},
        "caliber": "汇总固定来源的销售合同和历史合同。合同额按核定主体防重，已收、未收分别汇总原表已填数值。"
                   "预估金额按筛选范围汇总已核对的计划列，合并金额只计原单元格。"
                   "原表未提供成本、毛利、到期日及流程节点，无法统计逾期、账龄和节点进度。",
    }
