"""小聚只为本人可操作的车辆准备确认卡，历史回执也按当前范围复核。"""
from pydantic import ValidationError
from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.response import bad_request, forbidden, conflict
from app.models import HrVehicle as Vehicle
from app.services import vehicle_service as svc, vehicle_report


def references(op, data):
    if not isinstance(data,dict):
        return set()
    result = {item["id"] for item in data.get("vehicles", []) if item.get("id")}
    if data.get("vehicle_id"):
        result.add(data["vehicle_id"])
    if op in {"vehicles.create_vehicle","vehicles.update_vehicle","vehicles.vehicle_detail"} and data.get("id"):
        result.add(data["id"])
    return result


def recheck(user_id, ids):
    if not ids:
        return
    from app.services.xiaoju_business import principal
    p = principal(user_id)
    with SessionLocal() as db:
        q = svc.visible(db,p).where(Vehicle.id.in_(ids)).with_only_columns(Vehicle.id)
        if set(ids) != set(db.scalars(q)):
            raise forbidden("车辆权限已变化，请重新查询")


def targets(db, p, op, request):
    path, values = request["path"], request["body"]
    svc.require(p, write=True, company=op == "vehicles.link_approval")
    try:
        if op == "vehicles.link_approval":
            body = svc.Association.model_validate(values)
            record, _ = vehicle_report._approval(db,p,path["sp_no"])
            if record["revision"] != body.expected_revision:
                raise conflict("审批已变化，请重新核对")
            v = svc.vehicle(db,p,body.vehicle_id) if body.vehicle_id else None
            return {"审批单":record["sp_no"],"用途":record["category"],"关联车辆":v.plate if v else "恢复自动匹配"}
        if op in {"vehicles.add_event", "vehicles.update_event"}:
            body = svc.EventIn.model_validate(values)
            svc._validate_event(body)
            if op == "vehicles.update_event":
                event = svc.event(db,p,path["event_id"])
                vehicle_report.one_event(db,p,event)
                svc.check_revision(event,body.expected_revision)
                if event.kind != body.kind or event.source_sp_no != (body.source_sp_no or None):
                    raise bad_request("请保留原记录类别和来源")
                v = svc.vehicle(db,p,event.vehicle_id)
            else:
                v = svc.vehicle(db,p,path["vehicle_id"])
                if not v.active:
                    raise bad_request("车辆已停用")
            if body.source_sp_no:
                vehicle_report.check_source(db,p,v,body,path.get("event_id"),lock=False)
            result = {"车辆":v.plate, "记录":svc.KINDS[body.kind], "日期":body.occurred_on.isoformat()}
            for field,key in [("金额（元）","amount"),("实加（升）","liters"),("里程（公里）","odometer"),
                              ("下次保养日期","service_due"),("下次保养里程","next_service_km"),("审批单","source_sp_no")]:
                if getattr(body,key) is not None:
                    result[field] = str(getattr(body,key))
            return result
        body = svc.VehicleIn.model_validate(values)
        if not svc.PLATE.fullmatch(svc.normalize_plate(body.plate)):
            raise bad_request("请提供完整车牌")
        keeper = next((k for k in svc.keeper_options(db,p) if k["id"] == body.keeper_id),None)
        if not keeper:
            raise forbidden("请在当前授权范围内选择车辆责任人")
        if op == "vehicles.update_vehicle":
            svc.check_revision(svc.vehicle(db,p,path["vehicle_id"]), body.expected_revision)
        return {"车牌":body.plate, "责任人":keeper["name"], "部门":keeper["dept_name"]}
    except ValidationError:
        raise bad_request("请核对车牌、里程、金额与日期格式") from None
