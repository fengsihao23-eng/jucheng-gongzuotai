"""Read-only video patrol reports and notifications for the assigned participants."""
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.config import settings
from app.core.deps import Principal, build_principal
from app.core.response import BizError, bad_request, conflict, forbidden, not_found, page_data
from app.core.timeutil import TZ, utcnow
from app.models import HikvisionFeed, HikvisionIncident, HikvisionParticipant, SysNotify, SysUser
from app.services import hikvision_school_scope as school_scope, notify_service
from app.services.technical_orders import can_view_team, lead_userid

LABELS = {"camera": "监控点", "encoder": "编码设备", "unrecorded": "在线未录制"}
DISPLAY_LABELS = {"camera": "监控点", "encoder": "编码设备", "unrecorded": "未录制"}
TARGET_PLATFORM = "阳江市教育局一键报警平台"
INVALID_IPS = frozenset(("", "--", "-", "无", "none", "#n/a"))
DEVICE_SUBTYPE_LABELS = {"camera": "摄像头", "recorder": "录像机", "alarm_box": "报警盒"}
SOURCE_LABELS = {"camera": "视频监控点", "encoder": "录像机设备", "unrecorded": "视频监控点"}
OFFLINE_KINDS = ("camera", "encoder")
NOTICE = "hikvision_offline"
LINK = "/technical-orders/hikvision"
MAX_AGE = timedelta(minutes=6)


def can_manage(db, p):
    return p.is_admin or p.is_system_manager or p.user.wecom_userid == lead_userid(db)


def require_view(db, p):
    if not p.has_section("technical_orders", "hikvision"):
        raise forbidden("当前账号无权查看一键报警无人值守")
    if not (can_manage(db, p) or can_view_team(p) or p.can("technical_orders:department")
            or db.get(HikvisionParticipant, p.id)):
        raise forbidden("仅项目参与人和技术部工单管理人员可查看海康巡检")


def _require_manage(db, p):
    if not can_manage(db, p):
        raise forbidden("仅工作台管理员和技术部工单牵头人可管理巡检人员")


def _notify_eligible(user: SysUser) -> bool:
    if user.status != 1 or user.is_deleted or not user.workbench_enabled:
        return False
    if settings.source_mode("wecom") != "live":
        return True
    marker = (user.preferences or {}).get("company_directory")
    return isinstance(marker, dict) and marker.get("corp_id") == settings.wecom_corp_id


def _eligible_user(user):
    return _notify_eligible(user) and build_principal(user).has_section("technical_orders", "hikvision")


def eligible_notice(db, user, row):
    scope = school_scope.current(db)
    return (scope is not None and (row.ref_id or "").startswith(_notice_prefix(scope))
            and user is not None and row.link == LINK and db.get(HikvisionParticipant, user.id) and _eligible_user(user))


def _notice_prefix(scope):
    return f"{int(scope.synced_at.timestamp() * 1_000_000)}:"


def _active_users():
    return (SysUser.status == 1, SysUser.is_deleted.is_(False), SysUser.workbench_enabled.is_(True))


def _person(user):
    return {"id": user.id, "name": user.name, "department": user.department.name if user.department else None}


def participants(db, p):
    _require_manage(db, p)
    people = db.scalars(select(SysUser).join(HikvisionParticipant).order_by(SysUser.name, SysUser.id))
    deliveries = notify_service.delivery_status(db, SysNotify.msg_type == NOTICE)
    return {
        "members": [{**_person(user), "eligible": _eligible_user(user)} for user in people],
        "deliveries": [{key: row[key] for key in ("id", "recipient", "title", "status", "sent_at")} for row in deliveries],
    }


def candidates(db, p, keyword):
    _require_manage(db, p)
    query = select(SysUser).where(*_active_users(), SysUser.id.not_in(select(HikvisionParticipant.user_id)))
    if keyword.strip():
        query = query.where(SysUser.name.icontains(keyword.strip(), autoescape=True))
    users = db.scalars(query.order_by(SysUser.name, SysUser.id).limit(300))
    return [_person(user) for user in users if _eligible_user(user)][:60]


def _lock(db):
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('technical_hikvision'))"))


