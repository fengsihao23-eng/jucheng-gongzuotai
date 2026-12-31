"""Recompute visibility and evidence on every read and decision, including old links."""
from collections import Counter
from hashlib import sha256
import json
from urllib.parse import unquote, urlsplit

from sqlalchemy import select, text

from app.core.audit import log_op
from app.core.deps import build_principal
from app.core.permissions import MENUS
from app.core.response import bad_request, conflict, encode, forbidden, not_found
from app.models import OrganizedLink, SysUser
from app.services import xiaoju_access
from .base import Edge

EXTRA = {"account": "个人中心", "notifications": "消息通知", "xiaoju": "小聚",
         "wecom_sync": "企微同步", "wecom_api": "企业微信接口", "record_followups": "业务跟进"}
LABELS = {**MENUS, **EXTRA}


def adapters():
    from . import finance, projects, workplace
    providers = (finance, projects, workplace)
    if Counter(k for a in providers for k in a.MODULES) != Counter(LABELS.keys()):
        raise RuntimeError("模块覆盖不完整或重复")
    return providers


def _hash(value):
    return sha256(json.dumps(value, default=encode, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


def _path(path):
    if not path:
        return ""
    raw = unquote(path)
    parts = urlsplit(raw)
    if (not raw.startswith("/") or raw.startswith("//") or parts.netloc or parts.scheme or
            "\\" in raw or any(ord(c) < 32 for c in raw)):
        return ""
    return path


def _principal(db, user_id):
    user = db.scalar(select(SysUser).where(SysUser.id == user_id, SysUser.status == 1, ~SysUser.is_deleted,
                                          SysUser.workbench_enabled.is_(True)).execution_options(populate_existing=True))
    if not user:
        raise forbidden("当前工作台账号不可用")
    db.expire(user, ["permission_override"])
    return build_principal(user)


def modules_for(db, p):
    xiaoju_access.require_access(p)
    keys = {page["key"] for page in xiaoju_access.pages(db, p)}
    keys.update({"account", "notifications", "record_followups", "xiaoju"})
    if p.has_section("workspace", "wecom_sync"):
        keys.add("wecom_sync")
    if p.has_menu("admin"):
        keys.add("wecom_api")
    return {k: label for k, label in LABELS.items() if k in keys}


def _selection(labels, module):
    if module and module not in labels:
        raise forbidden("当前账号不能处理这个模块")
    return {module} if module else set(labels)


def _collect(db, p, modules):
    current = {}
    for adapter in adapters():
        requested = modules & adapter.MODULES
        if not requested:
            continue
        for edge in adapter.collect(db, p, requested):
            if not isinstance(edge, Edge) or not edge.key or edge.module not in requested:
                raise ValueError("来源模块或标识无效")
            ident = _hash([edge.module, edge.key])
            if ident in current:
                raise ValueError("来源标识重复 " + edge.module)
            targets = {_hash([edge.module, edge.key, t.key]): t for t in edge.targets if t.key}
            if len(targets) != len(edge.targets) or (edge.auto and len(targets) != 1):
                raise ValueError("目标标识有歧义 " + edge.module)
            current[ident] = (edge, _hash([edge.module, edge.key, edge.version]), targets)
    return current


def _load(db, current):
    result = {}
    ids = list(current)
    for i in range(0, len(ids), 2000):
        result.update((s.source_key, s) for s in db.scalars(select(OrganizedLink)
                      .where(OrganizedLink.source_key.in_(ids[i:i+2000])).execution_options(populate_existing=True)))
    return result


def _version(p, ident, record, stored):
    edge, version, targets = record
    signature = [p.id, p.user.department_id, sorted(p.role_codes), p.data_scope, p.sections,
                 sorted(p.menus), sorted(p.buttons), p.can_view_all_business, p.can_view_all_projects]
    # Bind to the target list, not merely a row number or a client-supplied URL.
    return _hash([signature, ident, version, edge.auto, edge.native, edge.reviewer,
                  sorted((i, t.label, t.path) for i, t in targets.items()), stored.revision if stored else 0])


def _present(p, ident, record, stored, *, include_version=True):
    edge, version, targets = record
    state, selected, automatic = "pending", None, False
    if stored and stored.source_version == version:
        if stored.state in ("confirmed", "auto"):
            if stored.target_key not in targets:
                return None
            if stored.state == "confirmed" or edge.auto:
                state, selected, automatic = "linked", stored.target_key, stored.state == "auto"
        elif stored.state == "ignored":
            state = "ignored"
    if state != "linked" and not edge.reviewer:
        return None
    if state == "pending" and edge.auto and (not stored or stored.state == "auto"):
        # An automatic relation not processed yet does not require a decision.
        return None
    if state == "pending" and edge.native and not _path(edge.path):
        return None
    return {"id": ident, "version": _version(p, ident, record, stored) if include_version else None, "module": edge.module,
            "label": LABELS[edge.module], "kind": edge.kind, "title": edge.title, "path": _path(edge.path),
            "state": state, "reviewer": edge.reviewer, "native": edge.native, "automatic": automatic,
            "selected": selected, "reason": edge.reason,
            "targets": [{"id": i, "label": t.label, "path": _path(t.path)} for i, t in targets.items()]}


def listing(db, p, *, module="", state="pending", page=1, size=20, q=""):
    labels = modules_for(db, p)
    current = _collect(db, p, _selection(labels, module))
    stored = _load(db, current)
    counts = {"pending": 0, "linked": 0, "ignored": 0}
    result, needle = [], q.strip().casefold()
    for ident, record in current.items():
        item = _present(p, ident, record, stored.get(ident), include_version=False)
        if not item:
            continue
        if needle and needle not in " ".join([item["title"], item["label"], item["kind"], item["reason"],
                                               *(t["label"] for t in item["targets"])]).casefold():
            continue
        counts[item["state"]] += 1
        if state == "all" or state == item["state"]:
            result.append(item)
    result.sort(key=lambda x: (x["state"] != "pending", x["state"] == "ignored", x["module"], x["title"], x["id"]))
    items = result[(page-1)*size:page*size]
    for item in items:
        ident = item["id"]
        item["version"] = _version(p, ident, current[ident], stored.get(ident))
    return {"modules": [{"key": k, "label": v} for k, v in labels.items()], "counts": counts,
            "total": len(result), "items": items}


def _lock(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('organizer.source_links'))"))


def _write(db, existing, ident, record, state, target, actor):
    edge, version, _ = record
    if existing is None:
        existing = OrganizedLink(module=edge.module, source_key=ident, revision=1)
        db.add(existing)
    else:
        existing.revision += 1
    existing.source_version = version
    existing.state, existing.target_key, existing.reviewer_id = state, target, actor


def organize(db, p=None, module="", *, dry_run=False):
    """Only the scheduled job runs without a principal. Never dispatch a source workflow here."""
    if not dry_run:
        _lock(db)
    if p is not None:
        p = _principal(db, p.id)
    selected = _selection(modules_for(db, p) if p else LABELS, module)
    current = _collect(db, p, selected)
    stored = _load(db, current)
    report = {k: {"linked": 0, "unchanged": 0, "review": 0} for k in sorted(selected)}
    for ident, record in current.items():
        edge, version, targets = record
        if p and not edge.reviewer:
            continue
        stats, previous = report[edge.module], stored.get(ident)
        if previous and previous.state != "auto":
            # Even after a refresh, never undo an operator's explicit choice.
            stats["unchanged" if previous.source_version == version and previous.state != "pending" else "review"] += 1
            continue
        target = next(iter(targets)) if edge.auto else None
        if not target:
            stats["review"] += 1
            continue
        if previous and previous.source_version == version and previous.target_key == target:
            stats["unchanged"] += 1
            continue
        if not dry_run:
            _write(db, previous, ident, record, "auto", target, None)
        stats["linked"] += 1
    total = {k: sum(r[k] for r in report.values()) for k in ("linked", "review", "unchanged")}
    if not dry_run:
        db.flush()
        if total["linked"] or p:
            log_op(db, p.id if p else None, "organizer.run", "organized_link", after={**total,"module":module})
    return {**total, "by_module": report}


def decide(db, p, body):
    _lock(db)
    p = _principal(db, p.id)
    selected = _selection(modules_for(db, p), body.module)
    current = _collect(db, p, selected)
    record = current.get(body.id)
    if not record or not record[0].reviewer:
        raise not_found("核对记录")
    edge, _, targets = record
    if edge.native:
        raise forbidden("请在原业务入口完成核对")
    previous = _load(db, {body.id: record}).get(body.id)
    shown = _present(p, body.id, record, previous)
    if shown is None:
        raise not_found("核对记录")
    if body.version != shown["version"]:
        raise conflict("资料或权限已变化，请刷新后核对")
    if body.action == "link":
        if body.target_id not in targets:
            raise bad_request("请选择本次可用的候选")
        state = "confirmed"
    else:
        if body.target_id:
            raise bad_request("本次操作不能指定候选")
        if body.action == "reopen" and (not previous or previous.state not in ("ignored", "confirmed")):
            raise conflict("当前记录没有可撤回的人工决定")
        state = "ignored" if body.action == "ignore" else "pending"
    _write(db, previous, body.id, record, state, body.target_id or None, p.id)
    db.flush()
    log_op(db, p.id, "organizer." + body.action, "organized_link", body.id,
           after={"module": edge.module, "version": body.version, "target": body.target_id})
    return {"state": "linked" if state == "confirmed" else state}
