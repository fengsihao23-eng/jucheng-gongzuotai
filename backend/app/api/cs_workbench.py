"""客服部工作台接口（C1 日常咨询记录 / C2 校付通咨询总汇 / C3 客服绩效 / C4 一键报警欠费催收入口）。

权限（PRD 3.6）：
- A1~A3、B1~B2、C1 分别检查客服部的日常咨询、校付通和绩效分项；
- A4/A5 检查「系统管理」菜单键（``admin``），只有系统管理员能读取/修改数据来源配置；
- D1 内部复用欠款维护的同一段权限检查（``app.api.arrears._alarm_project``），
  保证「菜单入口可见」与「页面可访问」用的是同一套规则（技术方案 5.6）。
"""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import Principal, require_menu, require_section
from app.core.response import BizError, ok
from app.services import cs_consult_service, cs_consult_source, cs_xft_service, cs_xft_source

router = APIRouter(prefix="/cs-workbench", tags=["客服工作台"])
menu = require_menu("service")
consult_access = require_section("service", "consult")
xft_access = require_section("service", "xft")
performance_access = require_section("service", "performance")
admin_menu = require_menu("admin")


def _page(page: int, page_size: int) -> tuple[int, int]:
    if page < 1:
        raise BizError(40001, "页码不合法")
    if not 1 <= page_size <= 100:
        raise BizError(40001, "每页条数不合法")
    return page, page_size


# ---------- A1~A3 日常咨询记录 ----------


@router.get("/consult/summary")
def consult_summary(year: int | None = Query(None), month: int | None = Query(None),
                    p: Principal = Depends(consult_access), db: Session = Depends(get_db)):
    checked_year, checked_month = cs_consult_service.check_period(year, month)
    return ok(cs_consult_service.summary(db, checked_year, checked_month))


@router.get("/consult/records")
def consult_records(year: int | None = Query(None), month: int | None = Query(None),
                    page: int = Query(1), page_size: int = Query(20),
                    p: Principal = Depends(consult_access), db: Session = Depends(get_db)):
    checked_year, checked_month = cs_consult_service.check_period(year, month)
    page, page_size = _page(page, page_size)
    return ok(cs_consult_service.records(db, checked_year, checked_month, page, page_size))


@router.get("/consult/pending")
def consult_pending(page: int = Query(1), page_size: int = Query(20),
                    p: Principal = Depends(consult_access), db: Session = Depends(get_db)):
    page, page_size = _page(page, page_size)
    return ok(cs_consult_service.pending(db, page, page_size))


# ---------- A4/A5 数据来源配置（仅系统管理员） ----------


class SourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=500)
    enabled: bool = True


@router.get("/consult/source")
def consult_source_get(p: Principal = Depends(admin_menu), db: Session = Depends(get_db)):
    return ok(cs_consult_source.status(db))


@router.put("/consult/source")
def consult_source_put(body: SourceIn, p: Principal = Depends(admin_menu), db: Session = Depends(get_db)):
    return ok(cs_consult_source.configure(db, body.model_dump(), actor_id=p.id))


# ---------- B1/B2 校付通咨询 ----------


@router.get("/xft/summary")
def xft_summary(year: int | None = Query(None), month: int | None = Query(None),
                p: Principal = Depends(xft_access), db: Session = Depends(get_db)):
    checked_year, checked_month = cs_xft_service.check_period(year, month)
    return ok(cs_xft_service.summary(db, checked_year, checked_month))


@router.get("/xft/records")
def xft_records(year: int | None = Query(None), month: int | None = Query(None),
                page: int = Query(1), page_size: int = Query(20), pending: bool = Query(False),
                p: Principal = Depends(xft_access), db: Session = Depends(get_db)):
    page, page_size = _page(page, page_size)
    return ok(cs_xft_service.records(db, year, month, page, page_size, pending=pending))


@router.get("/xft/source")
def xft_source_get(p: Principal = Depends(admin_menu), db: Session = Depends(get_db)):
    return ok(cs_xft_source.status(db))


@router.put("/xft/source")
def xft_source_put(body: SourceIn, p: Principal = Depends(admin_menu), db: Session = Depends(get_db)):
    return ok(cs_xft_source.configure(db, body.model_dump(), actor_id=p.id))


# ---------- C1 客服绩效 ----------


@router.get("/performance")
def performance(year: int | None = Query(None), month: int | None = Query(None),
                p: Principal = Depends(performance_access), db: Session = Depends(get_db)):
    checked_year, checked_month = cs_consult_service.check_period(year, month)
    return ok(cs_consult_service.performance(db, checked_year, checked_month))


# ---------- D1 一键报警欠费催收入口 ----------


@router.get("/alarm-entry")
def alarm_entry(p: Principal = Depends(menu), db: Session = Depends(get_db)):
    """侧边栏「一键报警欠费催收」入口查询：能否查看、一键报警项目编号。

    复用 ``app.api.arrears._alarm_project`` 的同一段检查；检查不通过时返回
    ``accessible=False`` 而不报错，前端据此隐藏入口（PRD 4.4）。
    """
    from app.api import arrears as arrears_api
    try:
        project = arrears_api._alarm_project(p, db)
    except BizError:
        return ok({"accessible": False, "project_id": None})
    return ok({"accessible": True, "project_id": project.id})