def change_participant(db, p, user_id, *, add, ip):
    _require_manage(db, p)
    _lock(db)
    user = db.get(SysUser, user_id)
    existing = db.get(HikvisionParticipant, user_id)
    if add:
        if not user or not _eligible_user(user):
            raise bad_request("请选择已绑定公司通讯录且有技术部工单权限的在职员工")
        if existing is None:
            db.add(HikvisionParticipant(user_id=user_id))
    elif existing is not None:
        db.delete(existing)
    if (add and existing is None) or (not add and existing is not None):
        log_op(db, p.id, "add_participant" if add else "remove_participant",
               "hikvision_participant", user_id, ip=ip)


def _query_records(records):
    if not isinstance(records, list) or len(records) > 50_000:
        raise ValueError("invalid patrol result size")
    valid = {}
    for row in records:
        code = str(row.get("code") or "").strip()
        if not code or len(code) > 160 or code in valid:
            raise ValueError("duplicate or missing asset code")
        stamp = row.get("collectedAt")
        duration = row.get("statusDurationTime")
        changed = row.get("chgTimeStr") or row.get("statusUpdateTime")
        if isinstance(stamp, str) and "|" in stamp:
            # Compatibility with the original Windows forwarder's fixed schema.
            stamp, _, embedded = stamp.partition("|")
            embedded_duration, _, embedded_change = embedded.partition("|")
            duration = duration or embedded_duration
            changed = changed or embedded_change
        duration = str(duration or "").strip()[:64]
        valid[code] = {
            "asset_code": code, "name": str(row.get("name") or code)[:300],
            "region": str(row.get("region") or "")[:400], "ip": str(row.get("ip") or "")[:100],
            "online": str(row.get("online", "")), "recording": str(row.get("recording", "")),
            "platform_at": clean_time(stamp),
            "platform_changed_at": clean_time(changed),
            "platform_duration": duration if duration not in ("--", "—", "-") else "",
        }
    return valid


def clean_time(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else datetime.fromtimestamp(value / 1_000_000, TZ)
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=TZ)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def in_target_platform(item):
    return (TARGET_PLATFORM in item["region"]
            and item["ip"].strip().casefold() not in INVALID_IPS)


def device_subtype(kind, name):
    name = (name or "").casefold()
    if kind == "camera":
        return "recorder" if any(word in name for word in ("录像机", "录相机", "nvr")) else "camera"
    return "alarm_box" if any(word in name for word in ("报警盒", "报警主机")) else "recorder"


def encoder_subtype(name):
    return device_subtype("encoder", name)


def feed_subtypes(feed, kind):
    keys = ("camera", "recorder") if kind == "camera" else ("recorder", "alarm_box")
    counts = {key: {"total": 0, "offline": 0, "unknown": 0} for key in keys}
    for row in (feed.records if feed else []):
        subtype = row.get("subtype") or device_subtype(kind, row.get("name", ""))
        if subtype not in counts:
            continue
        counts[subtype]["total"] += 1
        if row.get("online") == "0":
            counts[subtype]["offline"] += 1
        elif row.get("online") != "1":
            counts[subtype]["unknown"] += 1
    return counts


def encoder_subtypes(feed):
    return feed_subtypes(feed, "encoder")


def _save_platform_times(incident, item):
    if incident.recovery_confirmed_at:
        return
    changed = item["platform_changed_at"]
    if incident.ip != item["ip"] or (changed and changed != incident.platform_changed_at):
        incident.platform_changed_at = changed
        incident.platform_duration = None
    if item["platform_duration"]:
        incident.platform_duration = item["platform_duration"]


def _record_offline(db, kind, batch, seen_at, initial):
    incidents = {row.asset_code: row for row in db.scalars(select(HikvisionIncident).where(
        HikvisionIncident.kind == kind, HikvisionIncident.recovered_at.is_(None)))}
    new_count = 0
    for code, item in batch.items():
        incident = incidents.get(code)
        if incident:
            incident.in_scope = True
            if item["online"] == "1":
                incident.recovered_at = seen_at
        if item["online"] != "0":
            continue
        if incident is None:
            incident = HikvisionIncident(kind=kind, asset_code=code, found_at=seen_at, initial=initial, in_scope=True)
            db.add(incident)
            new_count += 1
        _save_platform_times(incident, item)
        incident.name, incident.region, incident.ip = item["name"], item["region"], item["ip"]
        incident.last_offline_at, incident.platform_at = seen_at, item["platform_at"]
    return new_count


