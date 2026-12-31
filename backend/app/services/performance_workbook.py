"""Annual/monthly performance from the designated archive and annual sales tabs."""
from datetime import date
import re

from app.core.response import bad_request, not_found
from app.core.timeutil import month_range, today, week_range
from app.services import business_record_access as access, business_workbook as source, workbook_metrics


def _date(text, field):
    if text:
        try:
            return date.fromisoformat(text)
        except ValueError:
            raise bad_request(field + "格式无效") from None
    return None


def page(wb, p, *, db=None, sheet_id="", keyword="", year="", page=1, size=30, raw=False, start="", end="",
         region="", customer="", owner="", business_line="", sign_month="", source_type="", status=""):
    sheets = source.module_sheets(wb, "contracts")
    if raw:
        raise bad_request("经营业绩按年月展示业务明细，逐格原值请从明细行查看")
    if sheet_id and sheet_id != "all" and not any(s.id == sheet_id for s in sheets):
        raise not_found("经营业绩来源子表")
    if year and year != "undated" and not re.fullmatch(r"20\d{2}", str(year)):
        raise bad_request("年份筛选无效")
    start_date, end_date = _date(start, "起始日期"), _date(end, "结束日期")
    if start_date and end_date and start_date > end_date:
        raise bad_request("起始日期不能晚于结束日期")
    if sign_month:
        if not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", sign_month):
            raise bad_request("签订月份格式无效")
        if year and year != sign_month[:4]:
            raise bad_request("签订月份与所选年份不一致")
        year = sign_month[:4]
    date_range = not year and not sign_month and start_date and end_date and start_date.year != end_date.year
    ref = today()
    current_year = str(ref.year)
    year = str(year or ("range" if date_range else (start or end)[:4]) or current_year)
    if source_type not in ("", "wecom", "4"):
        raise bad_request("经营业绩仅使用指定企微工作簿")

    sources = source.performance_sources(wb)
    if year == "undated":
        chosen = list(sources.values())
        notice = "" if chosen else "经营业绩来源子表尚未接入。"
    else:
        first, last = (start_date.year, end_date.year) if date_range else (int(year), int(year))
        chosen = [s for y, s in sources.items() if (first <= y <= last if y else first < source.FIRST_SALES_YEAR)]
        notice = source.performance_notice(wb, first, last)
    if db is None and not access.unrestricted(p):
        from sqlalchemy.orm import object_session
        db = object_session(wb)
    eligible = source.visible_performance_rows(db, wb, p)
    quick_stats = {}
    for key, since in (("month", month_range(ref=ref)[0]), ("week", week_range(ref=ref)[0])):
        metric = workbook_metrics.contract_metrics(wb, since, ref, rows=eligible)
        metric.pop("rows")
        quick_stats[key] = metric

    years = {str(source.FIRST_SALES_YEAR), current_year, *(str(y) for y in sources if y),
             *(r["date_value"][:4] for r in eligible if r["date_value"])}
    if year.isdigit():
        years.add(year)
    years = sorted(years, reverse=True)
    undated = sum(not r["date_value"] for r in eligible)
    rows = [r for r in eligible if (r["date_value"] if year == "range" else not r["date_value"] if year == "undated" else
            r["date_value"] and r["date_value"].startswith(year + "-"))]

    def choices(field):
        return sorted({r[field] for r in rows if r.get(field)})

    options = {"years": years, "regions": choices("region"), "owners": choices("owner"),
               "business_lines": choices("business_line"), "statuses": choices("contract_status"),
               "sources": [{"value": "wecom", "label": "企业微信表格"}], "undated_count": undated}
    if keyword.strip():
        rows = [r for r in rows if source.layout.norm(keyword) in r["_search"]]
    if sign_month:
        rows = [r for r in rows if (r["date_value"] or "").startswith(sign_month + "-")]
    if start or end:
        rows = [r for r in rows if r["date_value"] and (not start or r["date_value"] >= start)
                and (not end or r["date_value"] <= end)]
    if customer.strip():
        rows = [r for r in rows if source.layout.norm(customer) in source.layout.norm(r.get("customer"))]
    for field, value in (("region", region), ("owner", owner), ("business_line", business_line), ("contract_status", status)):
        if value:
            rows = [r for r in rows if source.layout.norm(r.get(field)) == source.layout.norm(value)]

    summary = chosen[0].summary(rows) if chosen else {
        "count": 0, "groups": 0, "review_count": 0,
        **{k: {"value": None, "available": False, "numeric_count": 0, "missing_count": 0} for k in source.METRICS}}
    if notice:
        for field in source.METRICS:
            summary[field].update(value=None, available=False)
    elif not rows and chosen and not access.unrestricted(p):
        # An empty personal list is a known zero. Missing amounts on existing rows remain unknown.
        for field in source.METRICS:
            summary[field]["value"] = "0.00"
    count = len(rows)
    page = min(page, max(1, (count + size - 1) // size))
    # Never include the sheet-wide control totals, row counts or summaries in a personal response.
    limited = not access.unrestricted(p)
    briefs = [s.brief([r for r in eligible if r["sheet_id"] == s.id] if limited else None) for s in chosen]
    brief = dict(briefs[0]) if briefs else None
    if brief:
        brief["summary"] = summary
    if brief and year == "undated":
        brief.update(id="undated", name="未注明签订日期的合同", controls=[])
    if brief and year == "range":
        brief.update(id="range", name="经营业绩期间明细", controls=[])
    period_label = f"{start} 至 {end}" if year == "range" else "未注明签订日期" if year == "undated" else (sign_month.replace("-", " 年 ") + " 月" if sign_month else year + " 年全年")
    return {"active": True, "available": not notice, "note": notice, "current_year": current_year,
            "access_scope": "owner" if limited else "all", "quick_stats": quick_stats,
            "source": source.source_info(wb, p), "sheets": briefs,
            "sheet": brief, "years": years, "summary": summary, "filter_options": options,
            "period": {"year": "" if year == "range" else year, "month": sign_month, "label": period_label,
                       "source_names": [s.name for s in chosen], "source_rule": source.PERFORMANCE_RULE},
            "items": [{k: v for k, v in r.items() if k != "_search"} for r in rows[(page - 1) * size:page * size]],
            "total": count, "page": page, "size": size, "columns": []}
