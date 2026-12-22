"""车辆档案与实录。数据范围以车辆责任人为准，计划里程不更新仪表读数。"""
import hashlib
import re
import unicodedata
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.deps import build_principal, owner_scope
from app.core.response import bad_request, conflict, forbidden, not_found
from app.core.timeutil import today
from app.models import HrVehicle as Vehicle, HrVehicleEvent as Event, SysUser
from app.services import hr_service

PLATE = re.compile(r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领][A-Z][A-Z0-9]{4,5}[A-Z0-9挂学警港澳领使]")
KINDS = {"fuel": "加油", "service": "保养", "mileage": "里程", "repair": "维修", "other": "其他"}


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class VehicleIn(Form):
    plate: str = Field(min_length=5, max_length=24)
    model: str = Field("", max_length=100)
    keeper_id: int | None = Field(gt=0)
    active: bool = True
    insurance_due: date | None = None
    inspection_due: date | None = None
    service_due: date | None = None
    next_service_km: int | None = Field(None, gt=0, le=9999999)
    odometer: int | None = Field(None, ge=0, le=9999999)
    remind_days: int = Field(30, ge=0, le=365)
    remind_km: int = Field(500, ge=0, le=100000)
    note: str = Field("", max_length=500)
    expected_revision: int | None = Field(None, ge=1)


class EventIn(Form):
    kind: Literal["fuel", "service", "mileage", "repair", "other"]
    occurred_on: date
    odometer: int | None = Field(None, ge=0, le=9999999)
    amount: Decimal = Field(Decimal(0), ge=0, max_digits=14, decimal_places=2, allow_inf_nan=False)
    liters: Decimal | None = Field(None, gt=0, max_digits=12, decimal_places=3, allow_inf_nan=False)
    station: str = Field("", max_length=120)
    fuel_type: str = Field("", max_length=50)
    category: str = Field("", max_length=50)
    note: str = Field("", max_length=500)
    service_due: date | None = None
    next_service_km: int | None = Field(None, gt=0, le=9999999)
    source_sp_no: str | None = Field(None, max_length=64)
    expected_revision: int | None = Field(None, ge=1)
    request_id: str | None = Field(None, pattern="^[0-9a-f]{32}$")


class Association(Form):
    vehicle_id: int | None = Field(gt=0)
    expected_revision: str = Field(min_length=1, max_length=96)


def require(p, write=False, company=False):
    hr_service.require_access(p, "vehicles", button="hr:write" if write else None, company=company)


def visible(db, p):
    require(p)
    return select(Vehicle).where(owner_scope(Vehicle.keeper_id, p))


def can_view(db, p, v):
    if not v or not p.has_section("hr", "vehicles"):
        return False
    return bool(db.scalar(visible(db, p).where(Vehicle.id == v.id).with_only_columns(Vehicle.id)))


def vehicle(db, p, ident, *, lock=False):
    query = visible(db, p).where(Vehicle.id == ident)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    v = db.scalar(query)
    if not v:
        raise not_found("车辆")
    return v


def keeper_options(db, p):
    require(p)
    if not p.can("hr:write"):
        return []
    users = db.scalars(select(SysUser).where(SysUser.id.in_(hr_service.visible_user_ids(p)),
                       SysUser.status == 1).order_by(SysUser.name, SysUser.id))
    return [{"id": u.id, "name": u.name, "dept_name": u.department.name if u.department else "",
             "can_receive_alerts": build_principal(u).has_section("hr", "vehicles")} for u in users]


def describe(db, v):
    user = db.get(SysUser, v.keeper_id) if v.keeper_id else None
    active = user and user.status == 1 and not user.is_deleted
    return {**{k: getattr(v, k) for k in VehicleIn.model_fields if k != "expected_revision"},
            "id": v.id, "revision": v.revision, "keeper_name": user.name if active else ("原责任人已停用" if user else "待确认"),
            "auto_created": bool((v.intake_data or {}).get("automatic")),
            "dept_name": user.department.name if active and user.department else "",
            "can_receive_alerts": bool(active and build_principal(user).has_section("hr", "vehicles"))}


def normalize_plate(value):
    return re.sub(r"[\s.·•-]+", "", unicodedata.normalize("NFKC", value).upper())


def check_revision(obj, expected):
    if obj.revision != expected:
        raise conflict("记录已变更，请刷新并核对后重新提交")


def _flush(db, message):
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise conflict(message) from None


def lock_fleet(db):
    # Prevent a concurrent registration from changing an unambiguous suffix mid-confirmation.
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy import text
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('hr_vehicle_intake'))"))