def _snapshot(kind, row, previous, seen_at):
    result = {key: row[key] for key in ("asset_code", "name", "region", "ip", "online", "recording")}
    result["platform_at"] = row["platform_at"].isoformat() if row["platform_at"] else None
    if kind in OFFLINE_KINDS:
        result["subtype"] = device_subtype(kind, row["name"])
    changed = row["platform_changed_at"]
    same_state = (previous and previous.get("online") == row["online"] and previous.get("ip") == row["ip"]
                  and (not changed or changed == clean_time(previous.get("platform_changed_at"))))
    if changed:
        result["platform_changed_at"] = changed.isoformat()
    elif same_state and previous.get("platform_changed_at"):
        result["platform_changed_at"] = previous["platform_changed_at"]
    if row["platform_duration"]:
        result["platform_duration"] = row["platform_duration"]
        result["duration_at"] = seen_at.isoformat()
    elif same_state and previous.get("platform_duration"):
        # Older clients omit duration. Preserve only the last platform reading
        # for the very same state, including its original acquisition time.
        result["platform_duration"] = previous["platform_duration"]
        result["duration_at"] = previous.get("duration_at")
        result["duration_cached"] = True
    return result


def supplement_platform_readings(db, result, captured_at):
    """Enrich the matching snapshot without changing workflow, counts or sequence."""
    _lock(db)
    active = {(r.kind, r.asset_code): r for r in db.scalars(open_incidents().with_for_update())}
    updated = {}
    for kind in LABELS:
        feed = db.get(HikvisionFeed, kind)
        if not feed or not feed.succeeded_at or not result.get(kind, {}).get("records"):
            continue
        samples = _query_records(result[kind]["records"])
        records = []
        updated[kind] = 0
        for item in feed.records:
            row = samples.get(item["asset_code"])
            previous_at = clean_time(item.get("duration_at"))
            platform_at = clean_time(item.get("platform_at"))
            online = item.get("online", "1" if kind == "unrecorded" else "")
            if (row and in_target_platform(row) and row["ip"] == item["ip"]
                    and row["online"] == online and (row["platform_duration"] or row["platform_changed_at"])
                    and (not previous_at or previous_at < captured_at)
                    and (not platform_at or row["platform_at"] and row["platform_at"] >= platform_at)):
                incident = active.get((kind, item["asset_code"]))
                if incident and incident.ip == item["ip"] and online == "0":
                    _save_platform_times(incident, row)
                item = _snapshot(kind, {**row, "name": item["name"], "region": item["region"],
                                        "recording": row["recording"] or item.get("recording", "")}, item, captured_at)
                updated[kind] += 1
            records.append(item)
        if updated[kind]:
            feed.records = records
    return updated


