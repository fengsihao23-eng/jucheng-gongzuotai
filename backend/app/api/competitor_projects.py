"""竞争对手项目台账与动态记录。"""
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.db import get_db, get_or_404
from app.core.deps import Principal, require_button, require_menu
from app.core.response import bad_request, conflict, forbidden, not_found, ok, page_data
from app.core.timeutil import now, today, utcnow
from app.models import MktCompetitorProject, MktCompetitorUpdate, SysUser
from app.services.record_removals import is_removed

router = APIRouter(prefix="/competitor-projects", tags=["竞争对手"])
Reader = Depends(require_menu("competitor_projects"))
Editor = Depends(require_button("competitor_projects:write"))
Feedback = Depends(require_button("competitor_projects:feedback"))
Name = Annotated[str, StringConstraints(min_length=1, max_length=128)]


class ProjectFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    school_name: Name
    competitor_name: Name
    signed_on: date | None = None
    expires_on: date | None = None

    @model_validator(mode="after")
    def check_dates(self):
        if self.signed_on and self.expires_on and self.expires_on < self.signed_on:
            raise ValueError("到期时间不能早于签订合同时间")
        return self


class ProjectCreate(ProjectFields):
    initial_update: str = Field(default="", max_length=6000)


class ProjectEdit(ProjectFields):
    expected_revision: int = Field(ge=1)


class UpdateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=6000)


class Filters(BaseModel):
    keyword: str = Field(default="", max_length=128)
    signed_from: date | None = None
    signed_to: date | None = None
    expires_from: date | None = None
    expires_to: date | None = None
    sort_by: Literal["school_name", "competitor_name", "updated_at"] = "updated_at"
    direction: Literal["asc", "desc"] = "desc"
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)


def _fields(row: MktCompetitorProject) -> dict:
    return {"id": row.id, "school_name": row.school_name, "competitor_name": row.competitor_name,
            "signed_on": row.signed_on, "expires_on": row.expires_on, "revision": row.revision}


def _locked_project(db: Session, project_id: int) -> MktCompetitorProject:
    row = db.get(MktCompetitorProject, project_id, with_for_update=True)
    if row is None or is_removed(db, row):
        raise not_found("竞争对手项目")
    return row


@router.get("")
def list_competitor_projects(filters: Annotated[Filters, Query()], p: Principal = Reader, db: Session = Depends(get_db)):
    project = MktCompetitorProject
    update = MktCompetitorUpdate
    criteria = []
    if keyword := filters.keyword.strip():
        criteria.append(or_(project.school_name.icontains(keyword, autoescape=True),
                            project.competitor_name.icontains(keyword, autoescape=True)))
    for column, start, end in (
        (project.signed_on, filters.signed_from, filters.signed_to),
        (project.expires_on, filters.expires_from, filters.expires_to),
    ):
        if start and end and start > end:
            raise bad_request("筛选的开始日期不能晚于结束日期")
        if start:
            criteria.append(column >= start)
        if end:
            criteria.append(column <= end)

    day = today()
    stats = db.execute(select(
        func.count(project.id).label("records"),
        func.count(func.distinct(func.lower(project.school_name))).label("schools"),
        func.count(func.distinct(func.lower(project.competitor_name))).label("competitors"),
        func.count(project.id).filter(project.expires_on.between(day, day + timedelta(days=30))).label("expiring"),
    ).where(*criteria)).mappings().one()
    names = {"school_name": func.lower(project.school_name), "competitor_name": func.lower(project.competitor_name),
             "updated_at": project.updated_at}
    column = names[filters.sort_by]
    order = column.asc() if filters.direction == "asc" else column.desc()
    latest = (select(update.content).where(update.project_id == project.id)
              .order_by(update.id.desc()).limit(1).scalar_subquery())
    rows = db.execute(select(project, latest).where(*criteria).order_by(order, project.id.desc())
                      .offset((filters.page - 1) * filters.page_size).limit(filters.page_size))
    items = [{**_fields(row), "latest_update": content} for row, content in rows]
    return ok(page_data(items, stats["records"], filters.page, filters.page_size, stats=dict(stats)),
              headers={"Cache-Control": "no-store"})


@router.post("", dependencies=[Editor])
def create_competitor_project(body: ProjectCreate, p: Principal = Reader, db: Session = Depends(get_db)):
    if body.initial_update and not p.can("competitor_projects:feedback"):
        raise forbidden("无权追加对手动态")
    row = MktCompetitorProject(**body.model_dump(exclude={"initial_update"}), created_by=p.id)
    db.add(row)
    db.flush()
    if body.initial_update:
        db.add(MktCompetitorUpdate(project_id=row.id, author_id=p.id, content=body.initial_update, created_at=now()))
    db.commit()
    return ok(_fields(row))


@router.get("/{project_id}")
def competitor_project_detail(project_id: int, p: Principal = Reader, db: Session = Depends(get_db)):
    row = get_or_404(db, MktCompetitorProject, project_id, "竞争对手项目")
    update = MktCompetitorUpdate
    updates = db.execute(select(update, SysUser.name).join(SysUser, SysUser.id == update.author_id)
                         .where(update.project_id == row.id).order_by(update.id.desc()))
    return ok({**_fields(row), "updates": [
        {"id": item.id, "content": item.content, "author": author, "created_at": item.created_at}
        for item, author in updates
    ]}, headers={"Cache-Control": "no-store"})


@router.put("/{project_id}", dependencies=[Editor])
def edit_competitor_project(project_id: int, body: ProjectEdit, p: Principal = Reader, db: Session = Depends(get_db)):
    row = _locked_project(db, project_id)
    if row.revision != body.expected_revision:
        raise conflict("对手信息已有更新，请重新打开后编辑")
    for key, value in body.model_dump(exclude={"expected_revision"}).items():
        setattr(row, key, value)
    row.revision += 1
    db.commit()
    return ok(_fields(row))


@router.post("/{project_id}/updates", dependencies=[Feedback])
def append_competitor_update(project_id: int, body: UpdateCreate, p: Principal = Reader, db: Session = Depends(get_db)):
    row = _locked_project(db, project_id)
    row.updated_at = utcnow()
    update = MktCompetitorUpdate(project_id=row.id, author_id=p.id, content=body.content, created_at=now())
    db.add(update)
    db.commit()
    return ok({"id": update.id, "content": update.content, "author": p.user.name, "created_at": update.created_at})
