"""校付通咨询统计与明细（C2 页面）。

本期只建表并读取展示（PRD 4.2/5.4）：表 ``cs_xft_consult`` 里暂时没有数据时
5 张指标卡显示 0、表格显示「暂无数据」；往表里写数据的功能（接口接入或表格同步）
等数据来源确定后再补，页面与表结构不需要再改。

时间口径：按「创建时间」（业务列 ``created_on``）计算；
「已处理」= 处理状态等于「已解决」（存储列 ``resolved``）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import day_bounds, today
from app.models import CsConsultSource, CsXftConsult
from app.services.cs_consult_service import check_period, month_bounds, year_bounds
from app.services.cs_xft_source import SOURCE_KEY


def summary(db: Session, year: int, month: int) -> dict[str, Any]:
    """校付通咨询的 5 个数字（统计口径与日常咨询一致，时间列换成 created_on）+ 同步状态。"""
    year, month = check_period(year, month)
    month_start, month_end = month_bounds(year, month)
    year_start, year_end = year_bounds(year)
    today_start, today_end = day_bounds(today())
    in_month = (CsXftConsult.created_on >= month_start) & (CsXftConsult.created_on < month_end)
    in_year = (CsXftConsult.created_on >= year_start) & (CsXftConsult.created_on < year_end)
    in_today = (CsXftConsult.created_on >= today_start) & (CsXftConsult.created_on < today_end)
    return {
        "period": {"year": year, "month": month, "label": f"{year} 年 {month} 月"},
        "years": _available_years(db),
        "kpi": {
            "today": int(db.scalar(select(func.count()).select_from(CsXftConsult).where(in_today)) or 0),
            "month": int(db.scalar(select(func.count()).select_from(CsXftConsult).where(in_month)) or 0),
            "year": int(db.scalar(select(func.count()).select_from(CsXftConsult).where(in_year)) or 0),
            "total": int(db.scalar(select(func.count()).select_from(CsXftConsult)) or 0),
            "pending": int(db.scalar(select(func.count()).select_from(CsXftConsult).where(
                CsXftConsult.resolved.is_(False))) or 0),
        },
        "sync": _sync_state(db),
    }


def _sync_state(db: Session) -> dict[str, Any]:
    """同步状态（与 A1 相同的三个字段），供页面显示「数据更新于 …」和错误提示。"""
    source = db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == SOURCE_KEY))
    return {
        "synced_at": source.synced_at if source else None,
        "last_error": source.last_error if source else None,
        "sheet_name": source.sheet_name if source else None,
    }


def _available_years(db: Session) -> list[int]:
    rows = db.scalars(select(func.extract("year", CsXftConsult.created_on)).distinct()).all()
    return sorted({int(r) for r in rows if r is not None} | {today().year}, reverse=True)


def records(db: Session, year: int, month: int, page: int = 1, page_size: int = 20,
            pending: bool = False) -> dict[str, Any]:
    """校付通咨询明细（分页）：所选月份、按创建时间从新到旧。

    ``pending=True`` 时只返回处理状态非「已解决」的全部记录（不限年月），
    与汇总接口 ``kpi.pending`` 的统计口径一致，供「待处理问题数量」卡片点击联动。
    """
    if pending:
        scope = CsXftConsult.resolved.is_(False)
    else:
        year, month = check_period(year, month)
        start, end = month_bounds(year, month)
        scope = (CsXftConsult.created_on >= start) & (CsXftConsult.created_on < end)
    total = int(db.scalar(select(func.count()).select_from(CsXftConsult).where(scope)) or 0)
    rows = db.scalars(select(CsXftConsult).where(scope)
                      .order_by(CsXftConsult.created_on.desc().nullslast(), CsXftConsult.id.desc())
                      .offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [_record(row) for row in rows], "total": total, "page": page, "page_size": page_size}


def _record(row: CsXftConsult) -> dict[str, Any]:
    return {
        "id": row.id, "complaint_type": row.complaint_type, "customer_account": row.customer_account,
        "order_amount": row.order_amount, "problem_type": row.problem_type,
        "description": row.description, "contact": row.contact, "complaint_count": row.complaint_count,
        "escalated": row.escalated, "created_on": row.created_on, "created_raw": row.created_raw,
        "handled_on": row.handled_on,
        "channel": row.channel, "status": row.status, "resolved": row.resolved,
    }