def apply_poll(db, result, *, seen_at=None, send_notifications=True, source="server"):
    """Commit through the caller. Failed feeds keep the last known data and cannot create recoveries."""
    seen_at = seen_at or utcnow()
    _lock(db)
    scope = school_scope.current(db)
    if scope is None:
        raise BizError(50301, "等待工作台核对学校台账，请稍后重试上传")
    new_counts = {}
    totals = {}
    for kind in LABELS:
        envelope = result.get(kind, {})
        feed = db.get(HikvisionFeed, kind)
        if feed is not None and feed.attempted_at >= seen_at:
            continue
        initial = feed is None or feed.succeeded_at is None
        if feed is None:
            feed = HikvisionFeed(kind=kind, records=[])
            db.add(feed)
        feed.attempted_at, feed.source = seen_at, source
        if envelope.get("error"):
            feed.error = str(envelope["error"])[:240]
            continue
        try:
            batch = _query_records(envelope.get("records"))
            if kind == "unrecorded" and any(row["online"] != "1" or row["recording"] != "0" for row in batch.values()):
                raise ValueError("recording filter mismatch")
        except (ValueError, AttributeError, TypeError):
            feed.error = "网页查询未返回完整、可核对的数据，保留上次结果。"
            continue
        accepted = {
            code: item for code, item in batch.items()
            if in_target_platform(item)
            and school_scope.allows(scope.identities, kind, code, item["name"], item["region"], item["ip"])
        }
        rejected = batch.keys() - accepted.keys()
        batch = accepted
        count = Counter(row["online"] for row in batch.values())
        feed.succeeded_at, feed.error, feed.total = seen_at, None, len(batch)
        previous = {r["asset_code"]: r for r in feed.records}
        feed.records = [_snapshot(kind, item, previous.get(code), seen_at) for code, item in batch.items()]
        if kind == "unrecorded":
            totals[kind] = len(batch)
            continue
        feed.offline, feed.unknown = count["0"], len(batch) - count["0"] - count["1"]
        totals[kind] = feed.offline
        if rejected:
            db.execute(update(HikvisionIncident).where(
                HikvisionIncident.kind == kind, HikvisionIncident.asset_code.in_(rejected),
                HikvisionIncident.in_scope.is_(True),
            ).values(in_scope=False))
        new = _record_offline(db, kind, batch, seen_at, initial)
        if new and not initial:
            new_counts[kind] = new
    if not send_notifications or not new_counts:
        return []
    users = [user for user in db.scalars(select(SysUser).join(HikvisionParticipant).where(*_active_users()))
             if _eligible_user(user)]
    if not users:
        return []
    labels = {"camera": "视频监控点离线", "encoder": "录像机设备离线", "unrecorded": "未录制监控点"}
    lines = [f"{label} {totals[kind]} 个" if kind in totals else f"{label}待更新" for kind, label in labels.items()]
    lines.insert(0, f"{seen_at.astimezone(TZ):%m-%d %H:%M} 新增离线 {sum(new_counts.values())} 个。")
    body = "\n".join(lines)
    rows = notify_service.send(db, users, NOTICE, "海康巡检发现设备离线", body,
                               link=LINK, ref_type="hikvision_monitor", ref_id=_notice_prefix(scope) + str(int(seen_at.timestamp())),
                               defer=True, md=False, wecom_content="".join(f'<div class="normal">{line}</div>' for line in lines))
    return [row.id for row in rows if row.channel == "wecom_app"]


def feed_map(db):
    return {feed.kind: feed for feed in db.scalars(select(HikvisionFeed))}


def reconcile_school_scope(db, identities):
    feeds = feed_map(db)
    offline = Counter()
    for row in db.scalars(select(HikvisionIncident).execution_options(yield_per=1000)):
        row.in_scope = in_target_platform({"region": row.region, "ip": row.ip}) and school_scope.allows_row(identities, row)
        feed = feeds.get(row.kind)
        if row.in_scope and row.recovered_at is None and feed and row.last_offline_at == feed.succeeded_at:
            offline[row.kind] += 1
    for kind in OFFLINE_KINDS:
        if (feed := feeds.get(kind)) is not None and feed.succeeded_at is not None:
            feed.offline = offline[kind]
            # Prior uploads did not retain online device identifiers. A fresh poll sets the new denominator.
            feed.total = feed.unknown = None
    if (recording := feeds.get("unrecorded")) is not None and recording.succeeded_at is not None:
        recording.records = [row for row in recording.records if school_scope.allows(
            identities, "unrecorded", row["asset_code"], row["name"], row["region"], row["ip"],
        )]
        recording.total = len(recording.records)


def visible_incidents():
    return select(HikvisionIncident).where(
        HikvisionIncident.in_scope.is_(True),
        HikvisionIncident.region.icontains(TARGET_PLATFORM),
        func.lower(HikvisionIncident.ip).not_in(INVALID_IPS),
    )


def open_incidents():
    return visible_incidents().where(HikvisionIncident.recovered_at.is_(None),
                                     HikvisionIncident.recovery_confirmed_at.is_(None))


def _claim_permissions(db, p):
    manager = can_manage(db, p)
    return manager, manager or db.get(HikvisionParticipant, p.id) is not None


def _workflow_permissions(db, p):
    manager = can_manage(db, p)
    may_change = manager or can_view_team(p) or p.can("technical_orders:department") \
        or db.get(HikvisionParticipant, p.id) is not None
    return manager, may_change


def _claim_state(row, p, manager, may_claim, claimant_name):
    claimed = row.claimed_at is not None and row.claim_withdrawn_at is None
    return {
        "claimed": claimed,
        "claimed_at": row.claimed_at.astimezone(TZ) if row.claimed_at else None,
        "claimed_by": claimant_name,
        "withdrawn": row.claim_withdrawn_at is not None,
        "withdrawn_at": row.claim_withdrawn_at.astimezone(TZ) if row.claim_withdrawn_at else None,
        "can_claim": may_claim and not claimed,
        "can_withdraw": claimed and may_claim and (manager or row.claimed_by_id == p.id),
    }


