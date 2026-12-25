"""企业微信个人数据同步：把已绑定账号的待办、日程拉取成本地快照。

企业微信对个人数据没有服务端推送，只能由本人授权后由服务端主动拉取，
因此使用增量同步：绑定后立即同步一次，之后每 2 小时刷新，
用户打开页面时也可以点「立即同步」。数据按账号隔离，只有本人能读。
"""
import json
import time
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.response import BizError
from app.core.timeutil import TZ, now
from app.models import SysUser, SysWecomItem
from app.services import wecom_cli_service as cli
from app.services.xiaoju_tools import private_write

SERVICES = {"todo": "待办", "calendar": "日程"}
PULLERS: dict[str, object] = {}


def _stamp_path(user_id: int):
    return settings.storage_dir.parent / "wecom" / "sync" / f"{user_id}.json"


def _read_stamp(user_id: int) -> dict:
    try:
        data = json.loads(_stamp_path(user_id).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _write_stamp(user_id: int, result: dict, binding_id: str) -> None:
    private_write(_stamp_path(user_id), {"at": time.time(), "result": result, "binding_id": binding_id})


def _active_binding(user_id, info=None):
    info = info or cli.status(user_id)
    if not info.get("available") or not info.get("identity_verified"):
        return None
    doc = cli.binding(user_id)
    return doc["binding_id"] if doc and doc.get("user_id") == user_id else None


def _current_items(user_id, binding_id):
    if not binding_id:
        return False
    return (SysWecomItem.user_id == user_id) & (SysWecomItem.payload["_binding_id"].as_string() == binding_id)


def puller(name):
    def deco(fn):
        PULLERS[name] = fn
        return fn
    return deco


def _parse(value) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=TZ)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=TZ)


def _moment(value) -> datetime | None:
    """兼容企业微信的多种时间表示：字符串、{"time": ...}、秒/毫秒时间戳。"""
    if isinstance(value, (int, float)):
        stamp = float(value)
        return datetime.fromtimestamp(stamp / 1000 if stamp > 1e11 else stamp, TZ)
    if isinstance(value, str):
        return _parse(value)
    if isinstance(value, dict):
        for key in ("time", "datetime", "date", "timestamp", "value", "s_timestamp"):
            if key in value:
                parsed = _moment(value[key])
                if parsed:
                    return parsed
    return None


def _source_rows(data, field, identifier):
    rows = data.get(field) if isinstance(data, dict) else None
    if (not isinstance(rows, list) or data.get("truncated") or
            any(not isinstance(row, dict) or not isinstance(row.get(identifier), (int, str))
                or isinstance(row[identifier], bool) or not str(row[identifier]).strip() for row in rows)):
        raise BizError(50201, "企业微信返回的资料格式不完整，已保留此前的同步记录")
    return rows


@puller("todo")
def _todos(user_id: int, binding_id) -> list[dict]:
    body, items, seen = {}, [], set()
    for _ in range(50):
        data = cli._run(user_id, ["todo", "list", "--json", json.dumps(body, ensure_ascii=False)], binding_id=binding_id)
        for item in _source_rows(data, "items", "todo_id"):
            items.append({"external_id": str(item.get("todo_id") or ""), "title": item.get("title") or "未命名待办",
                          "summary": item.get("description"), "status": item.get("status") or item.get("user_status"),
                          "starts_at": None, "ends_at": _moment(item.get("deadline")), "link": None, "payload": item})
        cursor = data.get("next_cursor")
        if data.get("has_more") in (False, 0, "0", "false", None) and not cursor:
            return items
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise BizError(50201, "企业微信待办未返回完整分页，已保留此前的同步记录")
        seen.add(cursor)
        body["cursor"] = cursor
    raise BizError(50201, "企业微信待办读取达到分页上限，已保留此前的同步记录")


