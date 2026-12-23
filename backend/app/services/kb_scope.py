"""知识库的组织边界。旧记录只推断唯一归属，不重写原始材料。"""
from hashlib import sha256
import json

from sqlalchemy import select

from app.core.permissions import DEPARTMENTS, ROLE_DEFS
from app.core.response import forbidden
from app.models import ImportBatch, SysDepartment, SysUser
from app.services import kb_privacy


def identity(p):
    directory = (p.user.preferences or {}).get("company_directory") or {}
    key = [p.id, p.user.wecom_userid, p.user.department_id, p.dept_code,
           directory.get("corp_id"), directory.get("userid")]
    return sha256(json.dumps(key).encode()).hexdigest()


def _directory(db):
    tx = db.get_transaction()
    cached = db.info.get("kb_directory")
    if tx and cached and cached[0] is tx:
        return cached[1]
    rows = list(db.scalars(select(SysDepartment).order_by(SysDepartment.sort, SysDepartment.id)))
    archived = {d.id for d in rows if d.dept_code == "DDEMO" or d.name == "演示归档"
                or d.name.startswith(("（演示）", "(演示)"))}
    while children := {d.id for d in rows if d.parent_id in archived and d.id not in archived}:
        archived.update(children)
    result = {d.dept_code: d for d in rows if d.id not in archived}
    db.info["kb_directory"] = (db.get_transaction(), result)
    return result


def _canonical(db, code):
    directory = _directory(db)
    name = dict(DEPARTMENTS).get(code)
    if not name:
        return ""
    matches = [c for c, row in directory.items() if row.name == name and row.wecom_dept_id is not None]
    if matches:
        return matches[0] if len(matches) == 1 else ""
    return code if code in directory and directory[code].name == name else ""


def _enabled(p):
    return bool(p and p.has_menu("kb") and p.user.status == 1 and not p.user.is_deleted)


def _all(db, p):
    return p.is_admin or p.user.wecom_userid == "FengSiHao" or bool(
        p.dept_code and p.dept_code == _canonical(db, "ZB"))


def options(db, p):
    if not _enabled(p):
        return []
    directory = _directory(db)
    allowed = set(directory) if _all(db, p) else {p.dept_code}
    parents = {d.id: code for code, d in directory.items() if code in allowed}
    return [{"code": code, "name": d.name, "parent_code": parents.get(d.parent_id)}
            for code, d in directory.items() if code in allowed]


def select_department(db, p, department_code=None):
    code = (department_code or p.dept_code or "").strip()
    if not code or code not in {item["code"] for item in options(db, p)}:
        raise forbidden("请选择可用的部门空间")
    return code


def department_code(db, d):
    if d.visible_depts:
        codes = set(d.visible_depts)
        return next(iter(codes)) if len(codes) == 1 else ""
    if d.visibility == "roles":
        codes = {_canonical(db, ROLE_DEFS.get(role, {}).get("dept")) for role in d.visible_roles or []}
        return next(iter(codes)) if len(codes) == 1 else ""
    if d.visibility == "dept" or not d.uploader_id:
        return ""
    owner = db.get(SysUser, d.uploader_id)
    return (owner.dept_code or "") if owner else ""


def _isolated(db):
    # 旧版导入可能在撤回前已经生成知识文档。只取来源元数据，不读取员工档案正文。
    tx = db.get_transaction()
    cached = db.info.get("kb_isolated")
    if tx and cached and cached[0] is tx:
        return cached[1]
    b = ImportBatch
    rows = db.execute(select(b.kb_doc_id, b.filename, b.purpose, b.archive_name, b.route,
                             b.suggestion["sensitive"].as_boolean().label("marked"),
                             b.suggestion["table_profile"]["columns"].label("columns"))
                      .where(b.kb_doc_id.is_not(None)).execution_options(include_removed_records=True))
    ids = {r.kb_doc_id for r in rows if r.route == "private" or r.marked
           or kb_privacy.sensitive(r.filename, r.purpose, r.archive_name, r.columns)}
    db.info["kb_isolated"] = (db.get_transaction(), ids)
    return ids


DIRECT_PREFIX = "up-direct-"
DEPT_ONLY_PREFIX = DIRECT_PREFIX + "restricted-"


def is_direct(d):
    # Generated only by the department upload route. A title or category cannot opt in.
    return (d.source == "upload" and d.visibility == "dept" and len(d.visible_depts or []) == 1
            and bool(d.visible_depts[0]) and (getattr(d, "source_doc_id", "") or "").startswith(DIRECT_PREFIX))


def can_access_doc(db, p, d):
    if not d or (p is not None and not _enabled(p)):
        return False
    if d.source == "upload" and (d.id in _isolated(db) or (
            not is_direct(d) and kb_privacy.sensitive(getattr(d, "title", "")))):
        return False
    if p and _all(db, p):
        return True
    if d.visibility == "private":
        return bool(p and d.uploader_id == p.id)
    if not d.uploader_id and d.visibility == "all" and d.source == "lexiang" and not d.visible_depts:
        return True
    if not p or not p.dept_code or department_code(db, d) != p.dept_code:
        return False
    return d.visibility in ("dept", "all", "roles")


def describe(db, d):
    code = department_code(db, d)
    row = _directory(db).get(code)
    return {"department_code": code, "department_name": row.name if row else "待归类"}
