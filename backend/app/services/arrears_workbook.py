"""E/G/F 只读快照服务：严格前缀筛选、原始 index 透传、动态表头、公式缓存值投影、同步状态。

- 严格前缀 ``name.startswith("电信"/"移动")``，禁用 in/contains/正则包含/按列序号特殊区分。
- 所有 GET 只读；``check()`` 用全局绑定只读拉取源表快照，不触发经营业绩同步链路。
"""
from __future__ import annotations

import re
from datetime import timezone
from typing import Any

from openpyxl.utils.cell import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.data_sync import SYNC_MINUTES
from app.core.response import bad_request, forbidden, not_found
from app.core.timeutil import utcnow
from app.models import ContractWorkbook
from app.services import contract_workbook_sync as workbook_sync
from app.services import contract_workbook_source as source
from app.services import wecom_authorization
from app.services.contract_workbook_source import cell_value, occupied

OPS: tuple[str, ...] = ("telecom", "mobile")
_NUMERIC_RE = re.compile(
    r"^[+-]?\s*[¥￥]?\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*(?:万|亿|%|元)?\s*$"
)
STALE_SECONDS = (SYNC_MINUTES + 10) * 60
CHECK_THROTTLE_SECONDS = 30.0
_CROSS_OP_MESSAGE = "当前账号无权查看欠款维护"


def prefix_of(op: str) -> str:
    """返回该运营商 sheet 名称的严格前缀。"""
    return "电信" if op == "telecom" else "移动"


def strict_prefix(name: Any, op: str) -> bool:
    """严格开头匹配；不补前缀、不放宽规则、不做包含判断。"""
    return isinstance(name, str) and name.startswith(prefix_of(op))


def _check_op(op: str) -> None:
    if op not in OPS:
        raise bad_request("运营商标记无效")


def cell_text(cell: Any) -> Any:
    """取公式**缓存计算最终值**：cell["value"] / rich_string 拼接 / link_text，绝不展示 formula 文本。"""
    value = cell_value(cell)
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def is_numeric_column(values: list[Any]) -> bool:
    """非空值中 ≥80% 能被数值正则（含 ¥ / 千分位 / 万元）解析即判为数值列。

    本模块自实现，不 import business_workbook.number。
    """
    non_empty = [v for v in values if v is not None and str(v).strip() != ""]
    if not non_empty:
        return False
    matched = sum(1 for v in non_empty if _NUMERIC_RE.fullmatch(str(v).strip()) is not None)
    return matched / len(non_empty) >= 0.8


def load_workbook(db: Session, task) -> ContractWorkbook | None:
    """按 ``task.source_key`` 读取既有快照行；不存在返回 None（G 页显示空态）。"""
    return db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == task.source_key))


def list_sheets(db: Session, task, op: str) -> dict[str, Any]:
    """G 页卡片：按严格前缀筛选，``index`` 恒为完整 sheets 列表的原始 0-based 下标。"""
    _check_op(op)
    wb = load_workbook(db, task)
    sheets = (wb.sheets if wb is not None else None) or []
    cards = []
    for index, sheet in enumerate(sheets):
        name = sheet.get("name") if isinstance(sheet, dict) else None
        # 空 sheet（仅表头无数据行）同样生成卡片。
        if strict_prefix(name, op):
            cards.append({"index": index, "name": name})
    return {
        "task_title": task.title,
        "sheets": cards,
        "revision": wb.revision if wb is not None else None,
    }


def sheet_view(db: Session, task, sheet_index: int, op: str, keyword: str = "") -> dict[str, Any]:
    """F 页：动态表头 + 全量不分页数据；服务端校验 sheet 名前缀与 op 一致。"""
    _check_op(op)
    wb = load_workbook(db, task)
    sheets = (wb.sheets if wb is not None else None) or []
    if not isinstance(sheet_index, int) or sheet_index < 0 or sheet_index >= len(sheets):
        raise not_found("子表不存在")
    sheet = sheets[sheet_index]
    if not isinstance(sheet, dict):
        raise not_found("子表不存在")
    name = sheet.get("name") or ""
    if not strict_prefix(name, op):
        # 防跨运营商读取：即便猜到原始 index 也不能读另一个业务的 sheet。
        raise forbidden(_CROSS_OP_MESSAGE)

    rows = [row for row in (sheet.get("rows") or []) if isinstance(row, dict)]
    width = max((len(row.get("cells") or []) for row in rows), default=0)

    # 首个占用行的 cells 为表头；列名按列序号一一对应，缺省回退列字母。零硬编码列名。
    header_position: int | None = None
    header_cells: list[Any] = []
    for position, row in enumerate(rows):
        cells = row.get("cells") or []
        if any(occupied(cell) for cell in cells):
            header_position, header_cells = position, cells
            break
    columns: list[dict[str, Any]] = []
    for i in range(width):
        raw_label = cell_text(header_cells[i]) if i < len(header_cells) else ""
        label = str(raw_label).strip()
        columns.append({"key": f"c{i}", "label": label or get_column_letter(i + 1), "numeric": False})

    body_rows = rows[header_position + 1:] if header_position is not None else []
    matrix: list[list[Any]] = []
    for row in body_rows:
        cells = row.get("cells") or []
        if not any(occupied(cell) for cell in cells):
            continue
        matrix.append([cell_text(cells[i]) if i < len(cells) else "" for i in range(width)])

    term = (keyword or "").strip().lower()
    if term:
        matrix = [row for row in matrix if any(term in str(value).lower() for value in row)]

    for i, column in enumerate(columns):
        column["numeric"] = is_numeric_column([row[i] for row in matrix])

    return {
        "task_title": task.title,
        "sheet_name": name,
        "columns": columns,
        "rows": matrix,
        "revision": wb.revision if wb is not None else None,
    }


