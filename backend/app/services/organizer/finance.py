"""Read-only business, accounting and reporting evidence for the organizer."""
from collections import defaultdict
from functools import cached_property
from hashlib import sha256
import json
from urllib.parse import quote

from sqlalchemy import select

from app import models as m
from app.core.deps import owner_scope
from app.core.response import BizError
from app.services import business_record_access as access, business_workbook as source, project_service
from .base import Target

SALES = frozenset(("contracts", "collections", "opportunities", "performance", "board"))
LEDGERS = frozenset(("approvals", "expenses", "flows", "journal", "finance_data", "receivables"))
REPORTS = frozenset(("profit", "reports", "submissions"))
MODULES = SALES | LEDGERS | REPORTS


def digest(*evidence):
    return sha256(json.dumps(evidence, default=str, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def group(rows, key):
    index = defaultdict(list)
    for row in rows:
        value = key(row)
        if value:
            index[value].append(row)
    return index


def text(value):
    return str(value or "").strip()


def project_target(project):
    return Target(f"project:{project.id}", f"{project.name} · {project.project_code}",
                  "/projects/" + quote(project.project_code, safe=""))


def contract_target(contract):
    return Target(f"contract:{contract.id}", f"{contract.name} · {contract.contract_no}",
                  f"/contracts/{contract.id}")


class Context:
    """One snapshot per collection. Never infer uniqueness from a filtered list."""
    def __init__(self, db, p):
        self.db, self.p = db, p
        self.all = p is None or p.data_scope == "all"

    def menu(self, name):
        return self.p is None or self.p.has_menu(name)

    def can(self, button):
        return bool(self.p and self.p.can(button))

    @cached_property
    def workbook(self):
        # False means explicitly configured but unavailable. No legacy fallback.
        try:
            return source.configured_source(self.db)
        except BizError:
            return False

    def view(self, menu):
        return self.menu(menu) and self.workbook is not False and (
            self.workbook is None or self.p is None or source.can_access_view(self.p, self.workbook.config, menu))

    @cached_property
    def projects(self):
        if not self.menu("projects"):
            return {}
        return {r.project_code: r for r in self.db.scalars(project_service.visible_query(self.p))}

    @cached_property
    def contracts(self):
        c = m.BizContract
        if not self.view("contracts"):
            return {}
        return {r.id: r for r in self.db.scalars(select(c).where(
            ~c.is_deleted, c.status.in_((1, 2)), access.contract_scope(c.owner_id, self.p)))}

    @cached_property
    def opportunities(self):
        o = m.BizOpportunity
        if not self.view("opportunities"):
            return {}
        return {r.id: r for r in self.db.scalars(select(o).where(
            ~o.is_deleted, access.owner_scope(o.owner_id, self.p)))}

    @cached_property
    def scoped_users(self):
        return set(self.db.scalars(select(m.SysUser.id).where(
            ~m.SysUser.is_deleted, owner_scope(m.SysUser.id, self.p))))

    def owner_visible(self, value):
        return self.all or bool(self.scoped_users.intersection(access.owner_ids(self.db, value)))


def collect(db, p, modules):
    from . import finance_sales, finance_ledgers, finance_reports

    if p is not None and not p.workbench_enabled:
        return
    ctx = Context(db, p)
    selected = {name for name in MODULES.intersection(modules) if ctx.menu(name)}
    if SALES & selected:
        yield from finance_sales.collect(ctx, {name for name in SALES & selected if ctx.view(name)})
    if LEDGERS & selected:
        yield from finance_ledgers.collect(ctx, LEDGERS & selected)
    if REPORTS & selected:
        yield from finance_reports.collect(ctx, REPORTS & selected)
