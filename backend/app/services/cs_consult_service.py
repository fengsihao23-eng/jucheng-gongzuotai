"""日常咨询记录统计与客服绩效计算（C1 日常咨询记录、C3 客服绩效共用同一张表）。

口径（PRD 3.1/4.1/4.3）：
- 一条咨询算在哪一天/哪个月，看「填写时间」（``filled_at``）；识别不出时间的记录
  只计入「累计咨询数量」，不计入当日/本月/年度等按时间的数字。
- 「已处理」= 进度情况等于「已解决」；其余（含空）都算未处理。
- 客服绩效按「负责人」分组；负责人为空的记录不归入任何一个客服坐席。
- 所选月份在 ``cs_performance_monthly`` 已有保存结果时直接返回（固化），
  否则按最新同步数据实时计算。
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.response import bad_request
from app.core.timeutil import TZ, day_bounds, today
from app.models import CsConsultRecord, CsConsultSource, CsPerformanceMonthly

RATIO_CAP = Decimal("1.2")  # 处量比值封顶：超出部门人均 1.2 倍的部分不再加分
DISTRIBUTE_LIMIT = 8  # 图表配色只有 8 个，超出合并为「其他」


def month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    """所选月份的范围：本月第一天零点（含）到下个月第一天零点（不含），东八区。"""
    start = datetime(year, month, 1, tzinfo=TZ)
    end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=TZ)
    return start, end


def year_bounds(year: int) -> tuple[datetime, datetime]:
    return datetime(year, 1, 1, tzinfo=TZ), datetime(year + 1, 1, 1, tzinfo=TZ)


def check_period(year: int | None, month: int | None) -> tuple[int, int]:
    """校验并补全统计时间：不传取当前年月；月份不在 1~12 或年份越界时返回参数错误。"""
    now = today()
    year = now.year if year is None else int(year)
    month = now.month if month is None else int(month)
    if not 2000 <= year <= 2100:
        raise bad_request("年份不合法")
    if not 1 <= month <= 12:
        raise bad_request("月份不合法")
    return year, month


def available_years(db: Session) -> list[int]:
    """可选年份：库里出现过的年份 + 当前年份，从大到小。"""
    rows = db.scalars(select(CsConsultRecord.year).distinct()).all()
    return sorted({*rows, today().year}, reverse=True)


def _distribute(rows: list[tuple[str | None, int]], empty_label: str) -> list[dict[str, Any]]:
    """分组计数 → 名称/占比列表。空名称归入指定标签；超过 8 类时从第 9 类起合并为「其他」。"""
    merged: dict[str, int] = {}
    for name, count in rows:
        key = name if name else empty_label
        merged[key] = merged.get(key, 0) + count
    items = sorted(merged.items(), key=lambda kv: -kv[1])
    named = [(k, v) for k, v in items if k != "其他"]
    if len(named) <= DISTRIBUTE_LIMIT - 1:
        head, other = named, merged.get("其他", 0)
    else:
        head, other = named[:DISTRIBUTE_LIMIT - 1], merged.get("其他", 0) + sum(v for _, v in named[DISTRIBUTE_LIMIT - 1:])
    result = [{"name": k, "count": v} for k, v in head]
    if other or not result:
        result.append({"name": "其他", "count": other})
    return result


def _with_ratio(items: list[dict[str, Any]], total: int) -> list[dict[str, Any]]:
    for item in items:
        item["ratio"] = (item["count"] / total) if total else 0
    return items


def summary(db: Session, year: int, month: int) -> dict[str, Any]:
    """A1 汇总数据：统计时间、可选年份、5 个数字、全年各月、渠道分布、项目分布、同步状态。"""
    month_start, month_end = month_bounds(year, month)
    year_start, year_end = year_bounds(year)
    today_start, today_end = day_bounds(today())
    scope = (CsConsultRecord.filled_at >= month_start) & (CsConsultRecord.filled_at < month_end)
    total = int(db.scalar(select(func.count()).select_from(CsConsultRecord)) or 0)
    month_total = int(db.scalar(select(func.count()).select_from(CsConsultRecord).where(scope)) or 0)
    year_total = int(db.scalar(select(func.count()).select_from(CsConsultRecord).where(
        (CsConsultRecord.filled_at >= year_start) & (CsConsultRecord.filled_at < year_end))) or 0)
    today_total = int(db.scalar(select(func.count()).select_from(CsConsultRecord).where(
        (CsConsultRecord.filled_at >= today_start) & (CsConsultRecord.filled_at < today_end))) or 0)
    pending = int(db.scalar(select(func.count()).select_from(CsConsultRecord).where(
        CsConsultRecord.resolved.is_(False))) or 0)
    # 全年各月条数（补齐 12 个月）
    monthly = [0] * 12
    for m, count in db.execute(
            select(func.extract("month", CsConsultRecord.filled_at), func.count()).where(
                (CsConsultRecord.filled_at >= year_start) & (CsConsultRecord.filled_at < year_end)
            ).group_by(func.extract("month", CsConsultRecord.filled_at))):
        monthly[int(m) - 1] = int(count)
    channels = _with_ratio(_distribute(list(db.execute(
        select(CsConsultRecord.source_prefix, func.count()).where(scope)
        .group_by(CsConsultRecord.source_prefix))), "其他"), month_total)
    projects = _with_ratio(_distribute(list(db.execute(
        select(CsConsultRecord.project_name, func.count()).where(scope)
        .group_by(CsConsultRecord.project_name))), "未填写项目"), month_total)
    source = db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == "cs_consult_workbook"))
    return {
        "period": {"year": year, "month": month, "label": f"{year} 年 {month} 月"},
        "years": available_years(db),
        "kpi": {"today": today_total, "month": month_total, "year": year_total, "total": total, "pending": pending},
        "monthly": monthly,
        "channels": channels,
        "projects": projects,
        "sync": {
            "synced_at": source.synced_at if source else None,
            "last_error": source.last_error if source else None,
            "sheet_name": source.sheet_name if source else None,
        },
    }


def records(db: Session, year: int, month: int, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    """A2 问题咨询详细记录（分页）：所选月份、按填写时间从新到旧；时间无法识别的记录不在月份范围内。"""
    start, end = month_bounds(year, month)
    scope = (CsConsultRecord.filled_at >= start) & (CsConsultRecord.filled_at < end)
    total = int(db.scalar(select(func.count()).select_from(CsConsultRecord).where(scope)) or 0)
    rows = db.scalars(select(CsConsultRecord).where(scope)
                      .order_by(CsConsultRecord.filled_at.desc().nullslast(), CsConsultRecord.id.desc())
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [_record(row) for row in rows], "total": total, "page": page, "page_size": page_size}


def pending(db: Session, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    """A3 待处理问题列表（分页）：所有进度情况不是「已解决」的记录，不分时间。"""
    scope = CsConsultRecord.resolved.is_(False)
    total = int(db.scalar(select(func.count()).select_from(CsConsultRecord).where(scope)) or 0)
    rows = db.scalars(select(CsConsultRecord).where(scope)
                      .order_by(CsConsultRecord.filled_at.desc().nullslast(), CsConsultRecord.id.desc())
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [_record(row) for row in rows], "total": total, "page": page, "page_size": page_size}


def _record(row: CsConsultRecord) -> dict[str, Any]:
    return {
        "id": row.id, "customer_name": row.customer_name, "source_text": row.source_text,
        "project_name": row.project_name, "problem_type": row.problem_type,
        "filled_at": row.filled_at, "filled_raw": row.filled_raw, "description": row.description,
        "owner_name": row.owner_name, "progress": row.progress, "resolved": row.resolved,
    }


def performance(db: Session, year: int, month: int) -> dict[str, Any]:
    """C1 接口 C：客服绩效汇总。已固化的月份直接返回保存的结果，否则实时计算。"""
    saved = db.scalars(select(CsPerformanceMonthly).where(
        CsPerformanceMonthly.year == year, CsPerformanceMonthly.month == month)
        .order_by(CsPerformanceMonthly.handled.desc(), CsPerformanceMonthly.id)).all()
    if saved:
        first = saved[0]
        return {
            "period": {"year": year, "month": month, "label": f"{year} 年 {month} 月"},
            "years": available_years(db),
            "dept_total": first.dept_total, "agent_count": first.agent_count,
            "dept_avg": float(first.dept_avg), "settled": True,
            "rows": [{
                "agent": row.agent_name, "handled": row.handled, "resolved": row.resolved,
                "resolve_rate": float(row.resolve_rate), "volume_score": float(row.volume_score),
                "resolve_score": float(row.resolve_score), "score": float(row.score),
            } for row in saved],
        }
    return _compute(db, year, month)


def _compute(db: Session, year: int, month: int) -> dict[str, Any]:
    """按 PRD 4.3 的分数计算规则实时计算（权重各 50%，处理量比值封顶 1.2，满分 110）。"""
    start, end = month_bounds(year, month)
    scope = (CsConsultRecord.filled_at >= start) & (CsConsultRecord.filled_at < end)
    dept_total = int(db.scalar(select(func.count()).select_from(CsConsultRecord).where(scope)) or 0)
    grouped = list(db.execute(
        select(CsConsultRecord.owner_name, func.count(),
               func.sum(case((CsConsultRecord.resolved.is_(True), 1), else_=0))).where(
            scope & (CsConsultRecord.owner_name != "")).group_by(CsConsultRecord.owner_name)))
    agent_count = len(grouped)
    dept_avg = (Decimal(dept_total) / Decimal(agent_count)) if agent_count else Decimal("0")
    rows = []
    for owner, handled, resolved in sorted(grouped, key=lambda item: (-int(item[1]), item[0])):
        handled, resolved = int(handled), int(resolved or 0)
        rate = (Decimal(resolved) / Decimal(handled)) if handled else Decimal("0")
        ratio = min(Decimal(handled) / dept_avg, RATIO_CAP) if dept_avg else Decimal("0")
        volume_score = _round1(ratio * 100 * Decimal("0.5"))
        resolve_score = _round1(rate * 100 * Decimal("0.5"))
        rows.append({
            "agent": owner, "handled": handled, "resolved": resolved,
            "resolve_rate": float(rate), "volume_score": float(volume_score),
            "resolve_score": float(resolve_score), "score": float(_round1(volume_score + resolve_score)),
        })
    return {
        "period": {"year": year, "month": month, "label": f"{year} 年 {month} 月"},
        "years": available_years(db),
        "dept_total": dept_total, "agent_count": agent_count, "dept_avg": float(dept_avg),
        "settled": False, "rows": rows,
    }


def _round1(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.1"))


def settle_last_month(db: Session) -> dict[str, Any]:
    """固化上个月的客服绩效结果（由同步服务在每次同步后调用）。

    上个月已经有保存结果时直接结束（同一月份不会被重复保存、不会被覆盖）；
    上个月没有任何咨询记录时不写入。
    """
    now = today()
    year, month = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
    exists = db.scalar(select(func.count()).select_from(CsPerformanceMonthly).where(
        CsPerformanceMonthly.year == year, CsPerformanceMonthly.month == month)) or 0
    if int(exists) > 0:
        return {"settled": False, "message": f"{year} 年 {month} 月的结果已保存过"}
    result = _compute(db, year, month)
    if not result["rows"]:
        return {"settled": False, "message": f"{year} 年 {month} 月没有咨询记录"}
    settled_at = datetime.now(TZ)
    for row in result["rows"]:
        db.add(CsPerformanceMonthly(
            year=year, month=month, agent_name=row["agent"][:60],
            dept_total=result["dept_total"], agent_count=result["agent_count"],
            dept_avg=Decimal(str(result["dept_avg"])).quantize(Decimal("0.01")),
            handled=row["handled"], resolved=row["resolved"],
            resolve_rate=Decimal(str(row["resolve_rate"])).quantize(Decimal("0.000001")),
            volume_score=Decimal(str(row["volume_score"])), resolve_score=Decimal(str(row["resolve_score"])),
            score=Decimal(str(row["score"])), settled_at=settled_at))
    db.commit()
    return {"settled": True, "year": year, "month": month, "rows": len(result["rows"])}
