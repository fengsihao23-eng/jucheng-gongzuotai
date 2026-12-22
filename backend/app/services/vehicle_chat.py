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


def organize_request(tools, p, message):
    """只响应本人本轮直接指令。模型和附件不能发起整理或批准核对卡。"""
    import re
    from app.core.audit import log_op
    from app.services import vehicle_intake, xiaoju_business, xiaoju_service

    text = re.sub(r"[ \t]", "", message)
    command = re.fullmatch(
        r"(?:小聚[，,]?)?(?:请|麻烦)?(?:帮我|帮忙)?(?:根据|按|用)?(?:以前的|历史的?|过去的)?"
        r"(?:(?:用车申请|用车|行政费用|加油|审批|记录|和|及|、|，|,)){0,16}"
        r"(?:自动|智能)?(?:整理|建立|补齐|补建)(?:一下)?(?:公司)?车辆档案(?:并关联审批)?[。！!]?", text)
    query = re.fullmatch(r"(?:请|帮我)?(?:查一下|看一下|查询|查看)?车辆档案(?:整理结果|补充进度|待核对情况|整理进度)[？?。]?", text)
    if not command and not query:
        return None
    if not tools.task_id or tools.user_id != p.id or tools.intent != message or tools.independent or tools.combined:
        raise forbidden("请在公司业务模式中单独发起车辆档案整理")
    op = "vehicles.intake_summary"
    xiaoju_business.current_operation(op, p.id)
    prefix = ""
    if command:
        if not tools.allow_writes:
            raise forbidden("本次对话为只读，未执行车辆整理")
        with SessionLocal() as db:
            result = vehicle_intake.organize(db, p)
            task = xiaoju_service._load(xiaoju_service.task_root(), tools.task_id)
            if (task.get("user_id") != p.id or task.get("source_mode") != "business" or task.get("cancel_requested")
                    or task.get("state") != "running" or task.get("action") != "prompt" or task.get("continued_from")
                    or task.get("attachment_ids")):
                raise forbidden("本轮整理已停止，未保存档案")
            xiaoju_business.current_operation(op, p.id)
            log_op(db, p.id, "hr.vehicle.intake.chat", "hr_vehicle", after=result)
            db.commit()
        prefix = f"核对了 {result['approved']} 笔已通过审批，本次新建 {result['created']} 辆车的档案。"
    summary = tools.business.execute(op, {})["data"]
    tools.links.append({"label": "查看车辆档案与核对卡", "path": "/hr?tab=vehicles"})
    return ("succeeded", f"{prefix}已自动建档 {summary['auto_total']} 辆，已关联 {summary['linked']} 笔审批。"
            f"还有 {summary['incomplete']} 辆车的资料待补充，{summary['unresolved']} 笔审批待核对。")
