"""人事档案核对单。仅本地解析，权限和待修改记录在提交时重新核实。"""
import hashlib
import json
import time
import uuid

from sqlalchemy import select

from app.core.audit import log_op
from app.core.config import settings
from app.core.response import bad_request, conflict, encode, forbidden, not_found
from app.core.security import password_version
from app.models import LogOperation
from app.services import xiaoju_business_state as state
from app.services.xiaoju_tools import private_write

TTL = 1800


def scope(p):
    data = [p.id, p.user.department_id, p.dept_code, sorted(p.role_codes), p.data_scope, p.sections,
            sorted(p.menus), sorted(p.buttons), p.workbench_enabled, password_version(p.user.password_hash)]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _path(ident):
    return settings.storage_dir.parent / "xiaoju" / "hr-plans" / (state.identifier(ident) + ".json")


def _store(row):
    private_write(_path(row["id"]), encode(row))


def _view(row):
    return {**row.get("plan", {}), "id": row["id"], "revision": row["revision"], "state": row["state"],
            "expires_at": row["expires_at"], "result": row.get("result")}


def _finish(row, status, result=None):
    row.pop("plan", None)
    row.update(state=status, result=result)
    _store(row)


def _read(db, p, ident):
    from app.services import hr_roster
    hr_roster.require(p)
    try:
        row = json.loads(_path(ident).read_text())
    except (OSError, ValueError):
        raise not_found("人事核对单") from None
    if p.id != row["owner"]:
        raise not_found("人事核对单")
    if scope(p) != row["scope"]:
        raise forbidden("账号权限已变化，请重新整理")
    if row["state"] == "pending":
        if row.get("wecom_sources"):
            from app.services import wecom_cli_service
            for ref in row["wecom_sources"]:
                if not ref.get("binding_id") or ref.get("user_id", p.id) != p.id:
                    raise forbidden("企微来源授权已变化，请重新选择本人的原件")
                wecom_cli_service._owned(p.id, ref["binding_id"])
        # 提交已完成但客户端断开或进程重启，也不再次写入。
        receipt = db.scalar(select(LogOperation).where(LogOperation.user_id == p.id,
            LogOperation.action == "hr.roster.commit", LogOperation.target_type == "roster_card",
            LogOperation.target_id == ident))
        if receipt:
            _finish(row, "executed", receipt.after)
        elif time.time() >= row["expires_at"]:
            _finish(row, "expired")
    return row


def _require_current(db, p, row):
    from app.services import hr_roster
    if row["state"] != "pending":
        return
    current = hr_roster.plan(db, p, records=row["plan"]["rows"])
    if current["revision"] != row["baseline"]:
        raise conflict("员工记录或可见范围已变化，请重新预览")


def preview(db, p, *, task_id=None, session_id=None, sources=None, **kwargs):
    from app.services import hr_roster
    hr_roster.require(p)
    plan = hr_roster.plan(db, p, **kwargs)
    baseline = plan["revision"]
    row = {"id": uuid.uuid4().hex, "owner": p.id, "wecom_sources": sources or [], "scope": scope(p), "plan": plan,
           "state": "pending", "task_id": task_id, "session_id": session_id, "baseline": baseline,
           "revision": uuid.uuid4().hex, "expires_at": int(time.time()) + TTL}
    _store(row)
    return _view(row)


def view(db, p, ident):
    with state.locked("hr-plan-" + state.identifier(ident)):
        row = _read(db, p, ident)
        _require_current(db, p, row)
        return _view(row)


def _check(row, revision):
    if row["state"] != "pending" or revision != row["revision"]:
        raise conflict("核对单已更新、已处理或已过期，请刷新后查看")
    if row.get("session_id"):
        from app.services import xiaoju_sessions
        xiaoju_sessions.load(row["owner"], row["session_id"])


def revise(db, p, ident, revision, rows):
    from app.services import hr_roster
    with state.locked("hr-plan-" + state.identifier(ident)):
        row = _read(db, p, ident)
        _check(row, revision)
        _require_current(db, p, row)
        plan = hr_roster.plan(db, p, records=rows)
        row.update(plan=plan, baseline=plan["revision"], revision=uuid.uuid4().hex)
        _store(row)
        return _view(row)


def confirm(db, p, ident, revision, approve, ip=None):
    from app.services import hr_roster
    with state.locked("hr-plan-" + state.identifier(ident)):
        row = _read(db, p, ident)
        if revision == row["revision"] and row["state"] == ("executed" if approve else "cancelled"):
            return _view(row), row.get("task_id")
        _check(row, revision)
        if not approve:
            _finish(row, "cancelled")
            log_op(db, p.id, "hr.roster.cancel", "roster_card", ident, ip=ip)
            db.commit()
        else:
            plan = row["plan"]
            if plan.get("errors") or plan.get("error_count") or not (plan["create_count"] or plan["update_count"]):
                raise bad_request("请先解决表格中的错误，并核对需要写入的变更")
            _require_current(db, p, row)
            if row.get("wecom_sources"):
                from app.services import wecom_import_service as external
                external._selected(p, [item["id"] for item in row["wecom_sources"]])
            result = hr_roster.apply(db, p, plan)
            counts = {k: result[k] for k in ("create_count", "update_count", "unchanged_count")}
            log_op(db, p.id, "hr.roster.commit", "roster_card", ident, after=counts, ip=ip)
            db.commit()
            _finish(row, "executed", counts)
        return _view(row), row.get("task_id")


def message(card):
    status = card["state"]
    if status == "executed":
        r = card["result"]
        return f"已写入人事中心，新增 {r['create_count']} 人，更新 {r['update_count']} 人，未变更 {r['unchanged_count']} 人。"
    if status == "cancelled":
        return "已取消，本次没有写入人事档案。"
    if status == "expired":
        return "核对单已过期，请重新上传或录入。"
    if card.get("errors") or card.get("error_count"):
        return "部分资料需要核对，请在卡片内修正后重新预览。尚未写入人事档案。"
    if not (card["create_count"] or card["update_count"]):
        return "档案内容一致，无需重复登记。"
    return "已整理到人事中心的员工档案核对单。请逐项核对，确认后才会写入。"


def task_state(card):
    return {"executed": "succeeded", "cancelled": "cancelled", "expired": "waiting_input"}.get(
        card["state"], "awaiting_confirmation")


def expire():
    folder = _path("0" * 32).parent
    if not folder.exists():
        return
    for f in folder.glob("*.json"):
        try:
            if time.time() - f.stat().st_mtime < TTL:
                continue
            with state.locked("hr-plan-" + state.identifier(f.stem)):
                row = json.loads(f.read_text())
                if row["state"] == "pending" and time.time() >= row["expires_at"]:
                    _finish(row, "expired")
        except (OSError, ValueError, KeyError):
            continue
