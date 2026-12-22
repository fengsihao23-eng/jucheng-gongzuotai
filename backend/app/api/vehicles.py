"""人事中心车辆管理。所有接口按本人权限返回，写操作复用工作台身份及操作审计。"""
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.api.hr import _access
from app.core.audit import log_op
from app.core.db import get_db
from app.core.deps import Principal, client_ip
from app.core.response import ok
from app.services import vehicle_intake, vehicle_service as svc, vehicle_report as report

router = APIRouter(prefix="/hr/vehicles", tags=["车辆管理"])
Read = _access("vehicles")
Write = _access("vehicles","hr:write")
Match = _access("vehicles","hr:write",company=True)
DB = Depends(get_db)


@router.get("")
def dashboard(start: date | None = None, end: date | None = None, vehicle_id: int | None = None,
              p: Principal = Read, db: Session = DB):
    return ok(report.dashboard(db,p,start,end,vehicle_id))


@router.get("/export")
def export_vehicle(request: Request, start: date | None = None, end: date | None = None,
                   vehicle_id: int | None = None, p: Principal = Read, db: Session = DB):
    from app.services.vehicle_export import workbook
    result = report.dashboard(db,p,start,end,vehicle_id)
    content = workbook(result,vehicle_id)
    log_op(db,p.id,"hr.vehicle.export","hr_vehicle",vehicle_id,
           after={"start":result["start"],"end":result["end"]},ip=client_ip(request))
    db.commit()
    filename = quote(f'车辆统计_{result["start"]}_{result["end"]}.xlsx')
    return Response(content,media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":"attachment; filename*=UTF-8''"+filename})


def _store_vehicle(db,p,request,body,ident=None):
    v = svc.save_vehicle(db,p,body,ident)
    log_op(db,p.id,"hr.vehicle.update" if ident else "hr.vehicle.create","hr_vehicle",v.id,
           after={"revision":v.revision, "active":v.active, "keeper_id":v.keeper_id},ip=client_ip(request))
    out=svc.describe(db,v)
    db.commit()
    return ok(out)


@router.post("")
def create_vehicle(body: svc.VehicleIn, request: Request, p: Principal = Write, db: Session = DB):
    return _store_vehicle(db,p,request,body)


@router.get("/events/{event_id}")
def event_detail(event_id: int, p: Principal = Read, db: Session = DB):
    e=svc.event(db,p,event_id)
    return ok(report.one_event(db,p,e))


def _store_event(db,p,request,body,vehicle_id=None,event_id=None):
    e=svc.save_event(db,p,body,vehicle_id,event_id)
    log_op(db,p.id,"hr.vehicle.event.update" if event_id else "hr.vehicle.event.create",
           "hr_vehicle_event",e.id,after={"revision":e.revision,"kind":e.kind,"vehicle_id":e.vehicle_id},
           ip=client_ip(request))
    out=report.one_event(db,p,e)
    db.commit()
    return ok(out)


@router.put("/events/{event_id}")
def update_event(event_id:int, body:svc.EventIn, request:Request, p:Principal=Write, db:Session=DB):
    return _store_event(db,p,request,body,event_id=event_id)


@router.get("/approvals/{sp_no}")
def approval_detail(sp_no:str, p:Principal=Read, db:Session=DB):
    return ok(report._approval(db,p,sp_no)[0])


@router.put("/approvals/{sp_no}")
def link_approval(sp_no:str, body:svc.Association, request:Request, p:Principal=Match, db:Session=DB):
    out=report.link_approval(db,p,sp_no,body)
    log_op(db,p.id,"hr.vehicle.link","hr_vehicle_approval",sp_no,
           after={"vehicle_id":out["vehicle_id"],"match":out["match"]},ip=client_ip(request))
    db.commit()
    return ok(out)


@router.get("/intake")
def intake(p: Principal = Match, db: Session = DB):
    return ok(vehicle_intake.review(db, p))


@router.get("/intake/summary")
def intake_summary(p: Principal = Match, db: Session = DB):
    result = vehicle_intake.review(db, p)
    groups = result.pop("groups")
    return ok({**result, "incomplete": sum(g["kind"] == "profile" for g in groups)})


@router.post("/intake/run")
def run_intake(p: Principal = Match, db: Session = DB):
    result = vehicle_intake.organize(db, p)
    plan = vehicle_intake.review(db, p, created=result["created"])
    log_op(db, p.id, "hr.vehicle.intake.run", "hr_vehicle", after=result)
    db.commit()
    return ok(plan)


@router.post("/intake/confirm")
def confirm_intake(body: vehicle_intake.Confirmation, p: Principal = Match, db: Session = DB):
    result = vehicle_intake.confirm(db, p, body)
    db.commit()
    return ok(result)


@router.get("/{vehicle_id}")
def vehicle_detail(vehicle_id:int, p:Principal=Read, db:Session=DB):
    return ok(svc.describe(db, svc.vehicle(db,p,vehicle_id)))


@router.put("/{vehicle_id}")
def update_vehicle(vehicle_id:int, body:svc.VehicleIn, request:Request, p:Principal=Write, db:Session=DB):
    return _store_vehicle(db,p,request,body,vehicle_id)


@router.post("/{vehicle_id}/events")
def add_event(vehicle_id:int, body:svc.EventIn, request:Request, p:Principal=Write, db:Session=DB):
    return _store_event(db,p,request,body,vehicle_id=vehicle_id)
