"""技术部工单统计与审批时间明细。"""
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, PositiveInt
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import Principal, client_ip, require_menu
from app.core.response import ok
from app.services import technical_engineer_orders
from app.services.technical_orders import report

router = APIRouter(prefix="/technical-orders", tags=["技术部工单"])
Orders = Depends(require_menu("technical_orders"))


class EngineerIn(BaseModel):
    user_id: PositiveInt


@router.get("/engineers")
def engineer_monthly_orders(
    month: str | None = Query(default=None, pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$"),
    p: Principal = Orders, db: Session = Depends(get_db),
):
    return ok(technical_engineer_orders.monthly(db, p, month), headers={"Cache-Control": "no-store"})


@router.get("/engineers/options")
def engineer_candidates(keyword: str = Query(default="", max_length=64), p: Principal = Orders, db: Session = Depends(get_db)):
    return ok(technical_engineer_orders.candidates(db, p, keyword), headers={"Cache-Control": "no-store"})


@router.post("/engineers")
def add_engineer(body: EngineerIn, request: Request, p: Principal = Orders, db: Session = Depends(get_db)):
    member = technical_engineer_orders.add_engineer(db, p, body.user_id, client_ip(request))
    db.commit()
    return ok(member)


@router.get("")
def monthly_orders(
    month: str | None = Query(default=None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$"),
    scope: Literal["after_sales", "department", "all"] = "after_sales",
    basis: Literal["submitted", "completed", "either"] = "submitted",
    owner: str | None = Query(default=None, max_length=64),
    stage: Literal["waiting", "in_progress", "completed", "unverified"] | None = None,
    keyword: str | None = Query(default=None, max_length=100),
    order_type: str | None = Query(default=None, max_length=128),
    project_category: str | None = Query(default=None, max_length=64),
    service_content: str | None = Query(default=None, max_length=64),
    detail_subset: Literal["accepted", "carryover", "pending"] | None = None,
    day: str | None = Query(default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"),
    sp_no: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    p: Principal = Orders,
    db: Session = Depends(get_db),
):
    return ok(report(db, p, month, owner, stage, keyword, page, page_size,
                     scope=scope, basis=basis, sp_no=sp_no, category=order_type,
                     project_category=project_category, service_content=service_content,
                     detail_subset=detail_subset, day=day))
