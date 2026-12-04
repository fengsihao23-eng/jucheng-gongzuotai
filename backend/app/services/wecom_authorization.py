"""全局企业微信授权来源：只读探测，不返回官方授权链接。

机器人创建者在经营业绩页完成一次授权后全局生效；欠款维护只读取这里的状态，
不再自行解析读取账号、不再保存第二份 ``authorization_*``。

约束：
- 只 SELECT，不 ``db.commit()``、不 ``log_op``、不触发授权、不校验 sheets；
- 复用 ``business_workbook.CONFIG`` + ``dict_service.get()`` + ``select(ContractWorkbook)``，
  不调用 ``business_workbook.configured_source()``（它要求 sheets 非空且会抛错）；
- 返回值明确不包含 ``authorization_url``，官方链接仍只由经营业绩页展示；
- 模块顶层不 import 任何 arrears 模块，避免循环依赖。
"""
from __future__ import annotations

from datetime import timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.data_sync import SYNC_MINUTES
from app.core.timeutil import utcnow
from app.models import ContractWorkbook
from app.services import business_workbook, dict_service
from app.services import wecom_cli_service as cli

STALE_SECONDS = (SYNC_MINUTES + 10) * 60

_EMPTY: dict[str, Any] = {
    "configured": False,
    "source_key": None,
    "reader_id": None,
    "binding_id": None,
    "connection_available": False,
    "authorization_required": False,
    "authorization_label": None,
    "last_error": None,
    "stale": True,
}


def _connection_available(reader_id: Any) -> bool:
    """只判断 binding.json 与凭证文件是否存在；不发起业务调用、不抛「请授权」。"""
    if reader_id is None:
        return False
    try:
        return bool(cli.binding(int(reader_id)))
    except (TypeError, ValueError, OSError):
        return False


def _stale(wb: ContractWorkbook, config: dict[str, Any]) -> bool:
    """只读快照是否过期，口径与经营业绩 ``source_info()`` 一致。"""
    if not config.get("enabled", True) or wb.last_error or wb.checked_at is None:
        return True
    checked = wb.checked_at
    if checked.tzinfo is None:
        checked = checked.replace(tzinfo=timezone.utc)
    return (utcnow() - checked).total_seconds() > STALE_SECONDS


def global_binding(db: Session) -> dict[str, Any]:
    """返回全局唯一来源的只读状态（9 字段，不含 ``authorization_url``）。

    未配置 ``business_workbook/primary`` 或找不到对应行时返回全 None/False 的空状态，
    不抛异常、不造兜底账号、不自造授权文案。
    """
    config = dict_service.get(db, business_workbook.CONFIG, "primary")
    source_key = config.get("source_key") if isinstance(config, dict) else None
    if not source_key:
        return dict(_EMPTY)
    wb = db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == source_key))
    if wb is None:
        return dict(_EMPTY)
    cfg = wb.config if isinstance(wb.config, dict) else {}
    result = dict(_EMPTY)
    result.update(
        configured=True,
        source_key=source_key,
        reader_id=cfg.get("reader_id"),
        binding_id=cfg.get("binding_id"),
        connection_available=_connection_available(cfg.get("reader_id")),
        authorization_required=bool(wb.authorization_required),
        authorization_label=wb.authorization_label,
        last_error=wb.last_error,
        stale=_stale(wb, cfg),
    )
    return result
