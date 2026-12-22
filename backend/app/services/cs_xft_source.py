"""校付通咨询同步服务：按固定链接读取企业微信共享盘共享 Excel 文件的「当年」工作表。

读取方式与日常咨询记录（``cs_consult_source``）完全相同：给定在线表格链接，
按链接直接读取（``contract_workbook_source.fetch_workbook`` / ``cell_value``），
不走关键词搜索；读取授权借用 ``wecom_authorization.global_binding``；
解析工具（时间识别 ``parse_fill_time``、找当年工作表 ``pick_sheet``、标题归一）
直接复用 ``cs_consult_source`` 的同一套代码。差异只在表格的列：校付通是
12 列（投诉类型 / 客户账号 / 订单金额 / 问题类型 / 问题描述 / 投诉人联系方式 /
投诉次数 / 是否升级投诉 / 创建时间 / 最近处理时间 / 渠道来源 / 处理状态）。

同步流程（PRD 4.2 数据来源）：
1. 读取 ``cs_consult_source`` 表里 ``source_key=cs_xft_workbook`` 的配置行；
   还没有配置时自动建行（链接为空，等系统管理员通过接口配置）；
2. 加锁并取得企业微信读取授权；
3. 按链接读取共享 Excel（版本号没变时返回「没有变化」）；
4. 找到名字为当年的工作表（优先「2026年」，其次「2026」）；
5. 按列标题找到 12 列（不依赖列顺序），逐行解析；
6. 整体替换系统里当年的记录（同一事务，往年数据不动）；
7. 记录同步结果并写操作日志。

任何一步出错：撤销本次全部数据库改动，保留上一次同步成功的数据，
把出错原因写进来源行的 ``last_error``，页面据此提示。
"""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.audit import log_op, snapshot
from app.core.response import BizError, bad_request
from app.core.timeutil import today, utcnow
from app.models import CsConsultSource, CsXftConsult
from app.services import contract_workbook_sync as workbook_sync
from app.services import wecom_authorization
from app.services.arrears_tasks import normalize_source_url
from app.services.contract_workbook_source import cell_value, fetch_workbook
from app.services.cs_consult_source import DASHES, _norm_header, parse_fill_time, pick_sheet

SOURCE_KEY = "cs_xft_workbook"
# 校付通的共享 Excel 文件没有固定链接（由系统管理员通过 PUT /xft/source 配置）；
# 每年一个工作表，工作表命名与咨询记录相同（「2026年」或「2026」）。

# 列标题别名表（按顺序尝试，不依赖列的先后顺序）。创建时间、问题描述为必须有列。
FIELD_ALIASES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("complaint_type", ("投诉类型", "投诉类别"), False),
    ("customer_account", ("客户账号", "账号", "客户号"), False),
    ("order_amount", ("订单金额", "金额", "订单额"), False),
    ("problem_type", ("问题类型", "类型", "问题类别"), False),
    ("description", ("问题描述", "问题内容", "描述", "问题"), True),
    ("contact", ("投诉人联系方式", "联系方式", "联系电话", "电话"), False),
    ("complaint_count", ("投诉次数", "次数"), False),
    ("escalated", ("是否升级投诉", "是否升级", "升级投诉"), False),
    ("created_on", ("创建时间", "登记时间", "时间", "日期"), True),
    ("handled_on", ("最近处理时间", "处理时间"), False),
    ("channel", ("渠道来源", "渠道", "来源"), False),
    ("status", ("处理状态", "状态"), False),
)
REQUIRED_FIELDS: tuple[str, ...] = ("created_on", "description")
FIELD_LABELS: dict[str, str] = {
    "complaint_type": "投诉类型", "customer_account": "客户账号", "order_amount": "订单金额",
    "problem_type": "问题类型", "description": "问题描述", "contact": "投诉人联系方式",
    "complaint_count": "投诉次数", "escalated": "是否升级投诉", "created_on": "创建时间",
    "handled_on": "最近处理时间", "channel": "渠道来源", "status": "处理状态",
}


def _default_config() -> dict[str, Any]:
    return {"url": "", "docid": "", "enabled": True}


def _parse_amount(raw: Any) -> Decimal | None:
    """订单金额：数字 / 文字（可带 ¥、￥、千分位逗号、空格）→ Decimal；无法识别返回 None。"""
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return Decimal(str(raw))
    text = str(raw).strip()
    for ch in ("¥", "￥", ",", "，", " "):
        text = text.replace(ch, "")
    if not text or text in DASHES:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _parse_count(raw: Any) -> int:
    """投诉次数：整数 / 文字（取第一段连续数字，如「3次」→ 3）；无法识别返回 0。"""
    if raw is None or raw == "":
        return 0
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    text = str(raw).strip()
    try:
        return int(float(text))
    except ValueError:
        matched = re.search(r"\d+", text)
        return int(matched.group()) if matched else 0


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


