"""车辆统计。按来源单号实时读取审批状态，补录同一审批只计一次。"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json

from sqlalchemy import select

from app.core.config import settings
from app.core.deps import owner_scope
from app.core.response import bad_request, conflict, not_found, encode
from app.core.timeutil import month_range
from app.models import (HrVehicle as Vehicle, HrVehicleApprovalLink as Link, HrVehicleEvent as Event,
                        SyncWecomApproval as Approval, SysUser)
from app.services import vehicle_service as svc, vehicle_notices

ZERO = Decimal("0")


def period(start, end):
    first, last = month_range()
    if start and start.year >= 9999:
        raise bad_request("请检查统计日期")
    start = start or (end.replace(day=1) if end else first)
    end = end or (month_range(start.strftime("%Y-%m"))[1] if start else last)
    if start > end or (end-start).days > 731 or end.year >= 9999 or start.year < 1900:
        raise bad_request("请选择起止顺序正确、跨度不超过两年的统计区间")
    return start, end


def _plates(db, *, approved=None, fleet=None):
    from app.services import vehicle_approvals as src
    if fleet is None:
        fleet = dict(db.execute(select(Vehicle.plate, Vehicle.id)).all())
    if approved is None:
        approved = (item for row in db.scalars(select(Approval).where(
            src.candidate_filter(), Approval.status == 2)) if (item := src.parse(row, with_evidence=True)))
    known = set(fleet)
    for item in approved:
        known.update(p for p in item["_plates"] if src.full_plate(p))
    # 未建档的完整车牌同样可能造成尾号碰撞，不能只在眼前可见的车辆中查重。
    tails = defaultdict(set)
    for plate in known:
        for n in (4, 5):
            tails[plate[-n:]].add(plate)
    return {**fleet, **{tail: fleet[plate] for tail, candidates in tails.items() if len(candidates) == 1
                        for plate in candidates if plate in fleet}}


def _scoped_people(db, p):
    return dict(db.execute(select(SysUser.wecom_userid, SysUser.name).where(
        ~SysUser.is_deleted, owner_scope(SysUser.id,p))).all())


def _link(row, plates, override, event, vehicles, people):
    row = dict(row)
    original = row.pop("applicant_userid", None)
    target = override.vehicle_id if override else None
    # 有实录的来源已明确归属，后增同尾号车辆不改变历史实录。
    if event:
        target = event.vehicle_id
    shared = bool(override and override.keep_unassigned and not event)
    auto = None if shared else plates.get(row.get("plate"))
    if not target and auto and auto in vehicles:
        from app.services.vehicle_intake import brand_conflict
        if brand_conflict(vehicles[auto].model, row):
            auto = None
            row["vehicle_conflict"] = True
    ident = target or auto
    if ident and ident not in vehicles:
        return None
    row.update(vehicle_id=ident, vehicle_plate=vehicles[ident].plate if ident else "",
               match="shared" if shared else "manual" if target else "auto" if ident else "unmatched",
               event_id=event.id if event else None, applicant_name=people.get(original, ""))
    row["revision"] = sha256(json.dumps(encode([row, override.revision if override else None]),
                                         ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return row


def _approval(db, p, sp_no, *, lock=False):
    from app.services import vehicle_approvals as src
    svc.require(p)
    stmt = select(Approval).where(Approval.sp_no == sp_no)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    origin = db.scalar(stmt)
    row = src.parse(origin) if origin else None
    people = _scoped_people(db, p)
    if not row or (p.data_scope != "all" and row.get("applicant_userid") not in people):
        raise not_found("车辆审批")
    vehicles = {v.id:v for v in db.scalars(svc.visible(db,p))}
    link = db.scalar(select(Link).where(Link.sp_no == sp_no))
    event = db.scalar(select(Event).where(Event.source_sp_no == sp_no))
    data = _link(row,_plates(db),link,event,vehicles,people)
    if not data or not data["vehicle_id"] and p.data_scope != "all":
        raise not_found("车辆审批")
    return data, link


def link_approval(db, p, sp_no, body):
    svc.require(p, write=True, company=True)
    svc.lock_fleet(db)
    if body.vehicle_id:
        svc.vehicle(db, p, body.vehicle_id, lock=True)
    old, link = _approval(db,p,sp_no,lock=True)
    if old["revision"] != body.expected_revision:
        raise conflict("审批或关联已变化，请刷新后重新审核")
    if old["event_id"]:
        raise conflict("已有关联实录，不能更改原审批的车辆")
    if not link:
        link = Link(sp_no=sp_no)
        db.add(link)
    else:
        link.revision += 1
    link.keep_unassigned = False
    link.handled_by, link.vehicle_id = p.id, body.vehicle_id
    db.flush()
    return _approval(db,p,sp_no)[0]


def check_source(db, p, v, body, event_id, *, lock=True):
    record, _ = _approval(db,p,body.source_sp_no,lock=lock)
    if record["event_id"] and record["event_id"] != event_id:
        raise conflict("该审批已有实录，不能重复登记")
    if record["status"] != 2 or record["vehicle_id"] != v.id:
        raise conflict("请先核对已通过审批的车辆归属")
    if record["kind"] == "use" or (record["kind"] == "fuel" and body.kind != "fuel"):
        raise bad_request("审批类型与实录不匹配")
    if record.get("amount") is not None and record["amount"] != body.amount:
        raise conflict("实录金额须与审批金额一致，避免重复或错记")


def one_event(db,p,e):
    v = svc.vehicle(db,p,e.vehicle_id)
    counted = not e.source_sp_no
    if e.source_sp_no:
        record, _ = _approval(db,p,e.source_sp_no)
        if record["vehicle_id"] != v.id:
            raise not_found("车辆明细")
        counted = record["status"] == 2 and record.get("amount") is None
    return svc.event_info(db,e,v,counted)


def _stats():
    return dict(expense_total=ZERO, approved_amount=ZERO, manual_amount=ZERO, repair_amount=ZERO,
                service_amount=ZERO, fuel_amount=ZERO, fuel_liters=ZERO, fuel_count=0, use_count=0,
                approved_uses=0, requested_km=ZERO, pending_amount=ZERO, unmatched=0, pending_uses=0,
                fuel_requests=0, approved_fuel_requests=0, approved_km=ZERO, other_amount=ZERO)


def _cost(stats, amount, category, *, approved):
    stats["expense_total"] += amount
    stats["approved_amount" if approved else "manual_amount"] += amount
    key = ("repair_amount" if any(t in category for t in ("维修", "修理", "轮胎", "补胎", "换胎")) else
           "service_amount" if "保养" in category else
           "fuel_amount" if any(t in category for t in ("加油", "燃油", "油费")) else "other_amount")
    stats[key] += amount


def _approval_totals(stats, a):
    if not a["vehicle_id"] and a["match"] != "shared":
        stats["unmatched"] += 1
    if a["kind"] == "use":
        stats["use_count"] += 1
        stats["approved_uses"] += int(a["status"] == 2)
        stats["pending_uses"] += int(a["status"] == 1)
        stats["requested_km"] += a.get("distance_km") or ZERO
        if a["status"] == 2:
            stats["approved_km"] += a.get("distance_km") or ZERO
    elif a["kind"] == "fuel":
        stats["fuel_requests"] += 1
        stats["approved_fuel_requests"] += int(a["status"] == 2)
    amount = a.get("amount")
    if a["kind"] != "use" and amount is not None:
        if a["status"] == 2:
            _cost(stats,amount,a.get("category") or "其他",approved=True)
        elif a["status"] == 1:
            stats["pending_amount"] += amount


def _months(start,end):
    month = start.replace(day=1)
    while month <= end:
        yield month.strftime("%Y-%m")
        month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)


def dashboard(db, p, start=None, end=None, vehicle_id=None):
    from app.services import vehicle_approvals as src
    svc.require(p)
    start, end = period(start, end)
    vehicles = {v.id:v for v in db.scalars(svc.visible(db,p).order_by(Vehicle.active.desc(), Vehicle.plate))}
    if vehicle_id is not None and vehicle_id not in vehicles:
        raise not_found("车辆")
    selected = {vehicle_id:vehicles[vehicle_id]} if vehicle_id else vehicles
    fleet = [svc.describe(db,v) for v in vehicles.values()]
    alerts = [{"vehicle_id":v.id, "plate":v.plate, **a} for v in selected.values()
              for a in vehicle_notices.alerts(v)]
    alerts.sort(key=lambda a: ({"overdue":0, "today":1, "upcoming":2}[a["state"]], a["remaining"], a["plate"]))
    people = _scoped_people(db,p)
    plates = _plates(db)
    links = {x.sp_no:x for x in db.scalars(select(Link))}
    events = db.scalars(select(Event).where(Event.vehicle_id.in_(selected),
        Event.occurred_on.between(start,end)).order_by(Event.occurred_on.desc(), Event.id.desc())).all()
    linked = {e.source_sp_no:e for e in db.scalars(select(Event).where(Event.source_sp_no.is_not(None)))}
    source = src.rows(db,start,end)
    approvals = []
    sources = {}
    for raw in source:
        if p.data_scope != "all" and raw.get("applicant_userid") not in people:
            continue
        number = raw["sp_no"]
        item = _link(raw,plates,links.get(number),linked.get(number),selected,people)
        if not item or (not item["vehicle_id"] and (p.data_scope != "all" or vehicle_id)):
            continue
        sources[number] = item
        approvals.append(item)

    totals = _stats()
    months = {m:_stats() for m in _months(start,end)}
    cars = {key:_stats() for key in selected}
    def groups(ident, day):
        yield totals
        yield months[day.strftime("%Y-%m")]
        yield cars.setdefault(ident, _stats())

    for item in approvals:
        for bucket in groups(item["vehicle_id"],item["occurred_on"]):
            _approval_totals(bucket,item)

    # 加油与保养可能跨月补录。只在审批业务日汇总已批费用，实录只计算未被审批覆盖的金额。
    missing = {e.source_sp_no for e in events if e.source_sp_no and e.source_sp_no not in sources}
    if missing:
        for origin in db.scalars(select(Approval).where(Approval.sp_no.in_(missing))):
            extra = src.parse(origin)
            if extra and (p.data_scope == "all" or extra.get("applicant_userid") in people):
                sources[origin.sp_no] = extra
    details = []
    for e in events:
        a = sources.get(e.source_sp_no)
        counted = not e.source_sp_no or bool(a and a["status"] == 2 and a.get("amount") is None)
        data = svc.event_info(db,e,selected[e.vehicle_id],counted)
        if e.source_sp_no and not a and p.data_scope != "all":
            continue
        if e.source_sp_no:
            data["source_status"] = a["status"] if a else None
        details.append(data)
        for bucket in groups(e.vehicle_id, e.occurred_on):
            if e.kind == "fuel":
                bucket["fuel_count"] += 1
                bucket["fuel_liters"] += e.liters
            if counted and e.amount:
                _cost(bucket, e.amount, svc.KINDS[e.kind] if e.kind != "other" else e.category, approved=False)
    numbers = [a["sp_no"] for a in approvals]
    last_at = db.scalar(select(Approval.updated_at).where(Approval.sp_no.in_(numbers))
                        .order_by(Approval.updated_at.desc()).limit(1)) if numbers else None
    return {"start":start, "end":end,"data_scope":p.data_scope, "can_write":p.can("hr:write"),
            "can_match":p.data_scope == "all" and p.can("hr:write"),
            "keepers":svc.keeper_options(db,p), "vehicles":fleet,"events":details, "approvals":approvals,
            "alerts":alerts, "totals":totals, "monthly":[{"month":m, **s} for m,s in months.items()],
            "by_vehicle":[{"vehicle_id":i,"plate":vehicles[i].plate if i else "未指定车辆",**s} for i,s in cars.items()],
            "sync":{"last_at":last_at, "enabled":settings.approval_reconcile_enabled,
                    "unmatched": totals["unmatched"], "source_count":len(approvals)}}
