"""Department-to-department requests. A grant never changes document visibility or a user's roles."""
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256
import re
import unicodedata

from sqlalchemy import or_, select, text

from app.core.audit import log_op
from app.core.deps import build_principal
from app.core.response import BizError, bad_request, conflict, forbidden, not_found
from app.core.timeutil import utcnow
from app.models import KbDocument as Doc, KbShareRequest as Request, SysNotify, SysUser
from app.services import kb_editor, kb_privacy, kb_scope, kb_service, notify_service

REF = "kb_share"
PENDING_DAYS = 7


def _person(db, uid):
    actor = db.scalar(select(SysUser).where(SysUser.id == uid, SysUser.status == 1,
                      ~SysUser.is_deleted, SysUser.workbench_enabled.is_(True)).execution_options(populate_existing=True))
    if not actor or not actor.department_id:
        return None
    p = build_principal(actor)
    if not kb_scope._enabled(p) or p.dept_code not in kb_scope._directory(db):
        return None
    return p


def _self(db, p):
    current = _person(db, p.id)
    if not current or not kb_scope._enabled(p) or current.user.department_id != p.user.department_id:
        raise forbidden("当前账号没有可用的部门空间")
    return current


def _contacts(db, p):
    groups = defaultdict(list)
    departments = [d.id for d in kb_scope._directory(db).values() if d.id != p.user.department_id]
    users = db.scalars(select(SysUser).where(SysUser.department_id.in_(departments),
                       SysUser.status == 1, ~SysUser.is_deleted, SysUser.workbench_enabled.is_(True))
                       .order_by(SysUser.name, SysUser.id))
    for user in users:
        if user.id != p.id and kb_scope._enabled(build_principal(user)):
            groups[user.department_id].append(user)
    return groups


def _parties(db, r):
    payload = r.kb_share_payload
    requester = _person(db, r.requester_id)
    recipient = _person(db, r.recipient_id)
    if (not requester or not recipient or requester.user.department_id != r.requester_department
            or recipient.user.department_id != r.owner_department
            or kb_scope.identity(requester) != payload["requester"] or kb_scope.identity(recipient) != payload["recipient"]):
        return None
    return requester, recipient


def _eligible(db, actor, d):
    if (not d or d.status != "published" or d.visibility not in {"dept","roles"} or not d.content_text
            or kb_scope.department_code(db, d) != actor.dept_code or not kb_service.can_view(db, actor, d)):
        return False
    # The verified recipient may approve ordinary documents from their own department.
    # An unrecoverable image/embedded-document privacy signal stays with every revision.
    if (d.source_doc_id or "").startswith(kb_scope.DEPT_ONLY_PREFIX):
        return False
    return not kb_privacy.sensitive(d.title, d.summary, d.tags, d.content_text)


def _revision(d):
    # A re-upload, changed permissions, edited metadata, or a corrected body requires a new grant.
    return sha256((kb_editor.revision(d) + "\n" + (d.content_text or "")).encode()).hexdigest()


def _document(db, ident, *, lock=False):
    stmt = select(Doc).where(Doc.id == ident).execution_options(populate_existing=True)
    return db.scalar(stmt.with_for_update(read=True) if lock else stmt)


def _approved(db, r, recipient):
    if r.state != "approved" or r.expires_at <= utcnow():
        return []
    allowed = []
    for item in r.kb_share_payload.get("documents", []):
        d = _document(db, item["id"])
        if _eligible(db, recipient, d) and _revision(d) == item["revision"]:
            allowed.append(d)
    return allowed


def _current(db, r, people):
    if not people:
        return "invalid", []
    if r.state not in ("pending", "approved"):
        return r.state, []
    if r.expires_at <= utcnow():
        return "expired", []
    if r.state == "approved":
        docs = _approved(db, r, people[1])
        return ("approved", docs) if docs else ("invalid", [])
    return "pending", []


def _row(db, p, ident, *, lock=False):
    stmt = select(Request).where(Request.id == ident,
        (Request.requester_id == p.id) | (Request.recipient_id == p.id)).execution_options(populate_existing=True)
    r = db.scalar(stmt.with_for_update() if lock else stmt)
    if not r or not (people := _parties(db, r)):
        raise not_found("资料申请")
    return r, people


def _view(db, r, p, people):
    requester, recipient = people
    state, docs = _current(db, r, people)
    mine = r.requester_id == p.id
    body = r.kb_share_payload
    return {"id": r.id, "version": r.version, "state": state, "topic": body["topic"], "purpose": body["purpose"],
            "assistant": r.assistant, "requester_name": requester.user.name,
            "requester_department": requester.user.department.name, "department_code": recipient.dept_code,
            "department_name": recipient.user.department.name, "recipient_name": recipient.user.name,
            "reviewer_name": recipient.user.name if body.get("decided") else None,
            "created_at": r.created_at, "expires_at": r.expires_at, "note": body.get("note", ""),
            "can_review": not mine and state == "pending", "can_cancel": mine and state == "pending",
            "can_revoke": not mine and state == "approved", "can_read": mine and state == "approved",
            "documents": [{"id": d.id, "title": d.title, "version": d.version} for d in docs]}


