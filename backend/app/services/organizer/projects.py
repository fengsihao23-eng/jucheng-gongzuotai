"""Project workspaces and review history. Read the live ACLs, never change the source."""
from collections import defaultdict
from urllib.parse import quote

from sqlalchemy import func, select

from app.models import (BizProject, BizProjectFeedback, BizProjectMilestone, BizProjectReview,
                        OpsProject, OpsProjectFeatures)
from app.services import key_projects, operations_scope, project_service, technical_order_source
from app.services.contract_workbook_layout import norm

from .base import Edge, Target

WORKSPACES = {"projects": "/projects", "market": "/market/projects",
              "general_projects": "/general-projects", "history_projects": "/history-projects"}
MODULES = frozenset((*WORKSPACES, "tender_projects", "operations", "intel", "reviews",
                     "service", "technical_orders", "competitor_projects", "tender"))


def _pages(row):
    yield "projects"
    if row.status == 5:
        yield "history_projects"
    elif row.is_key:
        yield "market"
    elif row.in_general_workspace:
        yield "general_projects"


def _path(page, row):
    ref = str(row.id) if row.project_code.isdigit() else quote(row.project_code, safe='')
    return f"{WORKSPACES[page]}/{ref}"


class Directory:
    """One scoped index for all twelve adapters. A name, even alone on screen, is never a unique ID."""

    def __init__(self, db, p, modules):
        self.p = p
        self.codes = {}
        self.names = defaultdict(list)
        self.business = {}
        self.ops = {}
        self.sections = {}
        self.managed = set()
        self.categories = {}
        if any(self.allowed(k) for k in (*WORKSPACES, "reviews")):
            query = project_service.visible_query(p).with_only_columns(
                BizProject.id, BizProject.project_code, BizProject.name, BizProject.customer_name,
                BizProject.owner_id, BizProject.status, BizProject.is_key, BizProject.in_general_workspace)
            for row in db.execute(query.order_by(BizProject.id)):
                self.business[row.id] = row
                page = next((k for k in _pages(row) if self.allowed(k)), None)
                if not page:
                    continue
                target = self.project(row, _path(page, row))
                self.codes[row.project_code] = target
                self.names[norm(row.name)].append(target)

        if not self.allowed("operations") or not modules.intersection(
                {"operations", "technical_orders", "service", "competitor_projects"}):
            return
        query = select(OpsProject.id, OpsProject.name, OpsProject.status, OpsProject.owner_id).where(
            OpsProject.status != "deleted")
        if p is None:
            features = dict(db.execute(select(OpsProjectFeatures.project_id, OpsProjectFeatures.sections)).all())
        else:
            for ident, view, _ in operations_scope.visible_views(db, p):
                self.sections[ident] = set(view["sections"])
                if view["managed"]:
                    self.managed.add(ident)
            query = query.where(OpsProject.id.in_(self.sections))
        for row in db.execute(query.order_by(OpsProject.id)):
            if p is None:
                self.sections[row.id] = set(features.get(row.id, operations_scope._legacy_features(row)))
            self.ops[row.id] = row
            self.names[norm(row.name)].append(self.operation(row))

        # Controlled upstream categories refer specifically to operations, not a similarly
        # named business project. Never resolve a duplicate by filtering it to the viewer.
        if self.ops and modules.intersection({"technical_orders", "service"}):
            label = func.trim(OpsProject.name)
            unique = (select(label, func.min(OpsProject.id)).where(OpsProject.status != "deleted",
                      label.in_(set(technical_order_source.PROJECT_CATEGORIES) - {"其他"}))
                      .group_by(label).having(func.count(OpsProject.id) == 1))
            self.categories = {name: self.operation(self.ops[i]) for name, i in db.execute(unique) if i in self.ops}

    def allowed(self, page):
        return self.p is None or self.p.has_menu(page)

    def ids(self, section):
        return {i for i, sections in self.sections.items() if section in sections}

    @staticmethod
    def project(row, path):
        return Target(f"project:{row.id}", f"{row.name} · {row.project_code}", path)

    @staticmethod
    def operation(row):
        return Target(f"ops-project:{row.id}", f"{row.name} · 运营项目 #{row.id}", f"/operations/{row.id}")

    def matches(self, name, *, business_only=False):
        token = norm(name)
        if not token or token in {"无", "其他", "待确认", "未填写", "-", "未知"}:
            return []
        return [t for t in self.names.get(token, ()) if not business_only or t.key.startswith("project:")]


