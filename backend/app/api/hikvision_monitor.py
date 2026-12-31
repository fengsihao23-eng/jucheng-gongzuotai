import re
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PositiveInt, StrictBool, StringConstraints, ValidationError, model_validator
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.audit import log_op
from app.core.db import SessionLocal, get_db
from app.core.deps import Principal, client_ip, require_section
from app.core.response import BizError, bad_request, forbidden, ok, page_data
from app.services import hikvision_collector as collector, hikvision_monitor as monitor, notify_service
from app.services.hikvision_workbook import build_workbook
from app.services.hikvision_school_rows import duration_notice, school_rows

router = APIRouter(prefix="/technical-orders/hikvision", tags=["一键报警无人值守"])
Access = Depends(require_section("technical_orders", "hikvision"))
PRIVATE = {"Cache-Control": "private, no-store"}


class ParticipantIn(BaseModel):
    user_id: PositiveInt


class IncidentClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claimed: StrictBool
    expected_claimed_at: AwareDatetime | None = None


class IncidentWorkflowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: Literal["ordered", "claimed", "recovered"]
    value: StrictBool


class IncidentWorkflowBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incident_ids: list[PositiveInt] = Field(min_length=1, max_length=500)
    status: Literal["ordered", "un_ordered", "claimed", "unclaimed", "recovered", "unrecovered"]
    expected_recovery_at: AwareDatetime | None = None


Token = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]


class CollectorEnrollment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pairing_code: Token
    token: Token
    installation_id: Token
    computer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class DeviceReading(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=160)
    name: str = Field(max_length=300)
    region: str = Field(max_length=400)
    ip: str = Field(max_length=100)
    online: str = Field(max_length=16)
    recording: str = Field(default="", max_length=16)
    collectedAt: str = Field(default="", max_length=80)
    statusDurationTime: str = Field(default="", max_length=64)
    chgTimeStr: str = Field(default="", max_length=48)


class FeedReading(BaseModel):
    model_config = ConfigDict(extra="forbid")
    records: list[DeviceReading] | None = Field(default=None, max_length=50_000)
    error: str | None = Field(default=None, min_length=1, max_length=240)

    @model_validator(mode="after")
    def complete(self):
        if (self.records is None) == (self.error is None):
            raise ValueError("each feed must contain records or an error")
        return self


class PatrolUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sequence: int = Field(strict=True, gt=0, le=2**63 - 1)
    captured_at: AwareDatetime
    camera: FeedReading
    encoder: FeedReading
    unrecorded: FeedReading


async def read_collector_body(request, model, limit):
    header = request.headers.get("content-length")
    if header is not None and (not header.isdecimal() or len(header) > 12 or int(header) > limit):
        raise BizError(41301, "巡检请求过大")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise BizError(41301, "巡检请求过大")
        body.extend(chunk)
    try:
        return model.model_validate_json(bytes(body))
    except ValidationError:
        raise bad_request("巡检数据格式无效") from None


@router.get("")
def dashboard(p: Principal = Access, db: Session = Depends(get_db)):
    return ok({**monitor.overview(db, p), "collector": collector.status(db)}, headers=PRIVATE)


@router.post("/collector/pairing")
def pairing(request: Request, p: Principal = Access, db: Session = Depends(get_db)):
    monitor._require_manage(db, p)
    result = collector.issue_pairing(db)
    log_op(db, p.id, "hikvision_pairing", "hikvision_collector", 1, ip=client_ip(request))
    db.commit()
    return ok(result, headers=PRIVATE)


@router.delete("/collector/pairing")
def revoke_collector(request: Request, p: Principal = Access, db: Session = Depends(get_db)):
    monitor._require_manage(db, p)
    collector.revoke(db)
    log_op(db, p.id, "hikvision_revoke_collector", "hikvision_collector", 1, ip=client_ip(request))
    db.commit()
    return ok(headers=PRIVATE)


@router.post("/collector/enroll")
async def enroll_collector(request: Request):
    enrollment = await read_collector_body(request, CollectorEnrollment, 4096)

    def register():
        with SessionLocal() as db:
            result = collector.enroll(db, **enrollment.model_dump())
            db.commit()
            return result

    return ok(await run_in_threadpool(register), headers=PRIVATE)


