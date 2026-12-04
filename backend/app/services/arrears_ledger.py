"""欠款维护 A/B/C/D 数据服务：三卡聚合、选项 DISTINCT、组合过滤→全量排序→分页。

金额口径只在 ``arrears_ledger`` 内聚合，**绝不** import 经营业绩/回款/商机聚合。
明细列与「改动前欠费维护列表」一致，取自微盘目录最新一期「全量」sheet 的只读快照。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from app.core.response import bad_request
from app.models import ArrearsLedger
from app.services.arrears_ledger_source import LEDGER_COLUMNS

OPS: tuple[str, ...] = ("all", "telecom", "mobile")
MAX_PAGE_SIZE = 100

# 数值列：按列数据判定排序（改动前列定义中 numeric=True 的列）
NUMERIC_COLUMNS: list[str] = [c["key"] for c in LEDGER_COLUMNS if c["numeric"]]
SORTABLE_KEYS: set[str] = {c["key"] for c in LEDGER_COLUMNS}


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    text = str(value).strip().replace(",", "").replace("¥", "").replace("￥", "").replace("元", "")
    try:
        return Decimal(text)
    except Exception:  # noqa: BLE001 - 非数值按文本排序
        return None


def _sum_amount(db: Session, operator: str | None = None) -> Decimal:
    stmt = select(func.coalesce(func.sum(ArrearsLedger.amount), 0))
    if operator:
        stmt = stmt.where(ArrearsLedger.operator == operator)
    return Decimal(str(db.scalar(stmt) or 0))


def _count_rows(db: Session, operator: str | None = None) -> int:
    stmt = select(func.count(ArrearsLedger.id))
    if operator:
        stmt = stmt.where(ArrearsLedger.operator == operator)
    return int(db.scalar(stmt) or 0)


def overview(db: Session) -> dict[str, Any]:
    """三卡金额：BA 列「应补缴金额」求和；总欠费 = 电信 + 移动。"""
    telecom = _sum_amount(db, "telecom")
    mobile = _sum_amount(db, "mobile")
    counts = {
        "total": _count_rows(db),
        "telecom": _count_rows(db, "telecom"),
        "mobile": _count_rows(db, "mobile"),
    }
    periods = db.scalars(select(distinct(ArrearsLedger.source_period))
                         .where(ArrearsLedger.source_period != "")).all()
    grouped = db.execute(
        select(ArrearsLedger.status, func.count(ArrearsLedger.id),
               func.coalesce(func.sum(ArrearsLedger.amount), 0))
        .group_by(ArrearsLedger.status).order_by(ArrearsLedger.status)
    ).all()
    return {
        "total": telecom + mobile,
        "telecom": telecom,
        "mobile": mobile,
        "counts": counts,
        "categories": [
            {"status": row[0] or "", "count": int(row[1] or 0), "amount": Decimal(str(row[2] or 0))}
            for row in grouped
        ],
        "period": sorted(periods)[0] if periods else "",
    }


def _distinct_values(db: Session, column) -> list[str]:
    rows = db.scalars(select(distinct(column)).where(column.is_not(None))).all()
    return sorted({str(value).strip() for value in rows if str(value or "").strip()})


def options(db: Session) -> dict[str, list[str]]:
    """下拉选项取实际 DISTINCT 值并排序，不硬编码任何枚举。"""
    return {
        "regions": _distinct_values(db, ArrearsLedger.region),
        "groups": _distinct_values(db, ArrearsLedger.group_name),
        "statuses": _distinct_values(db, ArrearsLedger.status),
    }


def _row_matches(row: ArrearsLedger, *, op: str, keyword: str, status: str,
                 region: str, group: str) -> bool:
    """过滤：C/D 由 op 锁定；关键词对「全量」sheet 的 17 列做不区分大小写子串匹配。"""
    if op in ("telecom", "mobile") and row.operator != op:
        return False
    if (status or "").strip() and row.status != status.strip():
        return False
    if (region or "").strip() and row.region != region.strip():
        return False
    if (group or "").strip() and row.group_name != group.strip():
        return False
    term = (keyword or "").strip().lower()
    if not term:
        return True
    values = row.values or {}
    return any(term in str(value).lower() for value in values.values())


def _sort_value(row: ArrearsLedger, key: str) -> tuple[int, Any]:
    """数值列返回 (0, Decimal) 排在前面；文本列返回 (1, str)。"""
    raw = (row.values or {}).get(key)
    if key in NUMERIC_COLUMNS:
        number = _decimal(raw)
        if number is not None:
            return (0, number)
        return (1, str(raw or ""))
    return (1, str(raw or "").lower())


def query(db: Session, *, op: str = "all", keyword: str = "", status: str = "", region: str = "",
          group: str = "", page: int = 1, size: int = 20, sort_key: str = "",
          sort_dir: str = "") -> dict[str, Any]:
    """顺序恒为：过滤 → **全量结果集**排序 → 再分页。"""
    if op not in OPS:
        raise bad_request("运营商参数无效")
    if sort_dir not in ("", "asc", "desc"):
        raise bad_request("排序方向无效")
    if sort_key and sort_key not in SORTABLE_KEYS:
        raise bad_request("排序列无效")
    page = max(1, int(page or 1))
    size = min(MAX_PAGE_SIZE, max(1, int(size or 20)))

    all_rows = list(db.scalars(select(ArrearsLedger)).all())
    filtered = [row for row in all_rows if _row_matches(
        row, op=op, keyword=keyword, status=status, region=region, group=group)]
    if sort_key and sort_dir:
        filtered.sort(key=lambda r: _sort_value(r, sort_key), reverse=(sort_dir == "desc"))
    else:
        filtered.sort(key=lambda r: r.id)

    total = len(filtered)
    amount_total = sum((row.amount for row in filtered), Decimal("0"))
    rows = filtered[(page - 1) * size: page * size]
    items = []
    for row in rows:
        values = dict(row.values or {})
        for column in LEDGER_COLUMNS:
            values.setdefault(column["key"], "")
        # 顶层兼容字段便于既有调用方读取；values 是「全量」sheet 17 列的只读投影
        items.append({
            "id": row.id,
            "operator": row.operator,
            "school": row.school,
            "region": row.region,
            "group_name": row.group_name,
            "project_or_contract": row.project_or_contract,
            "amount": row.amount,
            "bill_period": row.bill_period,
            "overdue_days": row.overdue_days,
            "status": row.status,
            "updated_at": row.updated_at,
            "source_period": row.source_period,
            "values": values,
        })
    return {
        "items": items,
        "total": total,
        "page": page,
        "size": size,
        "columns": [{"key": c["key"], "label": c["label"], "numeric": c["numeric"]}
                    for c in LEDGER_COLUMNS],
        "numeric_columns": list(NUMERIC_COLUMNS),
        "amount_total": amount_total,
    }