def _workspace_history(db, p, modules, directory):
    rows = {i: r for i, r in directory.business.items() if modules.intersection(_pages(r))}
    if not rows:
        return
    # Project ACL covers these nodes. Neither financials nor the text of the feedback is needed.
    node = BizProjectMilestone
    milestones = defaultdict(list)
    for item in db.execute(select(node.id, node.project_id, node.node_name, node.status, node.owner_id)
                           .where(node.project_id.in_(rows)).order_by(node.id)):
        milestones[item.project_id].append(item)
    fb = BizProjectFeedback
    feedback = {i: (count, latest) for i, count, latest in db.execute(
        select(fb.project_id, func.count(fb.id), func.max(fb.id)).where(fb.project_id.in_(rows)).group_by(fb.project_id))}
    for i, row in rows.items():
        for page in _pages(row):
            if page not in modules:
                continue
            path = _path(page, row)
            target = directory.project(row, path)
            write = bool(p and page != "history_projects" and row.status != 5 and
                         (key_projects.can_manage(db, p, row, standard=True) if page != "projects"
                          else project_service.can_edit(p, row)))
            if write and not row.owner_id:
                yield Edge(page, f"owner:{i}", row.name, path, "项目尚未指定负责人，请在项目资料里补充。",
                           [], [row.project_code, row.status], reviewer=True, native=True, kind="补充负责人")
            for item in milestones[i]:
                link = f"{path}?task={item.id}" if page in {"general_projects", "market"} else path
                yield Edge(page, f"milestone:{item.id}", item.node_name, link, "节点已有所属项目编号。",
                           [target], [i, row.project_code], auto=True, reviewer=write, native=True, kind="项目节点")
                if write and item.status != 3 and not item.owner_id:
                    yield Edge(page, f"assignment:{item.id}", f"{row.name} · {item.node_name}", link,
                               "未完成的节点缺少负责人，请在项目中核实分工。",
                               [], [i, item.status], reviewer=True, native=True, kind="节点分工")
            if i in feedback:
                count, latest = feedback[i]
                yield Edge(page, f"project-feedback:{i}", f"{row.name} · {count} 条反馈", path,
                           "按反馈中的项目编号归集历次进展。", [target], [row.project_code, count, latest],
                           auto=True, reviewer=write, native=True, kind="项目反馈")


def _reviews(db, p, directory):
    if not directory.business:
        return
    reviewed = set()
    can_write = bool(p and p.can("review:write"))
    review = BizProjectReview
    for item in db.execute(select(review.id, review.project_id, review.title, review.status, review.author_id)
                           .where(review.project_id.in_(directory.business)).order_by(review.id)):
        row = directory.business[item.project_id]
        reviewed.add(row.id)
        # The review itself exposes the project code and title, even for a review-only user.
        target = directory.codes.get(row.project_code) or directory.project(row, "/reviews")
        yield Edge("reviews", f"review:{item.id}", item.title, "/reviews", "复盘记录已有所属项目编号。",
                   [target], [row.id, row.project_code], auto=True, reviewer=can_write, native=True, kind="复盘归档")
        if can_write and item.status == 1 and (p.is_admin or p.id in (item.author_id, row.owner_id)):
            yield Edge("reviews", f"draft:{item.id}", item.title, "/reviews",
                       "复盘仍为初稿，请在复盘页核对结论后定稿。", [], [row.id, item.status],
                       reviewer=True, native=True, kind="复盘核对")
    if can_write:
        for row in directory.business.values():
            if row.id not in reviewed and row.status in (3, 5) and (p.is_admin or row.owner_id == p.id):
                yield Edge("reviews", f"review-missing:{row.id}", row.name, "/reviews",
                           "已验收或结项，暂未登记复盘。请在复盘页核实是否需要起草。",
                           [], [row.status, row.owner_id], reviewer=True, native=True, kind="补充复盘")


def collect(db, p, modules):
    from . import projects_operations, projects_sources

    if p is not None and (not p.workbench_enabled or p.user.status != 1 or p.user.is_deleted):
        return
    allowed = {m for m in MODULES.intersection(modules) if p is None or p.has_menu(m)}
    if not allowed:
        return
    directory = Directory(db, p, allowed)
    if allowed.intersection(WORKSPACES):
        yield from _workspace_history(db, p, allowed, directory)
    if "reviews" in allowed:
        yield from _reviews(db, p, directory)
    if "operations" in allowed and directory.ops:
        yield from projects_operations.collect(db, p, directory)
    yield from projects_sources.collect(db, p, allowed, directory)