@router.post("/collector/upload")
async def receive_patrol(request: Request, background: BackgroundTasks):
    token = request.headers.get("X-Hikvision-Collector", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise forbidden("巡检电脑尚未接入或已被撤销")

    def verify_token():
        with SessionLocal() as db:
            collector.authorize(db, token)

    await run_in_threadpool(verify_token)
    report = await read_collector_body(request, PatrolUpload, 24 * 1024 * 1024)

    def save():
        with SessionLocal() as db:
            feeds = {kind: getattr(report, kind).model_dump(exclude_none=True) for kind in monitor.LABELS}
            result, notices = collector.accept(db, token, report.sequence, report.captured_at, feeds)
            db.commit()
            return result, notices

    result, notices = await run_in_threadpool(save)
    if notices:
        background.add_task(notify_service.deliver_committed, notices)
    return ok(result, headers=PRIVATE)


def school_filters(
    category: Literal["all", "current", "history", "unrecorded"] = "all",
    claim: Literal["ordered", "un_ordered", "claimed", "unclaimed", "recovered", "unrecovered"] | None = None,
    device_type: Literal["camera", "recorder", "alarm_box"] | None = None,
    keyword: str = Query(default="", max_length=100),
):
    return dict(category=category, claim=claim or "", device_type=device_type or "", keyword=keyword.strip())


@router.get("/schools")
def schools(
    filters: dict = Depends(school_filters),
    page: int = Query(default=1, ge=1, le=50_000),
    size: int = Query(default=20, ge=1, le=100),
    p: Principal = Access, db: Session = Depends(get_db),
):
    monitor.require_view(db, p)
    rows = school_rows(db, p=p, **filters)
    return ok(page_data(rows[(page - 1) * size:page * size], len(rows), page, size,
                        duration_notice=duration_notice(rows)), headers=PRIVATE)


@router.get("/records")
def records(
    category: Literal["all", "current", "history", "unrecorded"] = "all",
    kind: Literal["camera", "encoder"] | None = None,
    claim: Literal["ordered", "un_ordered", "claimed", "unclaimed", "recovered", "unrecovered"] | None = None,
    device_type: Literal["camera", "recorder", "alarm_box"] | None = None,
    keyword: str = Query(default="", max_length=100),
    page: int = Query(default=1, ge=1, le=50_000),
    size: int = Query(default=20, ge=1, le=100),
    p: Principal = Access, db: Session = Depends(get_db),
):
    return ok(monitor.detail(db, p, category, kind, keyword.strip(), page, size,
                             claim or "", device_type or ""), headers=PRIVATE)


@router.patch("/records/{incident_id}/claim")
def claim_record(body: IncidentClaimIn, request: Request, incident_id: int = Path(gt=0, lt=10**18),
                 p: Principal = Access, db: Session = Depends(get_db)):
    result = monitor.change_incident_claim(db, p, incident_id, body.claimed, body.expected_claimed_at, client_ip(request))
    db.commit()
    return ok(result, headers=PRIVATE)


@router.patch("/records/workflow/batch")
def workflow_batch(body: IncidentWorkflowBatchIn, request: Request,
                   p: Principal = Access, db: Session = Depends(get_db)):
    result = monitor.change_incident_workflow_batch(
        db, p, body.incident_ids, body.status, client_ip(request), body.expected_recovery_at,
    )
    db.commit()
    return ok(result, headers=PRIVATE)


@router.patch("/records/{incident_id}/workflow")
def workflow_record(body: IncidentWorkflowIn, request: Request, incident_id: int = Path(gt=0, lt=10**18),
                    p: Principal = Access, db: Session = Depends(get_db)):
    result = monitor.change_incident_workflow(db, p, incident_id, body.field, body.value, client_ip(request))
    db.commit()
    return ok(result, headers=PRIVATE)


@router.get("/report.xlsx")
def workbook(filters: dict = Depends(school_filters), p: Principal = Access, db: Session = Depends(get_db)):
    monitor.require_view(db, p)
    with db.get_bind().connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        with Session(bind=connection) as snapshot:
            monitor.require_view(snapshot, p)
            data = build_workbook(snapshot, **filters)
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