@puller("calendar")
def _schedules(user_id: int, binding_id) -> list[dict]:
    begin = (now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    end = (now() + timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    data = cli._run(user_id, ["calendar", "schedules", "list", "--json",
                              json.dumps({"begin_time": begin, "end_time": end}, ensure_ascii=False)], binding_id=binding_id)
    items = []
    records = _source_rows(data, "schedule_list", "schedule_id")
    if data.get("has_more") or data.get("next_cursor"):
        raise BizError(50201, "日程列表尚未读取完整，已保留上次同步的日程")
    for item in records:
        meeting = item.get("meeting") if isinstance(item.get("meeting"), dict) else {}
        items.append({"external_id": str(item.get("schedule_id") or ""), "title": item.get("subject") or "未命名日程",
                      "summary": item.get("description") or item.get("location"), "status": "scheduled",
                      "starts_at": _parse(item.get("begin_time")), "ends_at": _parse(item.get("end_time")),
                      "link": meeting.get("join_url") or meeting.get("url"), "payload": item})
    return items


def sync_user(db: Session, user_id: int) -> dict:
    info = cli.status(user_id)
    binding_id = _active_binding(user_id, info)
    if not binding_id:
        return {"skipped": True, "message": info.get("message"), "binding_state": info.get("binding_state")}
    result: dict = {}
    for service, pull in PULLERS.items():
        try:
            items = pull(user_id, binding_id)
        except BizError as error:
            if isinstance(error.data, dict) and error.data.get("binding_state") in ("expired", "identity_mismatch", "identity_unverified", "unbound"):
                db.rollback()
                raise
            result[service] = {"error": error.message}
            continue
        rows = {row.external_id: row for row in db.scalars(
            select(SysWecomItem).where(SysWecomItem.user_id == user_id, SysWecomItem.service == service))}
        created = updated = 0
        seen = set()
        for item in {row["external_id"]: row for row in items}.values():
            if not item["external_id"]:
                continue
            seen.add(item["external_id"])
            row = rows.get(item["external_id"])
            if row is None:
                row = SysWecomItem(user_id=user_id, service=service, external_id=item["external_id"])
                db.add(row)
                created += 1
            elif (row.payload or {}).get("_binding_id") != binding_id:
                # 外部编号在不同授权里可以重复。不能用更新计数透露旧授权曾见过哪些资料。
                created += 1
            else:
                updated += 1
            row.title, row.summary, row.status = item["title"][:200], (item["summary"] or None), item["status"]
            row.starts_at, row.ends_at, row.link = item["starts_at"], item["ends_at"], item["link"]
            row.payload, row.synced_at = {**item["payload"], "_binding_id": binding_id}, now()
        if service == "todo":
            # 待办返回的是全量列表：本次没有返回的，标记为已移除，不做物理删除。
            for ident, row in rows.items():
                if ident not in seen and row.status != "removed" and (row.payload or {}).get("_binding_id") == binding_id:
                    row.status, row.synced_at = "removed", now()
        result[service] = {"items": len(seen), "created": created, "updated": updated}
    with cli.connection_lock(user_id, shared=True):
        if _active_binding(user_id) != binding_id:
            db.rollback()
            raise BizError(40901, "企业微信连接已变化，本次同步已停止。")
        db.commit()
        _write_stamp(user_id, result, binding_id)
    return result


def sync_outcome(result):
    if result.get("skipped"):
        return "skipped"
    done = sum("items" in result.get(key, {}) for key in SERVICES)
    return "success" if done == len(SERVICES) else "partial" if done else "failed"


def sync_all(db: Session) -> dict:
    users = db.scalars(select(SysUser.id).where(SysUser.status == 1, SysUser.is_deleted.is_(False),
                                                SysUser.workbench_enabled.is_(True))).all()
    synced = rows = partial = 0
    errors = []
    for user_id in users:
        try:
            if not cli.binding(user_id):
                continue
            result = sync_user(db, user_id)
            if result.get("skipped"):
                continue
        except Exception as error:  # noqa: BLE001 单个账号失败不影响其他人
            db.rollback()
            errors.append({"user_id": user_id, "error": "读取异常，请由本人检查连接后重试"})
            continue
        outcome = sync_outcome(result)
        if outcome == "failed":
            errors.append({"user_id": user_id, "error": "待办和日程均未同步成功"})
            continue
        partial += int(outcome == "partial")
        synced += 1
        rows += sum(item.get("items", 0) for item in result.values() if isinstance(item, dict))
    if not synced:
        status = "failed" if errors else "skipped"
    else:
        status = "partial" if partial or errors else "success"
    message = (f"{synced - partial} 个账号完成同步，{partial} 个部分完成，{len(errors)} 个失败，共读取 {rows} 条资料"
               if synced or errors else "暂无可同步的已核验绑定账号")
    return {"status": status, "rows": rows, "message": message, "users": synced, "errors": errors[:5]}


def status(db: Session, user_id: int) -> dict:
    info = cli.status(user_id)
    binding_id = _active_binding(user_id, info)
    current = _current_items(user_id, binding_id)
    counts = dict(db.execute(select(SysWecomItem.service, func.count()).where(
        current, SysWecomItem.status != "removed").group_by(SysWecomItem.service)).all())
    last = db.scalar(select(func.max(SysWecomItem.synced_at)).where(current))
    stamp = _read_stamp(user_id)
    # 读取期间发生撤销或换绑时，不能把旧快照统计展示为当前连接的信息。
    if binding_id and _active_binding(user_id) != binding_id:
        counts, last, binding_id = {}, None, None
        info = cli.status(user_id)
    if not binding_id or stamp.get("binding_id") != binding_id:
        stamp = {}
    stamped = datetime.fromtimestamp(stamp["at"], TZ) if isinstance(stamp.get("at"), (int, float)) else None
    checks = stamp.get("result") or {}
    def outcome(key):
        value = checks.get(key)
        if not isinstance(value, dict):
            return "unknown"
        if "error" in value:
            return "failed"
        return "ok" if isinstance(value.get("items"), int) else "unknown"

    success = stamped if any(outcome(key) == "ok" for key in SERVICES) else None
    last_sync = max([value for value in (last, success) if value], default=None)
    return {"bound": bool(binding_id), "available": bool(binding_id),
            "identity_verified": bool(binding_id), "binding_state": info.get("binding_state"),
            "message": info.get("message"), "last_sync_at": last_sync, "last_attempt_at": stamped,
            "counts": [{"service": key, "name": SERVICES[key], "items": counts.get(key, 0),
                        "last_result": outcome(key)} for key in SERVICES],
            "note": "绑定后立即同步，此后每 2 小时增量刷新"}


def items(db: Session, user_id: int, service: str = "", limit: int = 50) -> list[dict]:
    binding_id = _active_binding(user_id)
    if not binding_id:
        return []
    query = select(SysWecomItem).where(_current_items(user_id, binding_id), SysWecomItem.status != "removed")
    if service:
        query = query.where(SysWecomItem.service == service)
    rows = db.scalars(query.order_by(SysWecomItem.starts_at.desc().nullslast(),
                                     SysWecomItem.synced_at.desc()).limit(min(limit, 100))).all()
    if _active_binding(user_id) != binding_id:
        return []
    return [{"id": row.id, "service": row.service, "title": row.title, "summary": row.summary,
             "status": row.status, "starts_at": row.starts_at, "ends_at": row.ends_at,
             "link": row.link, "synced_at": row.synced_at} for row in rows]
