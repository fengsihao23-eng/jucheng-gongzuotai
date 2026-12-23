"""Sharing decisions are exclusively human-facing. No grants through generic assistant tools."""
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import Principal, require_menu, require_recent_login
from app.core.response import ok, forbidden
from app.models import SysNotify
from app.services import kb_policy, kb_sharing as sharing, notify_service

router = APIRouter(tags=["知识共享"])
User = Depends(require_menu("kb"))
Admin = Depends(require_menu("admin"))
DB = Depends(get_db)
PRIVATE = {"Cache-Control":"private, no-store"}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Setting(Input):
    enabled: StrictBool
    version: int = Field(ge=0, strict=True)


class ShareIn(Input):
    department_code: str = Field(min_length=1, max_length=8)
    recipient_id: int | None = Field(None, gt=0, strict=True)
    topic: str = Field(min_length=1, max_length=120)
    purpose: str = Field(min_length=1, max_length=300)
    assistant: StrictBool = False


class Selection(Input):
    id: int = Field(gt=0, strict=True)
    revision: str = Field(pattern="^[0-9a-f]{64}$")


class Decision(Input):
    version: int = Field(ge=1, strict=True)
    action: Literal["approve", "reject", "cancel", "revoke"]
    days: int = Field(7, ge=1, le=30, strict=True)
    documents: list[Selection] = Field(default_factory=list, max_length=10)
    assistant: StrictBool | None = None
    note: str = Field("", max_length=300)


@router.get("/admin/kb-import-review")
def policy(p: Principal = Admin, db: Session = DB):
    if not p.is_admin:
        raise forbidden("需要管理员权限")
    return ok(kb_policy.view(db), headers=PRIVATE)


@router.put("/admin/kb-import-review")
def update_policy(request: Request, body: Setting, p: Principal = Admin, db: Session = DB):
    if not p.is_admin:
        raise forbidden("需要管理员权限")
    require_recent_login(request)
    result = kb_policy.set_enabled(db, p, body.enabled, body.version)
    db.commit()
    return ok(result, headers=PRIVATE)


@router.get("/kb/sharing")
def requests(p: Principal = User, db: Session = DB):
    return ok(sharing.listing(db, p), headers=PRIVATE)


def _save(db, item, tasks):
    ids = list(db.scalars(select(SysNotify.id).where(SysNotify.ref_type == sharing.REF,
        SysNotify.ref_id == f"{item['id']}:{item['version']}", SysNotify.channel == "wecom_app",
        SysNotify.send_status == 0)))
    db.commit()
    if ids:
        tasks.add_task(notify_service.deliver_committed, ids)
    return ok(item, headers=PRIVATE)


@router.post("/kb/sharing")
def create(body: ShareIn, tasks: BackgroundTasks, p: Principal = User, db: Session = DB):
    return _save(db, sharing.create(db, p, **body.model_dump()), tasks)


@router.get("/kb/sharing/{request_id}/choices")
def choices(request_id: int, q: str = Query("", max_length=100), p: Principal = User, db: Session = DB):
    return ok({"items":sharing.choices(db, p, request_id, q)}, headers=PRIVATE)


@router.post("/kb/sharing/{request_id}/decision")
def decision(request_id: int, body: Decision, tasks: BackgroundTasks, p: Principal = User, db: Session = DB):
    return _save(db, sharing.decide(db, p, request_id, **body.model_dump()), tasks)


@router.get("/kb/sharing/{request_id}/documents/{doc_id}")
def read(request_id: int, doc_id: int, p: Principal = User, db: Session = DB):
    return ok(sharing.read(db, p, request_id, doc_id), headers=PRIVATE)