def _workflow_state(row, p, manager, may_change, claimant_name):
    recovered = row.recovered_at is not None or row.recovery_confirmed_at is not None
    can_change = may_change and not recovered
    return {
        "ordered": row.ordered_at is not None,
        "ordered_at": row.ordered_at.astimezone(TZ) if row.ordered_at else None,
        "ordered_by": claimant_name if row.ordered_by_id == row.claimed_by_id else None,
        "claimed": row.claimed_at is not None and row.claim_withdrawn_at is None,
        "claimed_at": row.claimed_at.astimezone(TZ) if row.claimed_at else None,
        "claimed_by": claimant_name,
        "recovered": recovered,
        "recovered_at": row.recovered_at or row.recovery_confirmed_at,
        "can_change": can_change,
        "can_recover": can_change and row.recovery_confirmed_at is None,
        "can_unrecover": False,  # Only the explicit, version-checked history action can reopen an event.
        "can_order": can_change,
        "can_claim": can_change,
        "can_withdraw": can_change and (manager or row.claimed_by_id == p.id),
    }


def _workflow_matches(row, status):
    if status == "ordered":
        return row.ordered_at is not None
    if status == "un_ordered":
        return row.ordered_at is None
    if status == "claimed":
        return row.claimed_at is not None and row.claim_withdrawn_at is None
    if status == "unclaimed":
        return row.claimed_at is None or row.claim_withdrawn_at is not None
    if status == "recovered":
        return row.recovered_at is not None or row.recovery_confirmed_at is not None
    if status == "unrecovered":
        return row.recovered_at is None and row.recovery_confirmed_at is None
    return True


def change_incident_claim(db, p, incident_id, claimed, expected_claimed_at, ip):
    require_view(db, p)
    manager, may_claim = _claim_permissions(db, p)
    if not may_claim:
        raise forbidden("仅巡检参与人和巡检管理员可接单")
    row = db.scalar(
        open_incidents().where(HikvisionIncident.id == incident_id)
        .with_for_update()
    )
    if row is None:
        raise not_found("当前离线记录")

    before = {"claimed_by_id": row.claimed_by_id, "claimed_at": row.claimed_at,
              "claim_withdrawn_at": row.claim_withdrawn_at}
    if claimed:
        if not row.claimed_at or row.claim_withdrawn_at is not None:
            row.claimed_by_id, row.claimed_at = p.id, utcnow()
            row.claim_withdrawn_at = None
        elif row.claimed_by_id != p.id:
            raise conflict("该记录已被其他人接单")
    elif row.claimed_at is not None:
        if row.claim_withdrawn_at is not None:
            name = db.scalar(select(SysUser.name).where(SysUser.id == row.claimed_by_id)) if row.claimed_by_id else None
            return _claim_state(row, p, manager, may_claim, name)
        if not (manager or row.claimed_by_id == p.id):
            raise forbidden("仅接单人或巡检管理员可撤回接单")
        if row.claimed_at != expected_claimed_at:
            raise conflict("接单状态已变化，请刷新后再撤回")
        row.claim_withdrawn_at = utcnow()

    after = {"claimed_by_id": row.claimed_by_id, "claimed_at": row.claimed_at,
             "claim_withdrawn_at": row.claim_withdrawn_at}
    if before != after:
        action = "hikvision_incident_claim" if claimed else "hikvision_incident_withdraw"
        log_op(db, p.id, action, "hikvision_incident", row.id, before, after, ip)
    name = db.scalar(select(SysUser.name).where(SysUser.id == row.claimed_by_id)) if row.claimed_by_id else None
    return _claim_state(row, p, manager, may_claim, name)


