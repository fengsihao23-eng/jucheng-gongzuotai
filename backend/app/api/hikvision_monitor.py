from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, PositiveInt
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import Principal, client_ip, require_menu
from app.core.response import ok
from app.services import hikvision_monitor as monitor
from app.services.hikvision_workbook import build_workbook

router = APIRouter(prefix="/technical-orders/hikvision", tags=["海康视频巡检"])
Access = Depends(require_menu("technical_orders"))
PRIVATE = {"Cache-Control": "private, no-store"}


class ParticipantIn(BaseModel):
    user_id: PositiveInt


@router.get("")
def dashboard(p: Principal = Access, db: Session = Depends(get_db)):
    return ok(monitor.overview(db, p), headers=PRIVATE)


@router.get("/records")
def records(
    category: Literal["current", "history", "unrecorded"] = "current",
    kind: Literal["camera", "encoder"] | None = None,
    keyword: str = Query(default="", max_length=100),
    page: int = Query(default=1, ge=1, le=50_000),
    size: int = Query(default=20, ge=1, le=100),
    p: Principal = Access, db: Session = Depends(get_db),
):
    return ok(monitor.detail(db, p, category, kind, keyword.strip(), page, size), headers=PRIVATE)


@router.get("/report.xlsx")
def workbook(p: Principal = Access, db: Session = Depends(get_db)):
    monitor.require_view(db, p)
    with db.get_bind().connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        with Session(bind=connection) as snapshot:
            monitor.require_view(snapshot, p)
            data = build_workbook(snapshot)
    return Response(
        data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={**PRIVATE, "Content-Disposition": "attachment; filename*=UTF-8''" + quote("海康离线巡检.xlsx")},
    )


@router.get("/participants")
def participants(p: Principal = Access, db: Session = Depends(get_db)):
    return ok(monitor.participants(db, p), headers=PRIVATE)


@router.get("/participant-options")
def participant_options(keyword: str = Query(default="", max_length=64), p: Principal = Access,
                        db: Session = Depends(get_db)):
    return ok(monitor.candidates(db, p, keyword), headers=PRIVATE)


@router.post("/participants")
def add_participant(body: ParticipantIn, request: Request, p: Principal = Access, db: Session = Depends(get_db)):
    monitor.change_participant(db, p, body.user_id, add=True, ip=client_ip(request))
    db.commit()
    return ok(headers=PRIVATE)


@router.delete("/participants/{user_id}")
def remove_participant(request: Request, user_id: int = Path(gt=0, lt=10**18), p: Principal = Access,
                       db: Session = Depends(get_db)):
    monitor.change_participant(db, p, user_id, add=False, ip=client_ip(request))
    db.commit()
    return ok(headers=PRIVATE)
