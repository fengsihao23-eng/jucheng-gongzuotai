"""School-level patrol rows shared by the workbench and its Excel download."""
from collections import Counter, defaultdict
import re

from app.core.timeutil import TZ
from app.services import hikvision_monitor as monitor, hikvision_school_scope as scope

DEVICES = ("camera", "recorder", "alarm_box")
LABELS = monitor.DEVICE_SUBTYPE_LABELS
MISSING = "—"
STATUS = {"0": "离线", "1": "在线"}
RECORDING = {"0": "未录制", "1": "录制中"}
_ENCODER_SUFFIX = re.compile(r"(?:编码设备|录像机|录相机|报警盒子?|报警主机|录像设备|nvr)$", re.I)


class SchoolIndex:
    """Keep campus rows separate, even if their ledger names are identical."""
    def __init__(self, schools):
        self.schools = schools
        self.ips = defaultdict(set)
        self.names = defaultdict(set)
        for index, school in enumerate(schools):
            for ip in school["ips"].values():
                self.ips[ip].add(index)
            for name in (school["name"], school["alias"]):
                if key := scope._name(name):
                    self.names[key].add(index)

    def match(self, kind, name, ip):
        address = scope._ip(ip)
        if not address:
            return None
        matches = self.ips.get(address)
        if not matches:
            # Some devices have moved to another IP since the last ledger.
            key = scope._name(name)
            matches = self.names.get(key) or self.names.get(scope._DEVICE_SUFFIX.sub("", key))
        if not matches or len(matches) != 1:
            return None
        index = next(iter(matches))
        ips = self.schools[index]["ips"]
        if kind in ("camera", "unrecorded"):
            role = "camera"
        else:
            role = next((k for k in ("recorder", "alarm_box") if ips.get(k) == address),
                        monitor.encoder_subtype(name))
        if role not in ips or (address in self.ips and ips[role] != address):
            return None
        return index, role


def _status_snapshot(feeds, identities, index):
    devices = defaultdict(dict)
    for kind in (*monitor.OFFLINE_KINDS, "unrecorded"):
        feed = feeds.get(kind)
        if not feed:
            continue
        for item in feed.records:
            if not monitor.in_target_platform(item) or not scope.allows(
                identities, kind, item["asset_code"], item["name"], item["region"], item["ip"]
            ):
                continue
            match = index.match(kind, item["name"], item["ip"])
            if not match:
                continue
            i, role = match
            previous = devices[i].get(role)
            if kind == "unrecorded":
                # This list is a recording supplement, never a fourth device.
                if previous:
                    if previous["asset_code"] != item["asset_code"] or previous.get("online") != "1":
                        continue
                    if feeds["camera"].succeeded_at and (not feed.succeeded_at or
                            feeds["camera"].succeeded_at > feed.succeeded_at):
                        continue
                item = {**(previous or {}), **item, "online": "1", "recording": "0"}
            elif previous and scope._ip(previous["ip"]) == index.schools[i]["ips"][role]:
                continue
            devices[i][role] = item
    return devices


def _duration(devices, roles):
    # These strings come from the platform. Do not add patrol intervals or
    # turn the time since the last upload into a device status duration.
    values = [(LABELS[k], devices[k].get("platform_duration") or MISSING) for k in roles if k in devices]
    if not values:
        return MISSING
    if len({value for _, value in values}) == 1:
        return values[0][1]
    return "\n".join(f"{label} {value}" for label, value in values)


def duration_notice(rows):
    cached = [row["duration_at"] for row in rows if row["duration_cached"] and row["duration_at"]]
    if cached:
        at = monitor.clean_time(min(cached)).astimezone(TZ)
        return f"部分设备沿用平台上次返回的时长，最早采集于 {at:%m/%d %H:%M}。未返回的时长显示为“—”。"
    if any(row["offline_count"] and row["duration"] == MISSING for row in rows):
        return "部分设备尚未返回平台持续时间，暂时显示为“—”。"
    return ""


def _group_incidents(db, index):
    groups = defaultdict(list)
    for incident in db.scalars(monitor.visible_incidents()):
        match = index.match(incident.kind, incident.name, incident.ip)
        if match:
            i, role = match
            groups[i].append((role, incident))
    return groups


def _site_workflow(incidents):
    if not incidents:
        return None
    # Prior outages must not make a newly offline site look claimed or recovered.
    active = [r for _, r in incidents if r.recovered_at is None]
    current = active or [max((r for _, r in incidents), key=lambda r: (r.recovered_at, r.id))]
    return {
        "ordered": any(monitor._workflow_matches(r, "ordered") for r in current),
        "claimed": any(monitor._workflow_matches(r, "claimed") for r in current),
        "recovered": all(monitor._workflow_matches(r, "recovered") for r in current),
        "incident_ids": sorted(r.id for r in active),
    }


def _site_statuses(workflow):
    return ("ordered" if workflow["ordered"] else "un_ordered",
            "claimed" if workflow["claimed"] else "unclaimed",
            "recovered" if workflow["recovered"] else "unrecovered")


