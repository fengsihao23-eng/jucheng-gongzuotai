"""Owner visibility for contracts, collections, tenders and opportunities."""

from sqlalchemy import select

from app.core.accounts import LINK_KEY
from app.models import SysUser
from app.services.contract_workbook_layout import norm

# Source access and visibility inside an authorized view are separate checks.
MENU_ONLY_VIEWS = frozenset(("collections", "tender", "opportunities"))
VIEWS = MENU_ONLY_VIEWS | {"contracts"}
# These scheduled snapshots contain company totals and cannot be filtered after generation.
PERFORMANCE_SNAPSHOTS = frozenset(("performance_monthly", "operation_board"))
COMPANY_SNAPSHOTS = PERFORMANCE_SNAPSHOTS | {"morning_report"}


def unrestricted(p):
    return p is None or p.can_view_all_business


def owner_scope(column, p):
    return True if unrestricted(p) else column == p.id


def contract_scope(column, p):
    """Linked ledger data keeps its existing account scope even with the all-owners grant."""
    from app.core.deps import owner_scope as account_scope

    return account_scope(column, p) if unrestricted(p) else column == p.id


def owner_ids(db, value):
    key = norm(value)
    if not key:
        return ()
    index = db.info.get("business_workbook_owners")
    if index is None:
        index = {}
        people = select(SysUser.id, SysUser.name, SysUser.wecom_userid).where(
            SysUser.is_deleted.is_(False), SysUser.preferences[LINK_KEY].as_string().is_(None),
            SysUser.preferences["archived_demo_userid"].as_string().is_(None))
        for user_id, name, userid in db.execute(people):
            for token in {norm(name), norm(userid)} - {""}:
                index.setdefault(token, set()).add(user_id)
        db.info["business_workbook_owners"] = index
    matches = index.get(key, ())
    return tuple(matches) if len(matches) == 1 else ()


def workbook_rows(db, p, rows, *, owner_field="owner"):
    if unrestricted(p):
        return list(rows)
    return [row for row in rows if p.id in owner_ids(db, row.get(owner_field))]