def listing(db, p):
    p = _self(db, p)
    contacts = _contacts(db, p)
    departments = [{"code": d.dept_code, "name": d.name,
                    "contacts": [{"id": u.id, "name": u.name} for u in contacts[d.id]]}
                   for d in kb_scope._directory(db).values() if contacts.get(d.id)]
    mine, inbox = [], []
    for row in db.scalars(select(Request).where((Request.requester_id == p.id) | (Request.recipient_id == p.id))
                          .order_by(Request.updated_at.desc(), Request.id.desc())):
        if people := _parties(db, row):
            (mine if row.requester_id == p.id else inbox).append(_view(db, row, p, people))
    return {"departments": departments, "mine": mine, "inbox": inbox,
            "pending_count": sum(row["can_review"] for row in inbox)}


def _alert(db, r, person):
    # Every request has its own inbox entry. Coalesce external reminders to the same recipient.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("select pg_advisory_xact_lock(hashtext(:key))"), {"key":f"share-notice:{person.id}"})
    recent = db.scalar(select(SysNotify.id).where(SysNotify.ref_type == REF,
                        SysNotify.channel == "wecom_app", SysNotify.user_id == person.id,
                        SysNotify.created_at >= utcnow() - timedelta(minutes=15)).limit(1))
    if r.state == "pending":
        title, body = "跨部门资料申请", "有同事申请查阅本部门资料，请选择可提供的文档或回复申请。"
    else:
        title, body = "资料申请有更新", "请在知识库的跨部门申请中查看处理结果。"
    # No topic, document names, approver notes or file links in push delivery.
    notify_service.send(db, [person.user], "kb_share", title, body, link=f"/kb?share={r.id}",
                        ref_type=REF, ref_id=f"{r.id}:{r.version}", wecom=not recent, defer=True)


def _norm(key):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", key)).casefold()


def create(db, p, department_code, topic, purpose, assistant=False, recipient_id=None):
    actor = _self(db, p)
    dept = kb_scope._directory(db).get(department_code)
    if not dept or dept.id == actor.user.department_id:
        raise bad_request("请选择其他部门")
    if not topic.strip() or not purpose.strip():
        raise bad_request("请填写需要的资料和用途")
    roster = _contacts(db, actor).get(dept.id, [])
    if recipient_id is not None:
        roster = [u for u in roster if u.id == recipient_id]
    if not roster:
        raise bad_request("请重新选择接收同事")
    # Resolve a single contact. Never infer a document match or fan out to the whole department.
    if len(roster) > 1:
        owners = set(db.scalars(select(Doc.uploader_id).where(Doc.status == "published", Doc.visibility == "dept",
                     Doc.visible_depts[0].as_string() == dept.dept_code)))
        roster.sort(key=lambda u: (not build_principal(u).can("kb:manage"), u.id not in owners,
                                   not re.search("主管|经理|总监|部长|负责人", u.position or ""), u.id))
    owner = build_principal(roster[0])
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("select pg_advisory_xact_lock(hashtext(:key))"), {"key":f"kb-share:{actor.id}:{dept.id}"})
    current = utcnow()
    recent = db.scalars(select(Request).where(Request.requester_id == actor.id,
                        Request.owner_department == dept.id, Request.recipient_id == owner.id,
                        Request.state.in_(["pending", "approved"]), Request.expires_at > current))
    for prev in recent:
        if _norm(prev.kb_share_payload["topic"]) == _norm(topic) and _parties(db, prev):
            if prev.state == "pending" or prev.assistant == assistant and _approved(db, prev, owner):
                raise conflict("同一资料已有申请，请在我的申请中查看", data={"id":prev.id})
    row = Request(requester_id=actor.id, recipient_id=owner.id, requester_department=actor.user.department_id,
                  owner_department=dept.id, assistant=assistant, expires_at=current + timedelta(days=PENDING_DAYS),
                  kb_share_payload={"topic":topic.strip(), "purpose":purpose.strip(),
                                    "requester":kb_scope.identity(actor), "recipient":kb_scope.identity(owner)})
    db.add(row)
    db.flush()
    _alert(db, row, owner)
    log_op(db, actor.id, "kb.share.request", REF, row.id, after={"department": dept.id, "assistant": assistant})
    return _view(db, row, actor, (actor, owner))


