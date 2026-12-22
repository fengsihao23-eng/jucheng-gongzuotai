"""人事中心和小聚共用的员工档案核对单。"""
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import Principal, client_ip, require_menu
from app.core.response import bad_request, ok
from app.services import roster_cards as cards

router = APIRouter(prefix="/hr/roster", tags=["员工档案"])
HR = Depends(require_menu("hr"))


class Review(BaseModel):
    revision: str = Field(pattern=r"^[a-f0-9]{32}$")


class Changes(Review):
    rows: list[dict] = Field(min_length=1, max_length=1000)


class Decision(Review):
    approve: StrictBool


@router.post("/preview")
def roster_preview(file: list[UploadFile] | None = File(None), text: str = Form("", max_length=30000),
                   p: Principal = HR, db: Session = Depends(get_db)):
    from app.services import hr_roster
    hr_roster.require(p)
    if file and text.strip():
        raise bad_request("请每次提供一份文件或一段文字")
    if file:
        if len(file) > hr_roster.MAX_FILES:
            raise bad_request("请每次最多选择 20 份表格")
        files, remaining = [], hr_roster.MAX_TOTAL_BYTES
        for item in file:
            payload = item.file.read(min(hr_roster.MAX_BYTES, remaining) + 1)
            remaining -= len(payload)
            if remaining < 0 or len(payload) > hr_roster.MAX_BYTES:
                raise bad_request("单个文件不能超过 10 MB，合计不能超过 50 MB")
            files.append((item.filename or "", payload))
        return ok(cards.preview(db, p, files=files))
    return ok(cards.preview(db, p, text=text))


@router.get("/{ident}")
def roster_read(ident: str, p: Principal = HR, db: Session = Depends(get_db)):
    return ok(cards.view(db, p, ident))


@router.post("/{ident}/revise")
def roster_revise(ident: str, changes: Changes, p: Principal = HR, db: Session = Depends(get_db)):
    return ok(cards.revise(db, p, ident, changes.revision, changes.rows))


@router.post("/{ident}/confirm")
def roster_confirm(ident: str, decision: Decision, request: Request, p: Principal = HR, db: Session = Depends(get_db)):
    card, task_id = cards.confirm(db, p, ident, decision.revision, decision.approve, client_ip(request))
    if task_id:
        from app.services import xiaoju_service
        xiaoju_service.record_roster(task_id, p.id, card)
    return ok(card)
