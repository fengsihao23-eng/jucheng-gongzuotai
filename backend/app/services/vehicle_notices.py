"""车辆到期预警。页面、扫描和投递均以当前车辆档案为准，不读取审批单。"""
from datetime import date
from hashlib import sha256

from sqlalchemy import func, or_, select, text

from app.core.deps import build_principal
from app.core.timeutil import today
from app.models import HrVehicle, SysNotify, SysUser

NOTICE = "hr_vehicle_alert"
REF = "hr_vehicle"
_DATES = (("insurance", "保险"), ("inspection", "年检"), ("service", "保养日期"))


def alerts(vehicle, on: date | None = None) -> list[dict]:
    """正数表示剩余天数/公里，零表示到期或达到保养里程，负数表示逾期。"""
    if not vehicle.active:
        return []
    day = on or today()
    days = vehicle.remind_days if vehicle.remind_days is not None else 30
    km = vehicle.remind_km if vehicle.remind_km is not None else 500
    rows = []
    for kind, label in _DATES:
        due = getattr(vehicle, kind + "_due")
        if due is None:
            continue
        remaining = (due - day).days
        if remaining > days:
            continue
        state = "upcoming" if remaining > 0 else "today" if remaining == 0 else "overdue"
        status = (f"剩余 {remaining} 天" if remaining > 0 else
                  "今天到期" if remaining == 0 else f"已逾期 {-remaining} 天")
        rows.append({"kind": kind, "label": label, "due_on": due, "due_km": None, "remaining": remaining,
                     "unit": "天", "state": state, "message": f"{label} {due}，{status}"})
    target = vehicle.next_service_km
    if target is not None and vehicle.odometer is not None:
        remaining = target - vehicle.odometer
        if remaining <= km:
            state = "upcoming" if remaining > 0 else "today" if remaining == 0 else "overdue"
            status = (f"还差 {remaining:,} 公里" if remaining > 0 else
                      "已达到保养里程" if remaining == 0 else f"已超过 {-remaining:,} 公里")
            rows.append({"kind": "service_km", "label": "保养里程", "due_on": None, "due_km": target,
                         "remaining": remaining, "unit": "公里", "state": state,
                         "message": f"保养里程 {target:,} 公里，{status}"})
    return rows


def _reference(v, item):
    # 同一责任人、车辆、事项和计划节点只提醒两次。到期与逾期共用一次，普通里程更新不会重新触发。
    phase = "soon" if item["state"] == "upcoming" else "due"
    target = item["due_on"] if item["due_on"] is not None else item["due_km"]
    digest = sha256(f"{v.plate}|{target}".encode()).hexdigest()[:24]
    return f"{v.id}:{item['kind']}:{phase}:{digest}"


def _message(v, item):
    # 可能隔日重试，只写绝对日期和里程，避免剩余时间过期。
    soon = item["state"] == "upcoming"
    if item["kind"] == "service_km":
        title = "车辆即将达到保养里程" if soon else "车辆已达到保养里程"
        content = f"{v.plate} 的保养里程为 {item['due_km']:,} 公里，请安排保养。"
    else:
        label = item["label"].removesuffix("日期")
        title = f"车辆{label}{'即将到期' if soon else '已到期'}"
        action = {"保险": "安排续保", "年检": "安排年检", "保养": "安排保养"}[label]
        content = f"{v.plate} 的{label}到期日为 {item['due_on']}，请及时{action}。"
    return title, content, f"/hr?tab=vehicles&vehicle={v.id}"


def _authorized(db, person, vehicle):
    from app.services.vehicle_service import can_view

    return bool(person and person.id == vehicle.keeper_id and person.status == 1 and not person.is_deleted
                and person.workbench_enabled and can_view(db, build_principal(person), vehicle))