def choices(db, p, request_id, q=""):
    r, people = _row(db, p, request_id)
    if r.recipient_id != p.id or r.state != "pending" or r.expires_at <= utcnow():
        raise not_found("待核对的资料申请")
    # Legacy role-scoped files may have no visible_depts field. Resolve one department
    # through the same directory as KB search. _eligible also guards decisions and later reads.
    stmt = select(Doc).where(Doc.status == "published", Doc.visibility.in_(("dept", "roles")))
    if q.strip():
        stmt = stmt.where(or_(*(field.icontains(q.strip(), autoescape=True)
                                for field in (Doc.title, Doc.summary, Doc.content_text))))
    return [{"id":d.id, "title":d.title, "version":d.version, "category":d.category, "revision":_revision(d)}
            for d in db.scalars(stmt.order_by(Doc.updated_at.desc(), Doc.id)) if _eligible(db, people[1], d)]


def decide(db, p, request_id, version, action, documents=None, assistant=None, days=7, note=""):
    r, people = _row(db, p, request_id, lock=True)
    if version != r.version:
        raise conflict("申请已变更，请刷新后核对")
    state, _ = _current(db, r, people)
    if action == "cancel":
        allowed = p.id == r.requester_id and state == "pending"
    else:
        allowed = p.id == r.recipient_id and ((state == "pending" and action in ("approve", "reject"))
                                              or (state == "approved" and action == "revoke"))
    if not allowed:
        raise forbidden("当前申请不能执行此操作")
    body = dict(r.kb_share_payload)
    if action == "approve":
        if assistant and not r.assistant:
            raise bad_request("不能扩大申请范围")
        if not documents or len(documents) > 10 or not 1 <= days <= 30:
            raise bad_request("请选择 1 至 10 份文档和 1 至 30 天的有效期")
        approved = {}
        for item in sorted(documents, key=lambda x: x["id"]):
            d = _document(db, item["id"], lock=True)
            if not _eligible(db, people[1], d):
                raise not_found("可授权文档")
            if d.id in approved or _revision(d) != item["revision"]:
                raise conflict("文档重复或版本已变化，请重新选择")
            approved[d.id] = {"id": d.id, "revision": _revision(d)}
        body["documents"] = list(approved.values())
        r.assistant = r.assistant if assistant is None else assistant
        r.expires_at = utcnow() + timedelta(days=days)
    if action in ("approve","reject"):
        body["decided"] = True
    if note.strip():
        body["note"] = note.strip()
    r.state = {"cancel":"cancelled","approve":"approved","reject":"rejected","revoke":"revoked"}[action]
    r.version += 1
    r.kb_share_payload = body
    db.flush()
    if action != "cancel":
        _alert(db, r, people[0])
    log_op(db, p.id, "kb.share." + action, REF, r.id,
           after={"version": r.version, "documents": len(body.get("documents",[])), "assistant": r.assistant})
    return _view(db, r, p, people)


def read(db, p, request_id, doc_id):
    r, people = _row(db, p, request_id)
    if r.requester_id == p.id:
        for d in _approved(db, r, people[1]):
            if d.id == doc_id:
                return {"id":d.id, "title":d.title, "version":d.version,
                        "content_text":d.content_text, "expires_at": r.expires_at}
    raise not_found("获准查阅的文档")


def _grants(db, p, assistant, doc_id=None):
    if not p or not kb_scope._enabled(p):
        return
    stmt = select(Request).where(Request.requester_id == p.id, Request.state == "approved",
                    Request.expires_at > utcnow()).order_by(Request.id.desc()).execution_options(populate_existing=True)
    if assistant:
        stmt = stmt.where(Request.assistant.is_(True))
    for r in db.scalars(stmt):
        if doc_id is not None and not any(i["id"] == doc_id for i in r.kb_share_payload["documents"]):
            continue
        people = _parties(db, r)
        if people:
            for d in _approved(db, r, people[1]):
                yield r,d


def granted_ids(db, p, *, assistant=False):
    return {d.id for _, d in _grants(db,p,assistant)}


def _issued(db, p, d, assistant):
    ident = getattr(d, "id", d)
    if not str(ident).isdigit():
        return None
    ident = int(ident)
    return next(((r, doc) for r, doc in _grants(db,p,assistant,ident) if doc.id == ident), None)


def has_grant(db, p, d, *, assistant=False):
    return bool(_issued(db,p,d,assistant))


def grant_identity(db, p, d, *, assistant=False):
    item = _issued(db,p,d,assistant)
    if item:
        r, doc = item
        return f"{r.id}:{r.version}:{_revision(doc)}"


def grant_link(db, p, d, *, assistant=False):
    item = _issued(db,p,d,assistant)
    if item:
        r, doc = item
        return f"/kb?share={r.id}&doc_shared={doc.id}"


def eligible_notice(db, p, ref):
    try:
        ident, version = map(int, str(ref).split(":"))
        r, people = _row(db,p,ident)
    except (BizError,ValueError):
        return False
    if version != r.version:
        return False
    if r.state == "pending":
        return p.id == r.recipient_id and r.expires_at > utcnow()
    return p.id == r.requester_id and (r.state != "approved" or bool(_approved(db,r,people[1])))