def change_incident_workflow(db, p, incident_id, field, value, ip):
    require_view(db, p)
    manager, may_change = _workflow_permissions(db, p)
    if not may_change:
        raise forbidden("仅巡检参与人和巡检管理员可修改巡检状态")
    row = db.scalar(visible_incidents().where(HikvisionIncident.id == incident_id).with_for_update())
    if row is None:
        raise not_found("巡检记录")
    if _workflow_matches(row, "recovered"):
        raise conflict("已恢复事件仅可在历史中撤回人工恢复")
    if field == "ordered":
        row.ordered_by_id = p.id if value else None
        row.ordered_at = utcnow() if value else None
        action = "hikvision_incident_order" if value else "hikvision_incident_unorder"
    elif field == "claimed":
        active = row.claimed_at is not None and row.claim_withdrawn_at is None
        if value:
            if active and row.claimed_by_id != p.id:
                raise conflict("该记录已被其他人接单")
            row.claimed_by_id, row.claimed_at, row.claim_withdrawn_at = p.id, utcnow(), None
            action = "hikvision_incident_claim"
        else:
            if active and not (manager or row.claimed_by_id == p.id):
                raise forbidden("仅接单人或巡检管理员可撤回接单")
            if active:
                row.claim_withdrawn_at = utcnow()
            action = "hikvision_incident_withdraw"
    elif field == "recovered":
        if row.recovered_at is not None:
            raise bad_request("平台已确认恢复，不能撤销恢复状态")
        row.recovery_confirmed_by_id = p.id if value else None
        row.recovery_confirmed_at = utcnow() if value else None
        action = "hikvision_incident_confirm_recovery" if value else "hikvision_incident_unconfirm_recovery"
    else:
        raise bad_request("不支持的巡检状态")
    log_op(db, p.id, action, "hikvision_incident", row.id, ip=ip)
    name = db.scalar(select(SysUser.name).where(SysUser.id == row.claimed_by_id)) if row.claimed_by_id else None
    return _workflow_state(row, p, manager, may_change, name)


def change_incident_workflow_batch(db, p, incident_ids, status, ip, expected_recovery_at=None):
    require_view(db, p)
    manager, may_change = _workflow_permissions(db, p)
    if not may_change:
        raise forbidden("仅巡检参与人和巡检管理员可修改巡检状态")
    ids = list(dict.fromkeys(incident_ids))
    rows = db.scalars(visible_incidents().where(HikvisionIncident.id.in_(ids))
                      .order_by(HikvisionIncident.id).with_for_update()).all()
    if len(rows) != len(ids):
        raise not_found("部分巡检记录已不存在")
    if any(row.recovered_at is not None for row in rows):
        raise conflict("设备已由平台确认恢复，请刷新点位后重试")
    if status == "unrecovered":
        if not expected_recovery_at or any(row.recovery_confirmed_at != expected_recovery_at for row in rows):
            raise conflict("恢复记录已变化，请刷新历史事件后再撤回")
        if not manager and any(row.recovery_confirmed_by_id != p.id for row in rows):
            raise forbidden("仅恢复操作人或巡检管理员可撤回")
        from app.services.hikvision_school_rows import SchoolIndex
        ledger = school_scope.current(db)
        index = SchoolIndex(ledger.identities.get("schools", []) if ledger else [])
        site = index.match(rows[0].kind, rows[0].name, rows[0].ip)
        batch = db.scalars(visible_incidents().where(HikvisionIncident.recovery_confirmed_at == expected_recovery_at))
        if not site or set(ids) != {r.id for r in batch if (match := index.match(r.kind, r.name, r.ip))
                                   and match[0] == site[0]}:
            raise conflict("请按完整的点位事件撤回恢复")
    elif any(row.recovery_confirmed_at is not None for row in rows):
        raise conflict("所选事件已归入历史，不能修改处理状态")
    if status not in ("ordered", "un_ordered", "claimed", "unclaimed", "recovered", "unrecovered"):
        raise bad_request("不支持的巡检状态")
    if status in ("claimed", "unclaimed") and not manager and any(
        _workflow_matches(row, "claimed") and row.claimed_by_id != p.id for row in rows
    ):
        if status == "unclaimed":
            raise forbidden("仅接单人或巡检管理员可撤回接单")
        raise conflict("选中的点位已有其他人接单")
    now = utcnow()
    updated_ids = []
    for row in rows:
        if _workflow_matches(row, status):
            continue
        if status == "ordered":
            row.ordered_by_id, row.ordered_at = p.id, now
            action = "hikvision_incident_order"
        elif status == "un_ordered":
            row.ordered_by_id = row.ordered_at = None
            action = "hikvision_incident_unorder"
        elif status == "claimed":
            row.claimed_by_id, row.claimed_at, row.claim_withdrawn_at = p.id, now, None
            action = "hikvision_incident_claim"
        elif status == "unclaimed":
            row.claim_withdrawn_at = now
            action = "hikvision_incident_withdraw"
        elif status == "recovered":
            row.recovery_confirmed_by_id, row.recovery_confirmed_at = p.id, now
            action = "hikvision_incident_confirm_recovery"
        elif status == "unrecovered":
            row.recovery_confirmed_by_id = row.recovery_confirmed_at = None
            action = "hikvision_incident_unconfirm_recovery"
        log_op(db, p.id, action, "hikvision_incident", row.id, after={"status": status, "at": now}, ip=ip)
        updated_ids.append(row.id)
    return {"updated": len(updated_ids), "updated_ids": updated_ids, "operator": p.user.name, "at": now}


