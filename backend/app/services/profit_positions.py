"""利润表内的可逆归档与移除。项目台账、历史凭证、合同、经营报表保持独立。"""
from typing import Literal

from pydantic import Field
from sqlalchemy import select, text

from app.core.audit import log_op
from app.core.deletion import DeletionIn, verify_deletion
from app.core.response import bad_request, conflict, encode, forbidden, not_found
from app.core.timeutil import utcnow, week_range
from app.models import BizProject, FinProfitPosition
from app.services import profit_service, project_service


class PositionChange(DeletionIn):
    action: Literal["archive", "remove", "restore"]
    week: str = Field(pattern=r"^20\d{2}-W\d{2}$")
    revision: int = Field(ge=0)


def lock(db):
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(261231, 1)"))


def active_scope(db, codes):
    hidden = {c for members in db.scalars(select(FinProfitPosition.members)
              .where(FinProfitPosition.state != "active")) for c in members}
    if not hidden:
        return codes
    if codes is None:
        codes = db.scalars(select(BizProject.project_code).where(BizProject.is_deleted.is_(False)))
    # project_profit treats an empty list as unrestricted.
    return sorted(set(codes) - hidden) or ["__none__"]


def can_manage(p):
    return p.has_section("profit", "position") and p.has_section("profit", "history") and p.can("cost:write")


def sections(db, p, scope, rows):
    visible = set(scope)
    history, removed, versions = [], [], {}
    for pos in db.scalars(select(FinProfitPosition).order_by(FinProfitPosition.updated_at.desc(),
                                                             FinProfitPosition.project_code)):
        if not set(pos.members) <= visible:
            continue
        versions[pos.project_code] = pos.revision
        if not p.has_section("profit", "history"):
            continue
        if pos.state == "active" or (pos.state == "removed" and not can_manage(p)):
            continue
        data = {**pos.snapshot, "archive_week": pos.period, "position_at": pos.updated_at,
                "revision": pos.revision, "position": pos.state}
        (history if pos.state == "archived" else removed).append(data)
    partial = {c for _, members in profit_service.accounting_groups(db) if not members <= visible for c in members}
    for row in rows:
        row["revision"] = versions.get(row["project_code"], 0)
        row["can_manage"] = can_manage(p) and row["project_code"] not in partial
    return {"archived": history, "removed": removed, "can_manage": can_manage(p)}


def capture(db, item, period, state, actor_id, ip=None):
    code = item["project_code"]
    pos = db.get(FinProfitPosition, code)
    if pos and pos.state != "active":
        raise conflict("项目已归档或移除，请刷新")
    before = {"state": "active", "revision": pos.revision if pos else 0}
    pos = pos or FinProfitPosition(project_code=code)
    pos.members = item.get("group_codes") or [code]
    pos.period, pos.snapshot = period, encode(item)
    _set(db, pos, state, actor_id, before, ip)


def _set(db, pos, state, actor_id, before, ip):
    pos.state, pos.operator_id, pos.updated_at = state, actor_id, utcnow()
    pos.revision = before["revision"] + 1
    db.add(pos)
    log_op(db, actor_id, "profit." + state, "fin_profit_position", pos.project_code, before=before,
           after={"state": state, "revision": pos.revision, "week": pos.period, "members": pos.members}, ip=ip)


def change(db, p, code, body, ip):
    if not can_manage(p):
        raise forbidden("需要项目利润和项目成本维护权限")
    verify_deletion(db, body)
    lock(db)
    visible = set(db.scalars(project_service.visible_query(p).with_only_columns(BizProject.project_code)))
    members = set(profit_service.scoped_project_codes(db, code))
    if not members <= visible:
        raise forbidden("当前账号无法管理完整核算项目")
    pos = db.get(FinProfitPosition, code, populate_existing=True)
    if (pos.revision if pos else 0) != body.revision:
        raise conflict("项目状态已经改变，请刷新后再操作")
    if body.action == "restore":
        if not pos or pos.state == "active":
            raise conflict("项目不在历史或已删除列表中")
        if members != set(pos.members):
            raise conflict("合并核算范围已变化，请先核对项目关联")
        _set(db, pos, "active", p.id, {"state": pos.state, "revision": pos.revision}, ip)
    else:
        if not members <= set(active_scope(db, members)):
            raise conflict("项目已归档或移除，请刷新")
        try:
            start, end = week_range(body.week)
        except ValueError:
            raise bad_request("请选择有效统计周") from None
        data = profit_service.project_profit(db, start, end, sorted(members))
        item = next((r for r in data["rows"] if r["project_code"] == code), None)
        if not item:
            raise not_found("当周利润表项目")
        capture(db, item, body.week, "archived" if body.action == "archive" else "removed", p.id, ip)
    db.commit()
    return {"code": code, "action": body.action}
