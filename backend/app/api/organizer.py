"""Current-account history, source suggestions and review decisions."""
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import Principal, get_principal, require_section
from app.core.response import ok
from app.services.organizer import engine

router = APIRouter(prefix="/organizer", tags=["小聚整理"],
                   dependencies=[Depends(require_section("workspace", "organizer"))])
USER = Depends(get_principal)
DB = Depends(get_db)
PRIVATE = {"Cache-Control": "private, no-store"}


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    module: str = Field("", max_length=48)


class Decision(Scope):
    module: str = Field(min_length=1, max_length=48)
    id: str = Field(pattern="^[0-9a-f]{64}$")
    version: str = Field(pattern="^[0-9a-f]{64}$")
    action: Literal["link", "ignore", "reopen"]
    target_id: StrictStr | None = Field(None, max_length=64)


@router.get("")
def mine(module: str = Query("", max_length=48), state: Literal["all", "linked", "ignored", "pending"] = "pending",
         page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
         q: str = Query("", max_length=100), p: Principal = USER, db: Session = DB):
    return ok(engine.listing(db, p, module=module, state=state, page=page, size=size, q=q), headers=PRIVATE)


@router.post("/run")
def run(body: Scope, p: Principal = USER, db: Session = DB):
    result = engine.organize(db, p, body.module)
    db.commit()
    return ok({"linked": result["linked"]}, headers=PRIVATE)


@router.post("/decisions")
def decision(body: Decision, p: Principal = USER, db: Session = DB):
    result = engine.decide(db, p, body)
    db.commit()
    return ok(result, headers=PRIVATE)


@router.get("/summary")
def summary(p: Principal = USER, db: Session = DB):
    return ok(engine.listing(db, p, size=1)["counts"], headers=PRIVATE)
