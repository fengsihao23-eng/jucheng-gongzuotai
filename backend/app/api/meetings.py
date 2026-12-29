"""Cloud shared meeting library for the workbench."""
from datetime import datetime

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.db import get_db
from app.core.deps import get_principal
from app.core.response import ok
from app.models import SysDepartment, SysUser
from app.services import meeting_service as service

router = APIRouter(prefix="/meetings", tags=["共享会议库"])


class MeetingIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    started_at: datetime | None = None
    duration_seconds: int = Field(default=0, ge=0, le=86400)
    visibility: str = "company"
    department_ids: list[int] = Field(default_factory=list, max_length=100)
    member_ids: list[int] = Field(default_factory=list, max_length=500)
    transcript: str = Field(default="", max_length=500000)
    summary: str = Field(default="", max_length=100000)
    action_items: list[dict] = Field(default_factory=list, max_length=200)
    source: str = Field(default="workbench", max_length=24)
    metadata: dict = Field(default_factory=dict)


class MeetingPatch(BaseModel):
    summary: str | None = Field(default=None, max_length=100000)
    transcript: str | None = Field(default=None, max_length=500000)
    action_items: list[dict] | None = Field(default=None, max_length=200)
    expected_revision: int | None = Field(default=None, ge=1)


@router.get("")
def listing(q: str = "", limit: int = 50, p=Depends(get_principal), db=Depends(get_db)):
    return ok(service.listing(db, p, q, limit))


@router.get("/options")
def options(p=Depends(get_principal), db=Depends(get_db)):
    return ok({"departments": [{"id": d.id, "name": d.name} for d in db.scalars(select(SysDepartment).order_by(SysDepartment.name))],
               "users": [{"id": u.id, "name": u.name, "department_id": u.department_id,
                           "department": u.department.name if u.department else ""}
                          for u in db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.is_deleted.is_(False)).order_by(SysUser.name))]})


@router.post("")
def create(body: MeetingIn, p=Depends(get_principal), db=Depends(get_db)):
    row = service.create(db, p, **body.model_dump())
    db.commit()
    return ok(service.view(db, row))


@router.get("/{meeting_id}")
def detail(meeting_id: int, p=Depends(get_principal), db=Depends(get_db)):
    return ok(service.view(db, service.get(db, p, meeting_id)))


@router.patch("/{meeting_id}")
def patch(meeting_id: int, body: MeetingPatch, p=Depends(get_principal), db=Depends(get_db)):
    row = service.update(db, p, meeting_id, **body.model_dump())
    db.commit()
    return ok(service.view(db, row))


@router.post("/{meeting_id}/audio")
def audio(meeting_id: int, file: UploadFile = File(...), p=Depends(get_principal), db=Depends(get_db)):
    payload = file.file.read(200 * 1024 * 1024 + 1)
    row = service.attach_audio(db, p, meeting_id, payload, file.filename or "meeting-audio",
                               file.content_type or "application/octet-stream")
    db.commit()
    return ok(service.view(db, row))


@router.post("/{meeting_id}/analyze")
def analyze(meeting_id: int, p=Depends(get_principal), db=Depends(get_db)):
    row = service.analyze(db, p, meeting_id)
    db.commit()
    return ok(service.view(db, row))