def scan(db, *, notify=True):
    """只落库，调用方提交后投递。事务锁覆盖查重与入队，在多进程扫描时串行复核。"""
    from app.services import notify_service

    if notify and db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('hr_vehicle_alert_scan'))"))
    db.flush()
    day = today()
    query = select(HrVehicle).where(HrVehicle.active.is_(True)).order_by(HrVehicle.id)
    candidates = [(v, alerts(v, day)) for v in db.scalars(query.execution_options(populate_existing=True))]
    hits = sum(len(items) for _, items in candidates)
    queued, recipients, pending = 0, set(), []
    if notify and hits:
        keepers = {v.keeper_id for v, items in candidates if items and v.keeper_id}
        users = {u.id: u for u in db.scalars(select(SysUser).where(SysUser.id.in_(keepers))
                                              .execution_options(populate_existing=True))}
        known = set(db.execute(select(SysNotify.user_id, SysNotify.ref_id).where(
            SysNotify.user_id.in_(keepers), SysNotify.msg_type == NOTICE, SysNotify.ref_type == REF,
            SysNotify.channel == "inapp").execution_options(include_removed_records=True)))
        for v, items in candidates:
            person = users.get(v.keeper_id)
            if not items or not _authorized(db, person, v):
                continue
            for item in items:
                ref = _reference(v, item)
                if (person.id, ref) in known:
                    continue
                title, content, link = _message(v, item)
                rows = notify_service.send(db, [person], NOTICE, title, content, link=link, ref_type=REF,
                                           ref_id=ref, defer=True, md=False)
                if rows:
                    queued += 1
                    recipients.add(person.id)
                    pending.extend(row.id for row in rows if row.channel == "wecom_app")
    return {"hits": hits, "queued": queued, "recipients": len(recipients), "pending_ids": pending}


def eligible(db, notice):
    """每次发送和重试重新验证当前责任人、访问权限、计划日期、保养里程与提醒阶段。"""
    if notice.ref_type != REF or notice.msg_type != NOTICE:
        return False
    key = (notice.ref_id or "").partition(":")[0]
    if not (key.isascii() and key.isdecimal() and len(key) <= 19 and 0 < int(key) < 2**63):
        return False
    v = db.scalar(select(HrVehicle).where(HrVehicle.id == int(key), HrVehicle.active.is_(True),
                                          HrVehicle.keeper_id == notice.user_id)
                  .with_for_update(read=True).execution_options(populate_existing=True))
    if not v or not _authorized(db, db.get(SysUser, notice.user_id, populate_existing=True), v):
        return False
    item = next((a for a in alerts(v) if _reference(v, a) == notice.ref_id), None)
    if item is None or _message(v, item) != (notice.title, notice.content, notice.link):
        return False
    if notice.id is None:
        return True
    # 兼容历史重复队列。同一批次中，只有第一条可以尝试重投。
    duplicate = select(SysNotify.id).where(
        SysNotify.user_id == notice.user_id, SysNotify.channel == "wecom_app", SysNotify.ref_type == REF,
        SysNotify.msg_type == NOTICE, SysNotify.ref_id == notice.ref_id, SysNotify.id != notice.id,
        or_(SysNotify.send_status == 1, SysNotify.id < notice.id)).execution_options(include_removed_records=True)
    return db.scalar(duplicate.limit(1)) is None


def visible_ids(db, p):
    """铃铛列表分页、未读数与已读操作统一过滤，过期提醒不再出现。"""
    if not p.has_section("hr", "vehicles") or p.user.status != 1 or p.user.is_deleted:
        return set()
    from app.services.vehicle_service import visible

    query = visible(db, p).where(HrVehicle.keeper_id == p.id, HrVehicle.active.is_(True))
    day = today()
    refs = {_reference(v, item) for v in db.scalars(query) for item in alerts(v, day)}
    if not refs:
        return set()
    newest = select(func.max(SysNotify.id)).where(
        SysNotify.msg_type == NOTICE, SysNotify.ref_type == REF, SysNotify.channel == "inapp",
        SysNotify.user_id == p.id, SysNotify.ref_id.in_(refs)
    ).group_by(SysNotify.ref_id).execution_options(include_removed_records=True)
    return set(db.scalars(newest))
