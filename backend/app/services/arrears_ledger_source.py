"""欠费概况数据源：企业微盘「目录」内每期 Excel 的「全量」sheet 只读接入。

与催收任务绑定的 ``ContractWorkbook`` 完全独立，互不读写。

规则（对齐改动前欠费维护列表 git HEAD:frontend/src/views/operations/alarmMaintenance.js
与 backend/app/services/alarm_maintenance_import.py 的列定义）：
- 只读取「全量」sheet 中列字母 A/B/C/D/E/F/AD..AM/BA 对应的 17 列；
- ``I`` 列「结果判定」只保留「已安装」，其它状态的行不读入；
- 欠费金额取 ``BA`` 列「应补缴金额」，``A`` 列「电信总体 / 移动总体」区分运营商；
- 目录每期新增一个 Excel，按文件名期次（YYMMDD）/ 更新时间取最新一期；
- 整份覆盖 ``arrears_ledger`` 只读快照，系统侧不写回企微源文件。

刷新时机：工作台两小时定时检查和手动刷新。
"""
from __future__ import annotations

import io
import re
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Any, Callable
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import column_index_from_string
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.response import bad_request, not_found
from app.core.timeutil import now
from app.models import ArrearsLedger, ArrearsLedgerSource
from app.services import contract_workbook_sync, wecom_authorization
from app.services import wecom_cli_service as cli
from app.services import wecom_import_formats as formats
from app.services.xlsx_compat import repair_empty_fills

SOURCE_KEY = "arrears_ledger_directory"
SHEET_NAME = "全量"
FILTER_LETTER = "I"          # 结果判定
FILTER_VALUE = "已安装"
OPERATOR_LETTER = "A"        # (返回顶部)：电信总体 / 移动总体
AMOUNT_LETTER = "BA"         # 应补缴金额
PERIOD_RE = re.compile(r"(20\d{2})?[-_.]?(\d{2})(\d{2})(\d{2})")

# 改动前「欠费维护」列表的列定义（顺序照搬 alarmColumns.arrears）。
# letter 为该列在「全量」sheet 中的 Excel 列字母；numeric 决定能否做数值排序。
LEDGER_COLUMNS: list[dict[str, Any]] = [
    {"key": "school_name", "label": "学校名称", "letter": "D", "numeric": False},
    {"key": "area", "label": "区域", "letter": "C", "numeric": False},
    {"key": "group", "label": "分组", "letter": "A", "numeric": False},
    {"key": "amount", "label": "应补缴金额", "letter": "BA", "numeric": True},
    {"key": "arrears_months", "label": "应补缴月份", "letter": "AL", "numeric": True},
    {"key": "billing_count", "label": "计费个数", "letter": "E", "numeric": True},
    {"key": "billing_start", "label": "计费月份（移动合同次月）", "letter": "AD", "numeric": False},
    {"key": "writeoff_month", "label": "销账月份", "letter": "AE", "numeric": False},
    {"key": "monthly_due", "label": "每月应交额", "letter": "AF", "numeric": True},
    {"key": "due_months", "label": "应缴月份", "letter": "AG", "numeric": True},
    {"key": "writeoff_amount", "label": "销账金额", "letter": "AH", "numeric": True},
    {"key": "waived_amount", "label": "减免金额", "letter": "AI", "numeric": True},
    {"key": "cumulative_amount", "label": "累计金额", "letter": "AJ", "numeric": True},
    {"key": "paid_months", "label": "已缴月份", "letter": "AK", "numeric": True},
    {"key": "unwritten_paid", "label": "补缴未销账", "letter": "AM", "numeric": True},
    {"key": "central_school", "label": "中心校", "letter": "F", "numeric": False},
    {"key": "sequence", "label": "序号", "letter": "B", "numeric": True},
]
COLUMN_INDEX: dict[str, int] = {
    c["letter"]: column_index_from_string(c["letter"]) - 1 for c in LEDGER_COLUMNS
}
COLUMN_INDEX[FILTER_LETTER] = column_index_from_string(FILTER_LETTER) - 1
MAX_INDEX = max(COLUMN_INDEX.values())


# ---------------------------------------------------------------- 表头 / 单元格

def _normalize(value: Any) -> str:
    """表头宽松归一：去空白/换行、全角括号转半角，便于与源表略有出入的表头比对。"""
    text = str(value or "").replace("\n", "").replace("\r", "").strip()
    return text.replace("（", "(").replace("）", ")").replace(" ", "")


