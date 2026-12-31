"""项目利润 · 项目经营报表。所有接口按当前项目范围重新鉴权。"""
import base64
from datetime import date as Day
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, Form, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deletion import DeletionIn, NO_STORE, verify_deletion
from app.core.deps import Principal, client_ip, require_section
from app.core.response import bad_request, forbidden, ok
from app.core.timeutil import today
from app.services import operating_entries as entries, operating_report as service, operating_review
from app.services import operating_access as access, operating_link as link, profit_mirror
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
    if link.uses_primary(p):
        return link.request(p, "projects")
    directory = Directory(db, p, reading=True)
    return ok({"projects": [proj.brief() for proj in directory.projects.values()], "year": today().year,
               "all_statements": access.all_statements(p),
               "metrics": service.LABELS, "writable": [k for k in service.LABELS if access.writable(p, k)],
               "deletable": [k for k in service.LABELS if p.can_delete(service.permission(k))]}, headers=NO_STORE)


@router.get("")
def statement(project: ProjectKey, year: Year, p: PrincipalDep, db: DB, details: bool = False,
              view: Literal["operating", "review"] = "operating"):
    section = "management" if details else view
    if not p.has_section("profit", section):
        raise forbidden("未开通对应的项目经营功能")
    if link.uses_primary(p):
        return link.request(p, "statement", project=project, year=year, details=details, view=view)
    directory = Directory(db, p, reading=section == "operating")
    selected = directory.require(project)
    result = service.report(db, p, directory, selected, year, details=details)
    if selected.report_only or not p.has_section("profit", "review"):
        result["reconciliation"] = [{k: entry[k] for k in ("revision", "stale")} for entry in result["reconciliation"]]
    return ok(result, headers=NO_STORE)


@router.get("/template")
def template(project: ProjectKey, year: Year, p: ReviewDep, db: DB):
    entries.require_upload(p)
    if link.uses_primary(p):
        return link.request(p, "template", project=project, year=year)
    selected = Directory(db, p).require(project)
    name = quote(f"{year}年-{selected.name[:48]}-工资社保与税费.xlsx", safe="")
    return Response(entries.template(selected, year), headers={**NO_STORE,
                    "Content-Disposition": f"attachment; filename*=UTF-8''{name}"},
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/reconcile")
def reconcile(request: Request, project: ProjectKey, year: Year, body: operating_review.ReviewIn,
              p: ReviewDep, db: DB):
    if link.uses_primary(p):
        return link.request(p, "reconcile", project=project, year=year, review=body.model_dump(mode="json"))
    directory = Directory(db, p)
    result = operating_review.reconcile(db, p, directory, directory.require(project), year, body, client_ip(request))
    return ok(result, headers=NO_STORE)


@router.post("/upload")
def upload(request: Request, project: ProjectKey, year: Year, file: UploadFile, p: ReviewDep, db: DB,
           preview: Annotated[str, Form(pattern="^([0-9a-f]{64})?$")] = ""):
    entries.require_upload(p)
    raw = file.file.read(entries.MAX_BYTES + 1)
    if link.uses_primary(p):
        return link.request(p, "upload", project=project, year=year, preview=preview,
                            workbook=base64.b64encode(raw).decode())
    return ok(entries.upload(db, p, Directory(db, p).require(project), year, raw, preview,
                             client_ip(request)), headers=NO_STORE)


@router.post("/entries")
def create(request: Request, project: ProjectKey, body: Entry, p: ManageDep, db: DB):
    if link.uses_primary(p):
        return link.request(p, "entry", project=project, entry=body.model_dump(mode="json"))
    return ok(entries.create(db, p, Directory(db, p).require(project), body, client_ip(request)))


@router.delete("/entries/{key}")
def delete(request: Request, project: ProjectKey, year: Year, key: str, body: DeletionIn, p: ManageDep, db: DB):
    if link.uses_primary(p):
        raise forbidden("请在主站验证操作密码后移除明细")
    directory = Directory(db, p)
    selected = directory.require(project)
    verify_deletion(db, body)
    entries.change(db, p, directory, selected, year, key, client_ip(request))
    return ok()


@router.post("/entries/{key}/assign")
def assign(request: Request, project: ProjectKey, year: Year, key: str, metric: str, p: ManageDep, db: DB):
    if link.uses_primary(p):
        raise forbidden("未匹配审批需在主站单独授权归集")
    directory = Directory(db, p)
    entries.assign(db, p, directory, directory.require(project), year, key, metric, client_ip(request))
    return ok()


@router.post("/entries/{key}/restore")
def restore(request: Request, project: ProjectKey, year: Year, key: str, p: ManageDep, db: DB):
    if link.uses_primary(p):
        return link.request(p, "restore", project=project, year=year, key=key)
    directory = Directory(db, p)
    entries.change(db, p, directory, directory.require(project), year, key, client_ip(request), restore=True)
    return ok()


class LinkedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str = Field(min_length=1, max_length=80)
    year: int = Field(ge=2000, le=2099)
    view: Literal["operating", "review"] = "operating"
    details: bool = False


@router.post("/linked", include_in_schema=False)
def linked(request: Request, token: Annotated[bytes, Body(media_type="application/jwt")], db: DB):
    """仅处理经营报表的固定功能。主站再次核验账号、范围和分项，不接收登录令牌或删除密码。"""
    p, action, payload = link.authorize(db, token)
    if action == "projects":
        return projects(p, db)
    try:
        args = LinkedInput(project=payload["project"], year=today().year if action == "entry" else payload["year"],
                           details=payload.get("details", False), view=payload.get("view", "operating"))
        if action == "statement":
            return statement(args.project, args.year, p, db, args.details, args.view)
        if action == "template":
            return template(args.project, args.year, p, db)
        if action == "reconcile":
            body = operating_review.ReviewIn.model_validate(payload["review"])
            return reconcile(request, args.project, args.year, body, p, db)
        if action == "entry":
            return create(request, args.project, Entry.model_validate(payload["entry"]), p, db)
        if action == "restore":
            return restore(request, args.project, args.year, payload["key"], p, db)
        if action == "upload":
            raw = base64.b64decode(payload["workbook"], validate=True)
            selected = Directory(db, p).require(args.project)
            return ok(entries.upload(db, p, selected, args.year, raw, payload["preview"], client_ip(request)),
                      headers=NO_STORE)
    except (ValidationError, KeyError, TypeError, ValueError):
        raise bad_request("请检查经营报表请求参数") from None
    raise forbidden()
