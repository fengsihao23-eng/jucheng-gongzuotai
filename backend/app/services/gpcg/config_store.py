"""阳江政府采购日报配置与受限凭证存储。

- 选人推送名单与开关存于 sys_dict（dict_type="notify_rule", dict_key="yangjiang_gpcg_daily"）
- 群机器人 Webhook 密钥存于持久化服务器文件 {STORAGE_DIR}/gpcg/webhooks.json（0600），
  绝不入 Git、不入数据库、不入操作审计明文。
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.response import bad_request
from app.models import SysDict, SysUser

DICT_TYPE = "notify_rule"
DICT_KEY = "yangjiang_gpcg_daily"

DEFAULT_LLM_MODEL = "deepseek-v4.1-flash-1214"

# 图三确认的「聚成工作台」默认选人推送名单（8 人）
DEFAULT_RECIPIENT_USERIDS: tuple[str, ...] = (
    "ZhangYuQi",
    "ChenTingWei",
    "HuangJianHeng",
    "SZGLY",
    "ken",
    "mr.liang",
    "ZhangZhenTao",
    "ZhuDanDan",
)
DEFAULT_RECIPIENT_NAMES: tuple[str, ...] = (
    "张宇琦",
    "陈庭威",
    "黄建衡",
    "聚成数智管理员",
    "梁道灿",
    "梁华健",
    "张振涛",
    "朱丹丹",
)


@dataclass
class WebhookGroup:
    id: str
    name: str
    key: str
    enabled: bool = True


@dataclass
class GpcgRuntimeConfig:
    group_enabled: bool = True
    workbench_enabled: bool = True
    push_excel: bool = True
    llm_model: str = DEFAULT_LLM_MODEL
    recipient_user_ids: list[int] | None = None
    recipient_wecom_userids: list[str] = field(default_factory=lambda: list(DEFAULT_RECIPIENT_USERIDS))
    groups: list[WebhookGroup] = field(default_factory=list)


def data_root() -> Path:
    root = Path(settings.storage_dir) / "gpcg"
    root.mkdir(parents=True, exist_ok=True)
    return root


def output_dir() -> Path:
    path = data_root() / "data" / "output"
    path.mkdir(parents=True, exist_ok=True)
    return path


def webhooks_path() -> Path:
    return data_root() / "webhooks.json"


def _mask_key(key: str) -> str:
    clean = (key or "").strip()
    if len(clean) <= 4:
        return "已配置" if clean else "未配置"
    return f"尾号 {clean[-4:]}"


def load_webhook_groups() -> list[WebhookGroup]:
    path = webhooks_path()
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("groups") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    out: list[WebhookGroup] = []
    for idx, entry in enumerate(items, start=1):
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key") or "").strip()
        if not key or key.startswith("YOUR_"):
            continue
        gid = str(entry.get("id") or f"group-{idx}").strip() or f"group-{idx}"
        name = str(entry.get("name") or f"企业微信群{idx}").strip()[:60]
        enabled = bool(entry.get("enabled", True))
        out.append(WebhookGroup(id=gid, name=name, key=key, enabled=enabled))
    return out


def save_webhook_groups(groups: list[dict[str, Any]]) -> list[WebhookGroup]:
    """原子保存群机器人 Webhook 列表到 0600 受限文件；保留 id 且 key 留空时沿用原密钥。"""
    root = data_root()
    lock_path = root / ".webhooks.lock"
    existing = {g.id: g for g in load_webhook_groups()}
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(groups, start=1):
        if not isinstance(item, dict):
            raise bad_request("群机器人配置格式无效")
        gid = str(item.get("id") or "").strip()
        name = str(item.get("name") or "").strip()[:60]
        raw_key = str(item.get("key") or "").strip()
        enabled = bool(item.get("enabled", True))
        if gid and gid in existing and not raw_key:
            key = existing[gid].key
        else:
            key = raw_key
        if not key or key.startswith("YOUR_"):
            raise bad_request(f"第 {idx} 个群机器人缺少有效 Webhook key")
        if not gid or gid in seen_ids:
            gid = f"grp-{uuid.uuid4().hex[:8]}"
        seen_ids.add(gid)
        normalized.append({
            "id": gid,
            "name": name or f"企业微信群{idx}",
            "key": key,
            "enabled": enabled,
        })

    with lock_path.open("a", encoding="utf-8") as guard:
        os.chmod(lock_path, 0o600)
        fcntl.flock(guard, fcntl.LOCK_EX)
        fd, tmp = tempfile.mkstemp(prefix=".webhooks-", dir=root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump({"groups": normalized}, fp, ensure_ascii=False, indent=2)
                fp.flush()
                os.fsync(fp.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, webhooks_path())
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    return load_webhook_groups()


def _dict_row(db: Session) -> SysDict | None:
    return db.scalar(select(SysDict).where(SysDict.dict_type == DICT_TYPE, SysDict.dict_key == DICT_KEY))


def load_config(db: Session) -> GpcgRuntimeConfig:
    row = _dict_row(db)
    val = row.dict_value if (row and row.status == 1 and isinstance(row.dict_value, dict)) else {}
    has_user_ids = "recipient_user_ids" in val and isinstance(val.get("recipient_user_ids"), list)
    user_ids = [int(x) for x in val["recipient_user_ids"] if str(x).isdigit()] if has_user_ids else None
    raw_wecom_ids = val.get("recipient_wecom_userids")
    wecom_ids = (
        [str(x).strip() for x in raw_wecom_ids if str(x).strip()]
        if isinstance(raw_wecom_ids, list)
        else list(DEFAULT_RECIPIENT_USERIDS)
    )
    model_name = str(val.get("llm_model") or "").strip() or DEFAULT_LLM_MODEL
    return GpcgRuntimeConfig(
        group_enabled=bool(val.get("group_enabled", True)),
        workbench_enabled=bool(val.get("workbench_enabled", True)),
        push_excel=bool(val.get("push_excel", True)),
        llm_model=model_name,
        recipient_user_ids=user_ids,
        recipient_wecom_userids=wecom_ids,
        groups=load_webhook_groups(),
    )


def _eligible_user_query():
    return select(SysUser).where(
        SysUser.status == 1,
        SysUser.is_deleted.is_(False),
        SysUser.workbench_enabled.is_(True),
    )


def resolve_workbench_recipients(db: Session, cfg: GpcgRuntimeConfig | None = None) -> list[SysUser]:
    """解析「聚成工作台」选人推送目标。未显式保存时默认匹配图三 8 位成员。"""
    cfg = cfg or load_config(db)
    q = _eligible_user_query()
    if cfg.recipient_user_ids is not None:
        if not cfg.recipient_user_ids:
            return []
        users = list(db.scalars(q.where(SysUser.id.in_(cfg.recipient_user_ids))))
        order = {uid: i for i, uid in enumerate(cfg.recipient_user_ids)}
        users.sort(key=lambda u: order.get(u.id, 9999))
        return users

    users = list(db.scalars(q.where(or_(
        SysUser.wecom_userid.in_(cfg.recipient_wecom_userids or list(DEFAULT_RECIPIENT_USERIDS)),
        SysUser.name.in_(list(DEFAULT_RECIPIENT_NAMES)),
    ))))
    order_uid = {w: i for i, w in enumerate(cfg.recipient_wecom_userids or list(DEFAULT_RECIPIENT_USERIDS))}
    order_name = {n: i for i, n in enumerate(DEFAULT_RECIPIENT_NAMES)}
    users.sort(key=lambda u: min(order_uid.get(u.wecom_userid, 9999), order_name.get(u.name, 9999)))
    return users


def list_candidate_users(db: Session) -> list[dict[str, Any]]:
    """返回可选推送的在职员工列表（Live 模式下优先展示已绑定公司通讯录的成员）。"""
    rows = list(db.scalars(_eligible_user_query().order_by(SysUser.department_id, SysUser.id)))
    live = settings.source_mode("wecom") == "live"
    out = []
    for u in rows:
        marker = (u.preferences or {}).get("company_directory")
        in_dir = isinstance(marker, dict) and bool(marker.get("corp_id"))
        if live and not in_dir:
            continue
        out.append({
            "id": u.id,
            "name": u.name,
            "userid": u.wecom_userid,
            "dept_name": u.department.name if u.department else None,
            "position": u.position,
        })
    return out


def public_config(db: Session) -> dict[str, Any]:
    """返回给管理后台的脱敏配置视图。"""
    cfg = load_config(db)
    recipients = resolve_workbench_recipients(db, cfg)
    return {
        "group_enabled": cfg.group_enabled,
        "workbench_enabled": cfg.workbench_enabled,
        "push_excel": cfg.push_excel,
        "llm_model": cfg.llm_model,
        "recipient_user_ids": [u.id for u in recipients],
        "recipients": [
            {"id": u.id, "name": u.name, "userid": u.wecom_userid,
             "dept_name": u.department.name if u.department else None}
            for u in recipients
        ],
        "groups": [
            {"id": g.id, "name": g.name, "enabled": g.enabled, "key_hint": _mask_key(g.key)}
            for g in cfg.groups
        ],
        "candidates": list_candidate_users(db),
        "data_dir": str(data_root()),
    }


def update_config(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """保存阳江政采推送配置（选人名单 + 开关 + 推理模型 + 可选群机器人列表）。"""
    current = load_config(db)
    group_enabled = bool(payload.get("group_enabled", current.group_enabled))
    workbench_enabled = bool(payload.get("workbench_enabled", current.workbench_enabled))
    push_excel = bool(payload.get("push_excel", current.push_excel))
    llm_model = str(payload.get("llm_model") or current.llm_model or DEFAULT_LLM_MODEL).strip()[:80]

    if "recipient_user_ids" in payload and payload["recipient_user_ids"] is not None:
        raw_ids = payload["recipient_user_ids"]
        if not isinstance(raw_ids, list):
            raise bad_request("recipient_user_ids 必须是用户 ID 列表")
        dedup_ids: list[int] = []
        for x in raw_ids:
            try:
                uid = int(x)
            except (TypeError, ValueError) as exc:
                raise bad_request("包含无效的用户 ID") from exc
            if uid not in dedup_ids:
                dedup_ids.append(uid)
        found = {u.id: u for u in db.scalars(_eligible_user_query().where(SysUser.id.in_(dedup_ids)))} if dedup_ids else {}
        missing = [uid for uid in dedup_ids if uid not in found]
        if missing:
            raise bad_request(f"所选成员不可用或已停用：{missing[:5]}")
        recipient_user_ids = dedup_ids
        recipient_wecom_userids = [found[uid].wecom_userid for uid in dedup_ids]
    else:
        resolved = resolve_workbench_recipients(db, current)
        recipient_user_ids = [u.id for u in resolved]
        recipient_wecom_userids = [u.wecom_userid for u in resolved]

    if "groups" in payload and payload["groups"] is not None:
        if not isinstance(payload["groups"], list):
            raise bad_request("groups 必须是列表")
        save_webhook_groups(payload["groups"])

    dict_val = {
        "group_enabled": group_enabled,
        "workbench_enabled": workbench_enabled,
        "push_excel": push_excel,
        "llm_model": llm_model,
        "recipient_user_ids": recipient_user_ids,
        "recipient_wecom_userids": recipient_wecom_userids,
    }
    row = _dict_row(db)
    if row is None:
        row = SysDict(dict_type=DICT_TYPE, dict_key=DICT_KEY, remark="阳江政府采购日报选人推送配置")
        db.add(row)
    row.dict_value = dict_val
    row.status = 1
    db.flush()
    return public_config(db)