def _feed_status(feed, as_of):
    if feed is None:
        return "waiting"
    if feed.source == "archive":
        return "archive"
    if feed.error:
        return "failed"
    if feed.succeeded_at is None or as_of - feed.succeeded_at > MAX_AGE:
        return "stale"
    return "ok"


def read_status(feed, as_of):
    return {
        "state": _feed_status(feed, as_of), "total": feed.total if feed else None,
        "offline": feed.offline if feed else None, "unknown": feed.unknown if feed else None,
        "last_success": feed.succeeded_at if feed else None, "last_attempt": feed.attempted_at if feed else None,
        "error": feed.error if feed else None,
    }


def incident_status(row, feed):
    if row.recovered_at or row.recovery_confirmed_at:
        return "recovered"
    return "offline" if feed and row.last_offline_at == feed.succeeded_at else "unverified"


def overview(db, p):
    require_view(db, p)
    scope = school_scope.current(db)
    feeds = feed_map(db) if scope else {}
    as_of = utcnow()
    by_region = {}
    pending = 0
    active = db.scalars(open_incidents())
    for row in active:
        if incident_status(row, feeds.get(row.kind)) == "offline":
            by_region.setdefault(row.region or "未分配区域", Counter())[row.kind] += 1
        else:
            pending += 1
    recording = feeds.get("unrecorded")
    if recording:
        for row in recording.records:
            by_region.setdefault(row["region"] or "未分配区域", Counter())["unrecorded"] += 1
    regions = [{"name": region, **{kind: counts[kind] for kind in LABELS}}
               for region, counts in sorted(by_region.items(), key=lambda entry: (-sum(entry[1].values()), entry[0]))[:8]]
    from app.services.hikvision_school_rows import workflow_counts
    workflow_status_counts = workflow_counts(db, scope)
    may_manage = can_manage(db, p)
    return {
        "feeds": {kind: read_status(feeds.get(kind), as_of) for kind in LABELS},
        "camera_subtypes": feed_subtypes(feeds.get("camera"), "camera"),
        "encoder_subtypes": feed_subtypes(feeds.get("encoder"), "encoder"),
        "regions": regions, "workflow_status_counts": workflow_status_counts,
        "pending": pending, "history_count": workflow_status_counts["recovered"],
        "member_count": db.scalar(select(func.count()).select_from(HikvisionParticipant)),
        "school_scope": {"file_name": scope.file_name, "installed": scope.installed, "synced_at": scope.synced_at} if scope else None,
        "can_manage": may_manage,
    }


def _claim_matches(row, status):
    if status == "claimed":
        return row.claimed_at is not None and row.claim_withdrawn_at is None
    if status == "unclaimed":
        return row.claimed_at is None or row.claim_withdrawn_at is not None
    return True


def _incident_item(row, feeds, claim=None, workflow=None, platform_duration=None):
    return {
        "id": row.id, "kind": row.kind, "asset_code": row.asset_code, "name": row.name, "region": row.region,
        "ip": row.ip, "found_at": row.platform_changed_at, "last_offline_at": row.last_offline_at,
        "platform_at": row.platform_at, "recovered_at": row.recovered_at, "initial": row.initial,
        "status": incident_status(row, feeds.get(row.kind)),
        "subtype": device_subtype(row.kind, row.name),
        "subtype_label": DEVICE_SUBTYPE_LABELS[device_subtype(row.kind, row.name)],
        "source_label": SOURCE_LABELS[row.kind],
        "platform_duration": row.platform_duration or platform_duration,
        "workflow": workflow,
        "category": "current" if row.recovered_at is None else "history",
        "category_label": "当前离线" if row.recovered_at is None else "离线历史",
        "claim": claim,
    }