def save_vehicle(db, p, body, ident=None):
    require(p, write=True)
    data = body.model_dump(exclude={"expected_revision"}, exclude_unset=bool(ident))
    data["plate"] = normalize_plate(body.plate)
    if not PLATE.fullmatch(data["plate"]):
        raise bad_request("请输入完整的普通或新能源车牌号")
    lock_fleet(db)
    if body.keeper_id is None and ident is None:
        raise bad_request("请选择车辆责任人")
    if body.keeper_id is not None and not db.scalar(hr_service.visible_user_ids(p).where(
            SysUser.id == body.keeper_id, SysUser.status == 1)):
        raise forbidden("请在当前授权范围内选择在职责任人")
    if ident is None:
        v = Vehicle()
        db.add(v)
    else:
        v = vehicle(db, p, ident, lock=True)
        check_revision(v, body.expected_revision)
        if v.keeper_id is not None and body.keeper_id is None:
            raise bad_request("请选择在职责任人")
        if v.plate != data["plate"] and (v.intake_data or db.scalar(select(Event.id).where(
                Event.vehicle_id == ident).limit(1))):
            raise conflict("已有行车记录，不能更换车牌，请停用旧档案并新建车辆")
        reading = data.get("odometer", v.odometer)
        if reading is None and v.odometer is not None:
            raise bad_request("不能清空已登记的里程")
        if reading is not None and reading < (db.scalar(select(func.max(Event.odometer)).where(
                Event.vehicle_id == ident)) or 0):
            raise bad_request("当前里程不能低于已登记的仪表读数")
        if v.intake_data:
            edited = set(v.intake_data.get("edited_fields", []))
            edited.update(k for k, value in data.items() if getattr(v, k) != value)
            v.intake_data = {**v.intake_data, "edited_fields": sorted(edited)}
        v.revision += 1
    for key, value in data.items():
        setattr(v, key, value)
    _flush(db, "无法保存此车牌，请核对是否已有车辆档案")
    return v


def event(db, p, ident):
    require(p)
    e = db.get(Event, ident)
    if not e:
        raise not_found("车辆明细")
    vehicle(db, p, e.vehicle_id)
    return e


def event_info(db, e, v, counted=True):
    u = db.get(SysUser, e.created_by)
    return {**{k: getattr(e,k) for k in ("id","vehicle_id","kind","occurred_on","odometer","amount",
            "liters","station","fuel_type","category","note","source_sp_no","revision")},
            "plate":v.plate, "operator": u.name if u else "", "counted": counted}


def _validate_event(body):
    if body.occurred_on > today():
        raise bad_request("实际发生日期不能晚于今天")
    if body.kind == "mileage" and (body.odometer is None or body.amount or body.source_sp_no):
        raise bad_request("里程登记须填写仪表读数，不能关联费用或审批")
    if body.kind == "fuel" and not body.liters:
        raise bad_request("加油记录须填写实际加油升数")
    if body.kind not in {"service", "mileage"} and body.amount <= 0:
        raise bad_request("请填写大于零的实际金额")
    if body.kind != "fuel" and (body.liters or body.station or body.fuel_type):
        raise bad_request("仅加油明细可填写升数、油品和加油站")
    if body.kind != "service" and (body.service_due or body.next_service_km):
        raise bad_request("仅保养记录可更新下次保养计划")
    if body.service_due and body.service_due <= body.occurred_on:
        raise bad_request("下次保养日期应在本次保养之后")


def save_event(db, p, body, vehicle_id=None, event_id=None):
    from app.services import vehicle_report as report
    require(p, write=True)
    _validate_event(body)
    lock_fleet(db)
    if event_id:
        vehicle_id = event(db, p, event_id).vehicle_id
    v = vehicle(db, p, vehicle_id, lock=True)
    if not event_id and not v.active:
        raise conflict("车辆已停用，请启用后再登记")
    source = body.source_sp_no or None
    data = body.model_dump(exclude={"expected_revision", "request_id", "service_due", "next_service_km"})
    data.update(source_sp_no=source, category=body.category or KINDS[body.kind])
    if event_id:
        e = db.scalar(select(Event).where(Event.id == event_id).with_for_update().execution_options(populate_existing=True))
        check_revision(e, body.expected_revision)
        if e.source_sp_no != source or e.kind != body.kind:
            raise conflict("原记录的类别和审批来源不可更改")
        if body.service_due or body.next_service_km:
            raise bad_request("请在车辆档案中调整保养计划")
    else:
        key = hashlib.sha256(f"{p.id}:{body.request_id}".encode()).hexdigest() if body.request_id else None
        # 当次填报的下次保养计划是请求的一部分。即使之后档案调整也能准确区分重放和改填。
        data.update(planned_date=body.service_due, planned_km=body.next_service_km)
        old = db.scalar(select(Event).where(Event.request_key == key)) if key else None
        if old:
            if old.vehicle_id != vehicle_id or any(getattr(old,k) != val for k,val in data.items()):
                raise conflict("该请求已处理，请核对原记录")
            return old
        e = Event(vehicle_id=vehicle_id, created_by=p.id, request_key=key)
    if source:
        report.check_source(db,p,v,body,event_id)
    reading = body.odometer
    if reading is not None:
        previous, subsequent = db.execute(select(
            func.max(Event.odometer).filter(Event.occurred_on < body.occurred_on),
            func.min(Event.odometer).filter(Event.occurred_on > body.occurred_on)
        ).where(Event.vehicle_id == vehicle_id, Event.id != event_id)).one()
        if previous is not None and reading < previous or subsequent is not None and reading > subsequent:
            raise bad_request("仪表读数与前后记录不符，请核对日期和里程")
        if event_id and e.odometer == v.odometer and reading < v.odometer:
            other = db.scalar(select(func.max(Event.odometer)).where(Event.vehicle_id == v.id, Event.id != event_id))
            v.odometer = max(reading, other or 0)
        else:
            v.odometer = max(v.odometer or 0, reading)
    if body.next_service_km and v.odometer is not None and body.next_service_km <= v.odometer:
        raise bad_request("下次保养里程应大于当前里程")
    if not event_id:
        if body.service_due:
            v.service_due = body.service_due
        if body.next_service_km:
            v.next_service_km = body.next_service_km
        db.add(e)
    else:
        e.revision += 1
    for key, value in data.items():
        setattr(e, key, value)
    v.revision += 1
    _flush(db, "该审批或请求已有实录，请刷新后核对")
    return e
