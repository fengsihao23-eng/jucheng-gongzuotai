"""File intake moderation is independent of record visibility and sharing."""
from sqlalchemy import select, text

from app.core.audit import log_op
from app.core.response import conflict, forbidden
from app.models import KbImportPolicy


def _read(db, *, publishing=False):
    if publishing and db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock_shared(hashtext('kb_import_policy'))"))
    return db.scalar(select(KbImportPolicy).where(KbImportPolicy.id == 1).execution_options(populate_existing=True))


def enabled(db, *, publishing=False):
    policy = _read(db, publishing=publishing)
    return bool(policy and policy.enabled)


def view(db):
    row = _read(db)
    return {"enabled": bool(row and row.enabled), "version": row.version if row else 0,
            "updated_at": row.updated_at if row else None}


def set_enabled(db, p, value, version):
    if not p.is_admin or not p.has_menu("admin"):
        raise forbidden("需要管理员权限")
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('kb_import_policy'))"))
    row = _read(db)
    if version != (row.version if row else 0):
        raise conflict("审批设置已变化，请刷新后再操作")
    before = bool(row and row.enabled)
    if before == value:
        return view(db)
    if not row:
        row = KbImportPolicy(id=1, version=0)
        db.add(row)
    row.enabled = value
    row.changed_by = p.id
    row.version += 1
    db.flush()
    log_op(db, p.id, "kb.import_review.setting", "kb_import_policy", 1,
           before={"enabled": before}, after={"enabled": value, "version": row.version})
    return view(db)