def detail(db, p, tab, kind, keyword, page, size, claim_status="", device_type=""):
    require_view(db, p)
    if school_scope.current(db) is None:
        return page_data([], 0, page, size)
    feeds = feed_map(db)
    keyword = keyword.casefold()
    manager, may_claim = _claim_permissions(db, p)

    query = visible_incidents()
    if tab == "current":
        query = open_incidents()
    elif tab == "history":
        query = query.where((HikvisionIncident.recovered_at.is_not(None)) |
                            (HikvisionIncident.recovery_confirmed_at.is_not(None)))
    if kind:
        query = query.where(HikvisionIncident.kind == kind)
    rows = list(db.scalars(query.order_by(HikvisionIncident.found_at.desc(), HikvisionIncident.id.desc())))
    claimant_ids = {row.claimed_by_id for row in rows if row.claimed_by_id is not None}
    names = dict(db.execute(select(SysUser.id, SysUser.name).where(SysUser.id.in_(claimant_ids))).all()) if claimant_ids else {}

    durations = {(kind, item["asset_code"]): item.get("platform_duration")
                 for kind, feed in feeds.items() for item in feed.records if item.get("online") == "0"}
    incidents = []
    for row in rows:
        if keyword and not any(keyword in str(value or "").casefold()
                               for value in (row.name, row.region, row.asset_code, row.ip)):
            continue
        if not _workflow_matches(row, claim_status):
            continue
        if device_type and device_subtype(row.kind, row.name) != device_type:
            continue
        claim = _claim_state(row, p, manager, may_claim, names.get(row.claimed_by_id))
        if _workflow_matches(row, "recovered"):
            claim["can_claim"] = claim["can_withdraw"] = False
        workflow = _workflow_state(row, p, manager, may_claim, names.get(row.claimed_by_id))
        duration = durations.get((row.kind, row.asset_code)) if row.recovered_at is None else None
        incidents.append(_incident_item(row, feeds, claim, workflow, duration))

    if tab in ("current", "history"):
        items = incidents
    else:
        items = incidents
        if tab == "all":
            feed = feeds.get("unrecorded")
            if not claim_status and feed:
                for row in feed.records:
                    if device_type and device_type != "camera":
                        continue
                    if keyword and not any(keyword in row[key].casefold()
                                           for key in ("name", "region", "asset_code", "ip")):
                        continue
                    items.append({
                        "id": f"unrecorded:{row['asset_code']}", "kind": "unrecorded",
                        "asset_code": row["asset_code"], "name": row["name"], "region": row["region"],
                        "ip": row["ip"], "found_at": clean_time(row.get("platform_changed_at")), "last_offline_at": None,
                        "platform_duration": row.get("platform_duration"),
                        "platform_at": clean_time(row["platform_at"]), "recovered_at": None,
                        "initial": False, "status": "unrecorded", "category": "unrecorded",
                        "category_label": "未录制", "subtype": "camera", "subtype_label": "摄像头",
                        "source_label": SOURCE_LABELS["unrecorded"], "claim": None,
                    })

    if tab == "unrecorded":
        feed = feeds.get("unrecorded")
        items = []
        if feed:
            for row in feed.records:
                if device_type and device_type != "camera":
                    continue
                if keyword and not any(keyword in row[key].casefold()
                                       for key in ("name", "region", "asset_code", "ip")):
                    continue
                items.append({
                    "id": f"unrecorded:{row['asset_code']}", "kind": "unrecorded",
                    "asset_code": row["asset_code"], "name": row["name"], "region": row["region"],
                    "ip": row["ip"], "found_at": clean_time(row.get("platform_changed_at")), "last_offline_at": None,
                    "platform_duration": row.get("platform_duration"),
                    "platform_at": clean_time(row["platform_at"]), "recovered_at": None,
                    "initial": False, "status": "unrecorded", "category": "unrecorded",
                    "category_label": "未录制", "subtype": "camera", "subtype_label": "摄像头",
                    "source_label": SOURCE_LABELS["unrecorded"], "claim": None,
                })

    if tab in ("all", "unrecorded"):
        items.sort(key=lambda item: str(item.get("platform_at") or item.get("found_at") or ""), reverse=True)
    return page_data(items[(page - 1) * size:page * size], len(items), page, size)