def parse_sheet(sheet: dict, year: int) -> tuple[list[dict], dict[str, int]]:
    """解析当年工作表的快照内容，返回 ``(记录列表, 统计信息)``。

    统计信息：``rows`` 读入条数、``skipped`` 整行为空跳过条数、
    ``unparsed_time`` 创建时间无法识别条数。缺少必须有列时抛 ``bad_request``。
    """
    rows = sheet.get("rows") or []
    header_row, columns = None, None
    for entry in rows[:10]:
        matched = _match_columns(entry.get("cells") or [])
        if all(field in matched for field in REQUIRED_FIELDS):
            header_row, columns = entry.get("row"), matched
            break
    if header_row is None:
        raise bad_request("共享 Excel 缺少列：" + "、".join(FIELD_LABELS[f] for f in REQUIRED_FIELDS))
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
        created_on, created_raw = parse_fill_time(values["created_on"], year)
        if created_on is None and values["created_on"] not in (None, ""):
            stats["unparsed_time"] += 1
        # 最近处理时间只有月日时，年份取创建时间的年份（取不到再取工作表年份）
        handled_year = created_on.year if created_on else year
        handled_on, _handled_raw = parse_fill_time(values["handled_on"], handled_year)
        status_text = str(values["status"] or "").strip()
        records.append({
            "year": year,
            "complaint_type": str(values["complaint_type"] or "")[:40],
            "customer_account": str(values["customer_account"] or "")[:64],
            "order_amount": _parse_amount(values["order_amount"]),
            "problem_type": str(values["problem_type"] or "")[:60],
            "description": str(values["description"] or ""),
            "contact": str(values["contact"] or "")[:40],
            "complaint_count": _parse_count(values["complaint_count"]),
            "escalated": str(values["escalated"] or "")[:10],
            "created_on": created_on,
            "created_raw": created_raw,
            "handled_on": handled_on,
            "channel": str(values["channel"] or "")[:40],
            "status": status_text[:30],
            "resolved": status_text == "已解决",
            "sheet_name": str(sheet.get("name") or "")[:40],
            "source_row": int(row_no),
        })
        stats["rows"] += 1
    return records, stats


def _get_source(db: Session) -> CsConsultSource:
    row = db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == SOURCE_KEY))
    if row is None:
        row = CsConsultSource(source_key=SOURCE_KEY, config=_default_config(), summary={})
        db.add(row)
        db.flush()
    return row


def refresh(db: Session, force: bool = False, actor_id: int | None = None) -> dict[str, Any]:
    """执行完整同步。出错时保留旧数据、记录错误原因并向上抛出（定时任务据此记失败）。"""
    checked_at = utcnow()
    _get_source(db)
    db.commit()  # 先落库来源行，失败路径才有行可记录错误原因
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
    revision, sheets = fetch_workbook(cfg, previous)
    changed = sheets is not None
    if changed:
        sheet_name = pick_sheet([s.get("name") or "" for s in sheets], year)
        if not sheet_name:
            raise BizError(40402, f"共享 Excel 中找不到名为「{year}年」或「{year}」的工作表")
        snapshot_sheet = next(s for s in sheets if (s.get("name") or "") == sheet_name)
        records, stats = parse_sheet(snapshot_sheet, year)
        # 整体替换当年数据：先删当年的旧记录再写入新记录，往年数据不动；失败时一起回滚
        db.execute(delete(CsXftConsult).where(CsXftConsult.year == year))
        for item in records:
            db.add(CsXftConsult(**item))
        row.revision = revision
        row.sheet_name = sheet_name
        row.data_year = year
        row.summary = stats
        row.synced_at = checked_at
    row.checked_at = checked_at
    row.last_error = None
    log_op(db, actor_id, "cs_xft_workbook.sync", "cs_consult_source", SOURCE_KEY,
           after={"changed": changed, "revision": row.revision, "sheet": row.sheet_name,
                  "rows": (row.summary or {}).get("rows")})
    db.commit()
    rows = (row.summary or {}).get("rows", 0)
    return {
        "changed": changed,
        "rows": rows,
        "year": row.data_year,
        "sheet_name": row.sheet_name,
        "message": f"校付通咨询已更新（{row.sheet_name}，{rows} 条）" if changed else "共享 Excel 没有变化",
    }


def status(db: Session) -> dict[str, Any]:
    """返回数据来源配置与同步状态，供 C2 页面显示「数据更新于 …」和错误提示。"""
    row = db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == SOURCE_KEY))
    if row is None:
        return {"configured": False, "config": _default_config(), "summary": {}}
    config = row.config if isinstance(row.config, dict) else {}
    return {
        "configured": bool(config.get("docid")),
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
    """保存数据来源配置（仅系统管理员）。链接格式非法或不是在线表格/共享 Excel 时抛参数错误。"""
    normalized, fmt, docid = normalize_source_url(str(new_config.get("url") or ""))
    if fmt != "workbook":
        raise bad_request("请填写企业微信在线表格（共享 Excel）的链接（doc.weixin.qq.com/sheet/…）")
    row = _get_source(db)
    before = snapshot(row, ["config"])
    row.config = {"url": normalized, "docid": docid, "enabled": bool(new_config.get("enabled", True))}
    row.revision = None  # 链接可能已变更，清空版本号让下一次同步全量重读
    row.sheet_name = None
    row.data_year = None
    log_op(db, actor_id, "cs_xft_workbook.configure", "cs_consult_source", SOURCE_KEY,
           before=before, after=snapshot(row, ["config"]))
    db.commit()
    return status(db)
