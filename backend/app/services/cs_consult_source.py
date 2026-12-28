"""客服咨询记录同步服务：按固定链接读取企业微信共享盘在线表格的「当年」工作表。

读取方式与欠款维护里「催收任务」任务卡相同：给定在线表格链接，按链接直接读取
（``contract_workbook_source.fetch_workbook`` / ``read_online`` / ``cell_value``），
不走关键词搜索；读取授权借用 ``wecom_authorization.global_binding``。

同步流程（PRD 5.2 / 技术方案 5.3）：
1. 读取 ``cs_consult_source`` 配置；还没有配置时自动写入固定的在线表格链接；
2. 加锁并取得企业微信读取授权；
3. 按链接读取在线表格（版本号没变时返回「没有变化」）；
4. 找到名字为当年的工作表（优先「2026年」，其次「2026」）；
5. 按列标题找到 8 列（不依赖列顺序），逐行解析；
6. 整体替换系统里当年的记录（同一事务，往年数据不动）；
7. 记录同步结果并写操作日志；
8. 固化上个月的客服绩效结果（调用 ``cs_consult_service.settle_last_month``）。

任何一步出错：撤销本次全部数据库改动，保留上一次同步成功的数据，
把出错原因写进 ``cs_consult_source.last_error``，页面据此提示。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from app.core.audit import log_op, snapshot
from app.core.response import BizError, bad_request
from app.core.timeutil import TZ, today, utcnow
from app.models import CsConsultRecord, CsConsultSource
from app.services import contract_workbook_sync as workbook_sync
from app.services import wecom_authorization
from app.services.arrears_tasks import normalize_source_url
from app.services.contract_workbook_source import cell_value, fetch_workbook

SOURCE_KEY = "cs_consult_workbook"
# 客服部登记咨询记录的在线表格，链接固定（PRD 5.2）
DEFAULT_URL = "https://doc.weixin.qq.com/sheet/e3_Af0ANQYiAMgCNxN01vFWASBWJ2nuN"
MAX_CONSULT_ROWS = 100_000
MAX_CONSULT_CELLS = 1_000_000

# 列标题别名表（按顺序尝试，不依赖列的先后顺序）。填写时间、问题描述为必须有列。
FIELD_ALIASES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("customer_name", ("客户昵称", "客户名称", "昵称", "客户"), False),
    ("source_text", ("咨询来源", "来源"), False),
    ("project_name", ("所属项目", "项目"), False),
    ("problem_type", ("问题类型", "类型"), False),
    ("filled_at", ("填写时间", "登记时间", "时间", "日期"), True),
    ("description", ("问题描述", "问题内容", "描述", "问题"), True),
    ("owner_name", ("负责人", "处理人", "客服"), False),
    ("progress", ("进度情况", "进度", "处理状态", "状态"), False),
)
REQUIRED_FIELDS: tuple[str, ...] = ("filled_at", "description")
FIELD_LABELS: dict[str, str] = {
    "customer_name": "客户昵称", "source_text": "咨询来源", "project_name": "所属项目",
    "problem_type": "问题类型", "filled_at": "填写时间", "description": "问题描述",
    "owner_name": "负责人", "progress": "进度情况",
}
# 在线表格内部用数字表示日期（Excel 序列），换算基准 1899-12-30
EXCEL_EPOCH = date(1899, 12, 30)
DASHES = ("-", "－", "—")


def default_config() -> dict[str, Any]:
    url, _, docid = normalize_source_url(DEFAULT_URL)
    return {"url": url, "docid": docid, "enabled": True}


def _norm_header(value: Any) -> str:
    """标题文字简化：去首尾空格和换行、全角括号/冒号转半角、全角空格转半角。"""
    if value is None:
        return ""
    text = str(value)
    for old, new in (("（", "("), ("）", ")"), ("：", ":"), ("\u3000", " "), ("\n", ""), ("\r", "")):
        text = text.replace(old, new)
    return text.strip()


def channel_prefix(text: Any) -> str:
    """渠道 = 咨询来源里第一个短横线（半角/全角/长横线）前面的文字；没有横线时整段就是渠道。"""
    raw = "" if text is None else str(text).strip()
    if not raw:
        return ""
    for index, char in enumerate(raw):
        if char in DASHES:
            head = raw[:index].strip()
            return head or raw
    return raw


def parse_fill_time(raw: Any, year: int) -> tuple[datetime | None, str]:
    """识别填写时间。返回 ``(带东八区时区的时间, 识别失败时的原文)``。

    识别顺序：日期类型值 → 20000~60000 的表格日期数字 → 常见文字写法 → 只有月日（年份取工作表年份）
    → 都失败时时间为空并保留原文。
    """
    if raw is None or raw == "":
        return None, ""
    if isinstance(raw, datetime):
        return (raw if raw.tzinfo else raw.replace(tzinfo=TZ)), ""
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day, tzinfo=TZ), ""
    number: float | None = None
    text = str(raw).strip() if isinstance(raw, str) else ""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        number = float(raw)
    elif text.replace(".", "", 1).isdigit():
        try:
            number = float(text)
        except ValueError:
            number = None
    elif text:
        # 统一分隔符后按常见写法逐一尝试；「1月2日」这类只有月日的写法年份取工作表年份
        normalized = text.replace("：", ":").replace("/", "-").replace("．", ".")
        if "年" in normalized or "月" in normalized:
            normalized = normalized.replace("年", "-").replace("月", "-").replace("日", "")
        parsed = None
        matched_year = False
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y.%m.%d",
                    "%m-%d %H:%M", "%m-%d"):
            try:
                parsed = datetime.strptime(normalized.strip(), fmt)
                matched_year = fmt.startswith("%Y")
                break
            except ValueError:
                continue
        if parsed is None:
            return None, text[:40]
        if matched_year:
            return parsed.replace(tzinfo=TZ), ""
        try:
            return parsed.replace(year=year, tzinfo=TZ), ""
        except ValueError:  # 例如 2 月 29 日遇到非闰年
            return None, text[:40]
    if number is not None and 20000 <= number <= 60000:
        day = EXCEL_EPOCH + timedelta(days=int(number))
        return datetime(day.year, day.month, day.day, tzinfo=TZ), ""
    return None, (text or str(raw)).strip()[:40]


def pick_sheet(sheetnames: list[str], year: int) -> str:
    """从子表名称清单里找当年的工作表；两个候选都存在时优先「{year}年」。找不到返回空。"""
    for name in (f"{year}年", str(year)):
        if name in sheetnames:
            return name
    return ""


def _match_columns(cells: list[Any]) -> dict[str, int]:
    found: dict[str, int] = {}
    for index, cell in enumerate(cells):
        text = _norm_header(cell_value(cell))
        if not text:
            continue
        for field, aliases, _required in FIELD_ALIASES:
            if field not in found and text in aliases:
                found[field] = index
                break
    return found


def _header_columns(rows: list[dict]) -> tuple[int | None, dict[str, int]]:
    for entry in rows[:10]:
        matched = _match_columns(entry.get("cells") or [])
        if all(field in matched for field in REQUIRED_FIELDS):
            return entry.get("row"), matched
    return None, {}


def _consult_columns(rows: list[dict]) -> tuple[int, int] | None:
    _, columns = _header_columns(rows)
    return (min(columns.values()) + 1, max(columns.values()) + 1) if columns else None


def _year_sheets(sheets: list[dict], year: int) -> list[dict]:
    name = pick_sheet([sheet.get("name") or "" for sheet in sheets], year)
    if not name:
        raise BizError(40401, f"在线表格中找不到名为「{year}年」或「{year}」的工作表")
    return [sheet for sheet in sheets if sheet.get("name") == name]


def parse_sheet(sheet: dict, year: int) -> tuple[list[dict], dict[str, int]]:
    """解析当年工作表的快照内容，返回 ``(记录列表, 统计信息)``。

    统计信息：``rows`` 读入条数、``skipped`` 整行为空跳过条数、
    ``unparsed_time`` 填写时间无法识别条数。缺少必须有列时抛 ``bad_request``。
    """
    rows = sheet.get("rows") or []
    header_row, columns = _header_columns(rows)
    if header_row is None:
        raise bad_request("在线表格缺少列：" + "、".join(FIELD_LABELS[f] for f in REQUIRED_FIELDS))
    records: list[dict] = []
    stats = {"rows": 0, "skipped": 0, "unparsed_time": 0}

    def value_of(cells: list[Any], field: str) -> Any:
        index = columns.get(field)
        if index is None or index >= len(cells):
            return None
        raw = cell_value(cells[index])
        return str(raw).strip() if isinstance(raw, str) else raw

    for entry in rows:
        row_no = entry.get("row")
        cells = entry.get("cells") or []
        if row_no is None or row_no <= header_row:
            continue
        values = {field: value_of(cells, field) for field, _aliases, _required in FIELD_ALIASES}
        if all(v in (None, "") for v in values.values()):
            stats["skipped"] += 1
            continue
        filled_at, filled_raw = parse_fill_time(values["filled_at"], year)
        if filled_at is None and values["filled_at"] not in (None, ""):
            stats["unparsed_time"] += 1
        source_text = values["source_text"]
        records.append({
            "year": year,
            "customer_name": str(values["customer_name"] or "")[:100],
            "source_text": str(source_text or "")[:200],
            "source_prefix": channel_prefix(source_text)[:60],
            "project_name": str(values["project_name"] or "")[:100],
            "problem_type": str(values["problem_type"] or "")[:60],
            "filled_at": filled_at,
            "filled_raw": filled_raw,
            "description": str(values["description"] or ""),
            "owner_name": str(values["owner_name"] or "")[:60],
            "progress": str(values["progress"] or "")[:30],
            "resolved": str(values["progress"] or "").strip() == "已解决",
            "sheet_name": str(sheet.get("name") or "")[:40],
            "source_row": int(row_no),
        })
        stats["rows"] += 1
    return records, stats


def _get_source(db: Session) -> CsConsultSource:
    row = db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == SOURCE_KEY))
    if row is None:
        row = CsConsultSource(source_key=SOURCE_KEY, config=default_config(), summary={})
        db.add(row)
        db.flush()
    return row


def refresh(db: Session, force: bool = False, actor_id: int | None = None) -> dict[str, Any]:
    """执行完整同步。出错时保留旧数据、记录错误原因并向上抛出（定时任务据此记失败）。"""
    checked_at = utcnow()
    _get_source(db)
    db.commit()  # 先落库来源行（首次同步自动写入固定链接），失败路径才有行可记录错误原因
    try:
        return _refresh(db, checked_at, force, actor_id)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        latest = db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == SOURCE_KEY))
        if latest is not None and (latest.checked_at is None or latest.checked_at <= checked_at):
            latest.checked_at = checked_at
            latest.last_error = getattr(exc, "message", None) or str(exc)
            db.commit()
        raise


def _refresh(db: Session, checked_at: datetime, force: bool, actor_id: int | None) -> dict[str, Any]:
    row = _get_source(db)
    config = row.config if isinstance(row.config, dict) else {}
    if not config.get("enabled", True) or not config.get("docid"):
        return {"rows": 0, "changed": False, "skipped": True, "message": "未配置或已停用，本次未同步"}
    workbook_sync.lock(db, SOURCE_KEY)
    binding = wecom_authorization.global_binding(db)
    if not binding["reader_id"] or not binding["binding_id"]:
        raise bad_request("请先在经营业绩页绑定企业微信读取账号")
    # 与催收任务卡同款读取（arrears_only）：解析只读单元格缓存值、不解释合并单元格，因此
    # 跳过 sheet.merge.get（企微对无合并区的子表不返回 merges 字段，会误报"信息不完整"），
    # 并获得 42901 限流自动重试。
    cfg = {"reader_id": binding["reader_id"], "binding_id": binding["binding_id"],
           "format": "workbook", "docid": config["docid"], "arrears_only": True}
    year = today().year
    previous = row.revision if not force and row.data_year == year else None
    revision, sheets = fetch_workbook(
        cfg, previous, select_sheets=lambda tabs: _year_sheets(tabs, year), select_columns=_consult_columns,
        max_sheets=1, max_rows=MAX_CONSULT_ROWS, max_cells=MAX_CONSULT_CELLS,
    )
    changed = sheets is not None
    if changed:
        snapshot_sheet, = sheets
        sheet_name = snapshot_sheet["name"]
        records, stats = parse_sheet(snapshot_sheet, year)
        # 整体替换当年数据：先删当年的旧记录再写入新记录，往年数据不动；失败时一起回滚
        db.execute(delete(CsConsultRecord).where(CsConsultRecord.year == year))
        if records:
            db.execute(insert(CsConsultRecord), records)
        row.revision = revision
        row.sheet_name = sheet_name
        row.data_year = year
        row.summary = stats
        row.synced_at = checked_at
    row.checked_at = checked_at
    row.last_error = None
    log_op(db, actor_id, "cs_workbook.sync", "cs_consult_source", SOURCE_KEY,
           after={"changed": changed, "revision": row.revision, "sheet": row.sheet_name,
                  "rows": (row.summary or {}).get("rows")})
    db.commit()
    result: dict[str, Any] = {
        "changed": changed,
        "rows": (row.summary or {}).get("rows", 0),
        "year": row.data_year,
        "sheet_name": row.sheet_name,
        "message": f"客服咨询记录已更新（{row.sheet_name}，{(row.summary or {}).get('rows', 0)} 条）" if changed else "在线表格没有变化",
    }
    # 每月结束后第一次同步：固化上个月的客服绩效结果
    from app.services import cs_consult_service
    result["settle"] = cs_consult_service.settle_last_month(db)
    return result


def status(db: Session) -> dict[str, Any]:
    """返回数据来源配置与同步状态，供 C1 页面显示「数据更新于 …」和错误提示。"""
    row = db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == SOURCE_KEY))
    if row is None:
        return {"configured": False, "config": default_config(), "summary": {}}
    config = row.config if isinstance(row.config, dict) else {}
    return {
        "configured": True,
        "config": {"url": config.get("url"), "docid": config.get("docid"), "enabled": config.get("enabled", True)},
        "revision": row.revision,
        "sheet_name": row.sheet_name,
        "data_year": row.data_year,
        "summary": row.summary or {},
        "checked_at": row.checked_at,
        "synced_at": row.synced_at,
        "last_error": row.last_error,
    }


def configure(db: Session, new_config: dict[str, Any], actor_id: int | None = None) -> dict[str, Any]:
    """保存数据来源配置（仅系统管理员）。链接格式非法或不是在线表格时抛参数错误。"""
    normalized, fmt, docid = normalize_source_url(str(new_config.get("url") or ""))
    if fmt != "workbook":
        raise bad_request("请填写企业微信在线表格的链接（doc.weixin.qq.com/sheet/…）")
    row = _get_source(db)
    before = snapshot(row, ["config"])
    row.config = {"url": normalized, "docid": docid, "enabled": bool(new_config.get("enabled", True))}
    row.revision = None  # 链接可能已变更，清空版本号让下一次同步全量重读
    row.sheet_name = None
    row.data_year = None
    log_op(db, actor_id, "cs_workbook.configure", "cs_consult_source", SOURCE_KEY,
           before=before, after=snapshot(row, ["config"]))
    db.commit()
    return status(db)