def check(db: Session, task, *, actor_id: int | None = None) -> dict[str, Any]:
    """Refresh an existing task's snapshot without publishing it to the contract ledger."""
    return refresh_snapshot(db, task.source_key, actor_id=actor_id)


def refresh_snapshot(db: Session, key: str, *, actor_id: int | None = None,
                     throttle_seconds: int = CHECK_THROTTLE_SECONDS) -> dict[str, Any]:
    if not workbook_sync.is_arrears_source(key):
        raise not_found("欠费催收来源")
    workbook_sync.lock(db, key)
    wb = db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == key))
    if wb is None:
        raise not_found("固定来源")
    checked_at = utcnow()
    last = wb.checked_at
    if last is not None:
        last = last if last.tzinfo else last.replace(tzinfo=timezone.utc)
        if (checked_at - last).total_seconds() < throttle_seconds:
            return {"changed": False, "revision": wb.revision, "summary": wb.summary or {}, "throttled": True}

    binding = wecom_authorization.global_binding(db)
    if not binding["reader_id"] or not binding["binding_id"]:
        raise bad_request("请先在经营业绩页绑定企业微信读取账号")
    cfg = {**(wb.config or {}), "reader_id": binding["reader_id"], "binding_id": binding["binding_id"],
           "arrears_only": True}
    try:
        revision, sheets = source.fetch_workbook(cfg, wb.revision)
        changed = sheets is not None
        if changed:
            wb.sheets, wb.revision = sheets, revision
            wb.summary = {"sheets": len(sheets), "rows": sum(len(s.get("rows") or []) for s in sheets), "source_only": True}
            wb.synced_at = checked_at
        wb.checked_at, wb.last_error = checked_at, None
        log_op(db, actor_id, "arrears.workbook.check", "contract_workbook", key,
               after={"changed": changed, "revision": wb.revision})
        db.commit()
        return {"changed": changed, "revision": wb.revision, "summary": wb.summary or {}, "throttled": False}
    except Exception as exc:
        db.rollback()
        workbook_sync.lock(db, key)
        latest = db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == key))
        if latest and (latest.checked_at is None or latest.checked_at <= checked_at):
            latest.checked_at = checked_at
            latest.last_error = getattr(exc, "message", None) or str(exc)
            db.commit()
        raise


def status(db: Session, task) -> dict[str, Any]:
    """五状态用；只读透传全局授权状态，不返回官方授权链接。

    ``authorization_required`` / ``last_error`` 恒取全局来源行，欠款维护不保存第二份。
    """
    g = wecom_authorization.global_binding(db)
    wb = load_workbook(db, task)
    if wb is None:
        return {"revision": None, "checked_at": None, "synced_at": None,
                "last_error": g["last_error"] or "尚未绑定可用的共享盘文件", "stale": True,
                "url": None, "authorization_required": bool(g["authorization_required"]),
                "source_url": task.source_url}
    age: float | None = None
    if wb.checked_at is not None:
        checked = wb.checked_at
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=timezone.utc)
        age = (utcnow() - checked).total_seconds()
    config = wb.config or {}
    enabled = bool(config.get("arrears_only") or config.get("enabled"))
    last_error = g["last_error"] or wb.last_error
    stale = bool(last_error or age is None or age > STALE_SECONDS or not enabled)
    return {
        "revision": wb.revision,
        "checked_at": wb.checked_at,
        "synced_at": wb.synced_at,
        "last_error": last_error,
        "stale": stale,
        "url": (wb.config or {}).get("url"),
        "authorization_required": bool(g["authorization_required"]),
        "source_url": task.source_url,
    }