def workflow_counts(db, ledger):
    index = SchoolIndex(ledger.identities.get("schools", []) if ledger else [])
    counts = Counter()
    for incidents in _group_incidents(db, index).values():
        counts.update(_site_statuses(_site_workflow(incidents)))
    return {key: counts[key] for key in ("ordered", "un_ordered", "claimed", "unclaimed", "recovered", "unrecovered")}


def school_rows(db, *, p=None, device_type="", claim="", keyword="", category="all"):
    ledger = scope.current(db)
    if not ledger or not ledger.identities.get("schools"):
        return []
    index = SchoolIndex(ledger.identities["schools"])
    feeds = monitor.feed_map(db)
    snapshots = _status_snapshot(feeds, ledger.identities, index)
    events = _group_incidents(db, index)
    if p is not None:
        manager, may_change = monitor._workflow_permissions(db, p)
    search = keyword.strip().casefold()
    output = []
    for i in set(events) | set(snapshots):
        school = index.schools[i]
        devices = snapshots[i]
        camera = devices.get("camera", {})
        recording = RECORDING.get(camera.get("recording"), MISSING) if camera.get("online") == "1" else MISSING
        missing_recording = recording == "未录制"
        incidents = events[i]
        if not incidents and not missing_recording:
            continue
        offline = [k for k in DEVICES if devices.get(k, {}).get("online") == "0"]
        if category == "unrecorded" and not missing_recording:
            continue
        if category == "current" and (not offline or device_type and device_type not in offline):
            continue
        if category == "history" and not incidents:
            continue
        # Filtering the display by device must not split a site's workflow.
        workflow = _site_workflow(incidents)
        if claim and (not workflow or claim not in _site_statuses(workflow)):
            continue
        visible = [(k, r) for k, r in incidents if (not device_type or device_type == k)
                   and (category != "current" or (k in offline and r.recovered_at is None))]
        if not visible and device_type and not (device_type == "camera" and missing_recording):
            continue
        if category == "unrecorded" and device_type not in ("", "camera"):
            continue
        primary = next((devices[k] for k in DEVICES if k in devices), None)
        if primary:
            name, region = primary["name"], primary["region"]
            if not camera:
                name = _ENCODER_SUFFIX.sub("", name) or name
        else:
            last = max((r for _, r in incidents), key=lambda r: r.found_at)
            name, region = last.name, last.region
        region = region.rstrip("/").rsplit("/", 1)[-1] or school["region"]
        ips = {k: scope._ip(devices.get(k, {}).get("ip")) or school["ips"].get(k, MISSING) for k in DEVICES}
        if search:
            terms = [name, region, school["region"], school["name"], school["alias"], *ips.values(),
                     *school["ips"].values(), *(r.name for _, r in visible), *(r.asset_code for _, r in visible)]
            for d in devices.values():
                terms.extend((d["asset_code"], d["name"], d["region"]))
            if not any(search in term.casefold() for term in terms):
                continue
        visible.sort(key=lambda pair: (pair[1].recovered_at is not None, -pair[1].found_at.timestamp(), pair[1].id))
        active = [r for k, r in visible if r.recovered_at is None]
        found_at = min((r.found_at for r in active), default=None)
        if not active and visible and not offline:
            found_at = visible[0][1].found_at
        roles = offline or (["camera"] if missing_recording else [])
        if missing_recording and (category == "unrecorded" or device_type == "camera"):
            roles = ["camera"]
        if device_type:
            roles = [k for k in roles if k == device_type]
        times = [devices[k].get("duration_at") for k in roles if k in devices]
        row = {
            "id": i, "region": region, "school_name": school["name"], "platform_name": name,
            **{f"{k}_ip": ips[k] for k in DEVICES},
            **{f"{k}_status": STATUS.get(devices.get(k, {}).get("online"), MISSING) for k in DEVICES},
            "offline_count": len(offline), "recording_status": recording, "found_at": found_at,
            "duration": _duration(devices, roles), "duration_at": min(filter(None, times), default=None),
            "duration_cached": any(devices[k].get("duration_cached") for k in roles if k in devices),
        }
        if p is not None:
            if workflow:
                editable = may_change and bool(workflow["incident_ids"])
                workflow["can_change"] = editable
                workflow["can_withdraw"] = editable and (manager or all(
                    r.claimed_by_id == p.id for _, r in incidents
                    if r.recovered_at is None and monitor._workflow_matches(r, "claimed")
                ))
            row["workflow"] = workflow
            row["events"] = [
                {"id": r.id, "label": LABELS[k], "ip": r.ip, "found_at": r.found_at,
                 "status": monitor.incident_status(r, feeds.get(r.kind)),
                 "workflow": monitor._workflow_state(r, p, manager, may_change, None)}
                for k, r in visible
            ]
        output.append(row)
    output.sort(key=lambda row: (-row["offline_count"], row["recording_status"] != "未录制",
                                 -(row["found_at"].timestamp() if row["found_at"] else 0), row["id"]))
    return output