def _expect_header(letter: str) -> str:
    for column in LEDGER_COLUMNS:
        if column["letter"] == letter:
            return _normalize(column["label"])
    return ""


def _cell_text(value: Any) -> Any:
    """公式单元格只取计算后的最终值（data_only 已保证）；日期归一为 YYYY-MM-DD / YYYY-MM。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _amount(value: Any) -> Decimal:
    """BA 列金额解析；空值 / 非数值按 0 处理，不把脏数据中途中止。"""
    if value is None or value == "":
        return Decimal("0")
    text = str(value).strip().replace(",", "").replace("¥", "").replace("￥", "").replace("元", "")
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _operator_of(group_value: Any) -> str | None:
    """A 列「电信总体 / 移动总体」按严格前缀判定业务归属。"""
    text = str(group_value or "").strip()
    if text.startswith("电信"):
        return "telecom"
    if text.startswith("移动"):
        return "mobile"
    return None


def _period_of(name: str, update_time: Any) -> str:
    """从文件名解析期次（如 261127 / 20261127），无匹配时回退更新时间。"""
    for token in re.findall(r"\d{6,8}", name or ""):
        if len(token) == 8:
            return token
        if len(token) == 6:
            return "20" + token
    return str(update_time or "")[:10] or "未识别期次"


# ---------------------------------------------------------------- 目录发现

def _cli_fetch(reader_id: int, binding_id: str, request_id: str) -> Callable[[str, dict], dict]:
    def fetch(method: str, payload: dict) -> dict:
        result = cli.import_read(reader_id, method, payload, binding_id, request_id)
        if result.get("file_path") and method != "disk.files.download":
            import json
            return json.loads(formats.read_output(reader_id, request_id, result["file_path"]))
        return result
    return fetch


def discover_files(fetch: Callable[[str, dict], dict], config: dict) -> list[dict[str, Any]]:
    """枚举微盘目录内的候选 Excel。目录用 space_keywords 指定，文件名用 keywords 匹配。"""
    keywords = str(config.get("keywords") or "").strip()
    space = str(config.get("space_keywords") or "").strip()
    if not keywords and not space:
        raise bad_request("请先配置微盘目录与文件名关键词")
    found: list[dict[str, Any]] = []
    cursor = ""
    for _ in range(20):  # 最多 20 页，避免目录无限增长时失控
        payload: dict[str, Any] = {"keywords": [keywords] if keywords else [], "limit": 100,
                                   "search_type": "file"}
        if space:
            payload["space_keywords"] = [space]
        if cursor:
            payload["cursor"] = cursor
        result = fetch("disk.files.search", payload)
        items = result.get("files")
        if not isinstance(items, list):
            raise bad_request("企业微信未返回完整的文件列表")
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("file_name") or item.get("doc_name") or "")
            if not name.lower().endswith((".xlsx", ".xlsm")):
                continue
            file_id = str(item.get("id") or "")
            if not file_id:
                continue
            found.append({
                "file_id": file_id,
                "file_name": name,
                "period": _period_of(name, item.get("update_time")),
                "update_time": str(item.get("update_time") or ""),
                "period_key": _period_sort_key(name, item.get("update_time")),
            })
        cursor = str(result.get("next_cursor") or "")
        if not result.get("has_more") or not cursor:
            break
    # 同一 file_id 去重；按期次 / 更新时间倒序，最新一期在前
    unique = {row["file_id"]: row for row in found}
    return sorted(unique.values(), key=lambda r: r["period_key"], reverse=True)


def _period_sort_key(name: str, update_time: Any) -> tuple[int, str]:
    """优先用文件名中的日期（YYYYMMDD 或 YYMMDD），其次用更新时间。"""
    digits = re.findall(r"\d{6,8}", name or "")
    for token in digits:
        if len(token) == 8:
            return (int(token), "")
        if len(token) == 6:
            return (int("20" + token), "")
    return (0, str(update_time or ""))


def _download(fetch: Callable[[str, dict], dict], reader_id: int, request_id: str,
              file_id: str) -> bytes:
    result = fetch("disk.files.download", {"file_id": file_id})
    if result.get("file_path"):
        content = formats.read_output(reader_id, request_id, result["file_path"])
    else:
        import base64
        try:
            content = base64.b64decode(result.get("file_content") or "", validate=True)
        except (ValueError, TypeError):
            raise bad_request("微盘未返回有效的 Excel 原件") from None
    if not content:
        raise bad_request("微盘返回的 Excel 原件为空")
    return content


# ---------------------------------------------------------------- 「全量」sheet 解析

def parse_workbook(content: bytes) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """只读解析「全量」sheet，返回 (行列表, 统计)。不修改源文件。"""
    with ZipFile(io.BytesIO(content)) as archive:
        content = repair_empty_fills(archive, content)
    workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
    try:
        if SHEET_NAME not in workbook.sheetnames:
            raise bad_request(f"源文件缺少「{SHEET_NAME}」sheet")
        sheet = workbook[SHEET_NAME]
        iterator = sheet.iter_rows(max_col=MAX_INDEX + 1, values_only=True)
        header = next(iterator, None)
        if header is None:
            raise bad_request(f"「{SHEET_NAME}」sheet 为空")
        # 关键列宽松校验，防止源文件列错位后静默读错数据
        for letter, keyword in ((AMOUNT_LETTER, "应补缴金额"), (FILTER_LETTER, "结果判定"),
                                (OPERATOR_LETTER, "返回顶部")):
            idx = COLUMN_INDEX[letter]
            actual = _normalize(header[idx] if idx < len(header) else "")
            if keyword == "返回顶部":
                continue  # A 列源表头本身是占位文字，不做强校验
            if keyword not in actual:
                raise bad_request(f"「{SHEET_NAME}」sheet 第 {letter} 列应为「{keyword}」，实际为「{actual}」")

        rows: list[dict[str, Any]] = []
        skipped = 0
        for raw in iterator:
            def cell(letter: str) -> Any:
                idx = COLUMN_INDEX[letter]
                return raw[idx] if idx < len(raw) else None

            # I 列结果判定：只保留「已安装」
            if _normalize(cell(FILTER_LETTER)) != FILTER_VALUE:
                skipped += 1
                continue
            operator = _operator_of(cell(OPERATOR_LETTER))
            if operator is None:
                skipped += 1
                continue

            values = {c["key"]: _cell_text(cell(c["letter"])) for c in LEDGER_COLUMNS}
            values["amount"] = str(_amount(cell(AMOUNT_LETTER)))
            amount = Decimal(values["amount"])
            sequence = values.get("sequence")
            try:
                overdue = int(float(str(sequence or 0)))
            except (ValueError, TypeError):
                overdue = 0
            rows.append({
                "operator": operator,
                "school": str(values.get("school_name") or ""),
                "region": str(values.get("area") or ""),
                "group_name": str(values.get("group") or ""),
                "project_or_contract": "",
                "amount": amount,
                "bill_period": str(values.get("billing_start") or ""),
                "overdue_days": overdue,
                "status": FILTER_VALUE,
                "values": values,
            })
        telecom = sum((r["amount"] for r in rows if r["operator"] == "telecom"), Decimal("0"))
        mobile = sum((r["amount"] for r in rows if r["operator"] == "mobile"), Decimal("0"))
        summary = {
            "rows": len(rows),
            "skipped": skipped,
            "total": str(telecom + mobile),
            "telecom": str(telecom),
            "mobile": str(mobile),
        }
        return rows, summary
    finally:
        workbook.close()


# ---------------------------------------------------------------- 刷新（整份覆盖）

def _load_source(db: Session) -> ArrearsLedgerSource | None:
    return db.scalar(select(ArrearsLedgerSource).where(ArrearsLedgerSource.source_key == SOURCE_KEY))


def _ensure_source(db: Session) -> ArrearsLedgerSource:
    source = _load_source(db)
    if source is None:
        source = ArrearsLedgerSource(source_key=SOURCE_KEY, config={}, files=[], summary={})
        db.add(source)
        db.flush()
    return source


def configure(db: Session, config: dict[str, Any]) -> ArrearsLedgerSource:
    """人工配置目录（不改企微源文件）；仅保存目录/关键词/启用状态。"""
    contract_workbook_sync.lock(db, SOURCE_KEY)
    source = _ensure_source(db)
    current = dict(source.config or {})
    for key in ("space_keywords", "keywords", "enabled", "sheet_name"):
        if key in config:
            current[key] = config[key]
    current.setdefault("sheet_name", SHEET_NAME)
    current.setdefault("enabled", True)
    source.config = current
    db.commit()
    return source


def status(db: Session) -> dict[str, Any]:
    """目录配置 + 已发现期次清单 + 当前生效期次 + 刷新状态。"""
    source = _load_source(db)
    if source is None:
        return {"configured": False, "directory": "", "keywords": "", "enabled": False,
                "files": [], "active_period": None, "active_file_name": None,
                "revision": None, "checked_at": None, "synced_at": None,
                "last_error": None, "summary": {}}
    cfg = source.config or {}
    return {
        "configured": bool(cfg.get("space_keywords") or cfg.get("keywords")),
        "directory": cfg.get("space_keywords") or "",
        "keywords": cfg.get("keywords") or "",
        "sheet_name": cfg.get("sheet_name") or SHEET_NAME,
        "enabled": bool(cfg.get("enabled", True)),
        "files": source.files or [],
        "active_period": source.active_period,
        "active_file_name": source.active_file_name,
        "revision": source.revision,
        "checked_at": source.checked_at,
        "synced_at": source.synced_at,
        "last_error": source.last_error,
        "summary": source.summary or {},
    }


def refresh(db: Session, *, force: bool = False, file_id: str | None = None) -> dict[str, Any]:
    """刷新只读快照：发现目录最新一期 → 版本未变且非手动则跳过 → 整份覆盖。

    ``force=True`` 为手动刷新；``file_id`` 可指定查看某一历史期次。
    """
    contract_workbook_sync.lock(db, SOURCE_KEY)
    source = _load_source(db)
    cfg = dict(source.config or {}) if source else {}
    if not cfg.get("enabled", True) and not force:
        return {"changed": False, "skipped": True, "reason": "来源已停用"}
    if not (cfg.get("space_keywords") or cfg.get("keywords")):
        return {"changed": False, "skipped": True, "reason": "尚未配置微盘目录"}

    checked_at = str(now())
    g = wecom_authorization.global_binding(db)
    reader_id = g["reader_id"] or 0
    request_id = uuid.uuid4().hex
    try:
        # 不允许把未固定授权版本的公司来源回退到该员工当前的个人连接。
        if not reader_id or not g.get("binding_id"):
            raise cli.connection_error("unbound")
        binding = cli._owned(reader_id, g["binding_id"])
        fetch = _cli_fetch(reader_id, binding["binding_id"], request_id)
        files = discover_files(fetch, cfg)
        if not files:
            raise not_found("目录内没有匹配的 Excel 文件")
        target = next((f for f in files if f["file_id"] == file_id), None) if file_id else files[0]
        if target is None:
            raise not_found("指定的期次文件不存在")
        revision = f"{target['file_id']}:{target['update_time']}"
        if not force and source.revision == revision and source.synced_at:
            source.checked_at = checked_at
            source.files = files
            source.last_error = None
            db.commit()
            return {"changed": False, "skipped": True, "reason": "已是最新一期",
                    "revision": revision, "period": target["period"]}

        content = _download(fetch, reader_id, request_id, target["file_id"])
        rows, summary = parse_workbook(content)
        digest = sha256(content).hexdigest()[:16]
        _replace_rows(db, rows, target["period"], summary)

        source.files = files
        source.revision = revision
        source.active_file_id = target["file_id"]
        source.active_period = target["period"]
        source.active_file_name = target["file_name"]
        source.summary = {**summary, "file_name": target["file_name"],
                          "period": target["period"], "digest": digest}
        source.checked_at = checked_at
        source.synced_at = str(now())
        source.last_error = None
        db.commit()
        return {"changed": True, "skipped": False, "revision": revision,
                "period": target["period"], "file_name": target["file_name"], **summary}
    except Exception as exc:  # noqa: BLE001 - 保留上次快照，异常态可见
        db.rollback()
        contract_workbook_sync.lock(db, SOURCE_KEY)
        latest = _load_source(db)
        if latest and latest.config == cfg and (not latest.checked_at or latest.checked_at <= checked_at):
            latest.checked_at = checked_at
            latest.last_error = getattr(exc, "message", None) or str(exc) or "刷新失败"
            db.commit()
        raise


def _replace_rows(db: Session, rows: list[dict[str, Any]], period: str,
                  summary: dict[str, Any]) -> None:
    """整份覆盖只读快照（系统侧只读，不写回企微源文件）。"""
    db.execute(delete(ArrearsLedger))
    db.add_all([
        ArrearsLedger(
            operator=row["operator"], school=row["school"], region=row["region"],
            group_name=row["group_name"], project_or_contract="",
            amount=row["amount"], bill_period=row["bill_period"],
            overdue_days=row["overdue_days"], status=row["status"],
            values=row["values"], source_period=period,
        ) for row in rows
    ])
    db.flush()
