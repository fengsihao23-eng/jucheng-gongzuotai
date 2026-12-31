"""项目利润 · 项目经营报表。所有接口按当前项目范围重新鉴权。"""
from datetime import date as Day
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deletion import DeletionIn, NO_STORE, verify_deletion
from app.core.deps import Principal, client_ip, require_section
from app.core.response import forbidden, ok
from app.core.timeutil import today
from app.services import operating_entries as entries, operating_report as service, operating_review
from app.services import profit_mirror
from app.services.operating_projects import Directory

router = APIRouter(prefix="/reports/profit/operating", tags=["项目经营报表"])
PrincipalDep = Annotated[Principal, Depends(require_section("profit", "operating", "management", "review"))]
ManageDep = Annotated[Principal, Depends(require_section("profit", "management"))]
ReviewDep = Annotated[Principal, Depends(require_section("profit", "review"))]
DB = Annotated[Session, Depends(get_db)]
ProjectKey = Annotated[str, Query(min_length=1, max_length=80)]
Year = Annotated[int, Query(ge=2000, le=2099)]


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: Day = Field(ge=Day(2000, 1, 1), le=Day(2099, 12, 31))
    metric: str = Field(max_length=24)
    amount: Decimal = Field(max_digits=14, decimal_places=2, allow_inf_nan=False)
    note: str = Field(default="", max_length=200)


@router.get("/source-feed", include_in_schema=False)
def source_feed(request: Request, db: DB):
    return ok(profit_mirror.feed(db, request.headers.get("X-Profit-Feed-Key", "")), headers=NO_STORE)


@router.get("/projects")
def projects(p: PrincipalDep, db: DB):
    directory = Directory(db, p, reading=True)
    return ok({"projects": [proj.brief() for proj in directory.projects.values()], "year": today().year,
               "metrics": service.LABELS, "writable": [k for k in service.LABELS if p.can(service.permission(k))],
               "deletable": [k for k in service.LABELS if p.can_delete(service.permission(k))]}, headers=NO_STORE)


@router.get("")
def statement(project: ProjectKey, year: Year, p: PrincipalDep, db: DB, details: bool = False,
              view: Literal["operating", "review"] = "operating"):
    section = "management" if details else view
    if not p.has_section("profit", section):
        raise forbidden("未开通对应的项目经营功能")
    directory = Directory(db, p, reading=section == "operating")
    selected = directory.require(project)
    result = service.report(db, p, directory, selected, year, details=details)
    if selected.report_only or not p.has_section("profit", "review"):
        result["reconciliation"] = [{k: entry[k] for k in ("revision", "stale")} for entry in result["reconciliation"]]
    return ok(result, headers=NO_STORE)


@router.get("/template")
def template(project: ProjectKey, year: Year, p: ReviewDep, db: DB):
    entries.require_upload(p)
    selected = Directory(db, p).require(project)
    name = quote(f"{year}年-{selected.name[:48]}-工资社保与税费.xlsx", safe="")
    return Response(entries.template(selected, year), headers={**NO_STORE,
                    "Content-Disposition": f"attachment; filename*=UTF-8''{name}"},
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/reconcile")
def reconcile(request: Request, project: ProjectKey, year: Year, body: operating_review.ReviewIn,
              p: ReviewDep, db: DB):
    directory = Directory(db, p)
    result = operating_review.reconcile(db, p, directory, directory.require(project), year, body, client_ip(request))
    return ok(result, headers=NO_STORE)


@router.post("/upload")
def upload(request: Request, project: ProjectKey, year: Year, file: UploadFile, p: ReviewDep, db: DB,
           preview: Annotated[str, Form(pattern="^([0-9a-f]{64})?$")] = ""):
    entries.require_upload(p)
    selected = Directory(db, p).require(project)
    return ok(entries.upload(db, p, selected, year, file.file.read(entries.MAX_BYTES + 1),
                             preview, client_ip(request)), headers=NO_STORE)


@router.post("/entries")
def create(request: Request, project: ProjectKey, body: Entry, p: ManageDep, db: DB):
    return ok(entries.create(db, p, Directory(db, p).require(project), body, client_ip(request)))


@router.delete("/entries/{key}")
def delete(request: Request, project: ProjectKey, year: Year, key: str, body: DeletionIn, p: ManageDep, db: DB):
    directory = Directory(db, p)
    selected = directory.require(project)
    verify_deletion(db, body)
    entries.change(db, p, directory, selected, year, key, client_ip(request))
    return ok()


@router.post("/entries/{key}/assign")
def assign(request: Request, project: ProjectKey, year: Year, key: str, metric: str, p: ManageDep, db: DB):
    directory = Directory(db, p)
    entries.assign(db, p, directory, directory.require(project), year, key, metric, client_ip(request))
    return ok()


@router.post("/entries/{key}/restore")
def restore(request: Request, project: ProjectKey, year: Year, key: str, p: ManageDep, db: DB):
    directory = Directory(db, p)
    entries.change(db, p, directory, directory.require(project), year, key, client_ip(request), restore=True)
    return ok()
