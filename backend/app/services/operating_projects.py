"""Resolve exact project identities once, including hidden names when checking ambiguity."""
from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256

from sqlalchemy import select

from app.core.response import forbidden
from app.models import BizContract, BizProject, FinProfitPosition, OpsProject, OpsProjectControl, SyncWecomApproval
from app.services import operating_access, operating_approvals as approvals, operations_service as ops, profit_service, project_service
from app.services.operating_approvals import clean
from app.services.technical_order_source import PROJECT_CATEGORIES


@dataclass
class Project:
    key: str
    name: str
    group: str
    codes: set = field(default_factory=set)
    contracts: set = field(default_factory=set)
    operation: OpsProject | None = None
    number: str | None = None
    report_only: bool = False

    def brief(self):
        return {"key": self.key, "name": self.name, "group": self.group, "codes": sorted(self.codes),
                "number": self.number, "report_only": self.report_only}


class Directory:
    def __init__(self, db, p, *, reading=False):
        self.projects = {}
        self.aliases = defaultdict(set)
        self.codes = {}
        self.numbers = {}
        self.full = p.can_view_all_projects and p.can_view_all_business and p.data_scope == "all"
        # Keep the separate, more sensitive right to assign unallocated approvals on the original scope.
        all_reports = operating_access.all_statements(p)
        names = dict(db.execute(select(BizProject.project_code, BizProject.name)
                                .where(BizProject.is_deleted.is_(False)).order_by(BizProject.project_code)).all())
        visible = set(names) if all_reports else set(db.scalars(
            project_service.visible_query(p).with_only_columns(BizProject.project_code)))
        grouped = {code: primary for primary, members in profit_service.accounting_groups(db)
                   if primary in members and members <= visible for code in members}
        for code, name in names.items():
            primary = grouped.get(code, code)
            key = "biz:" + primary
            self.codes[clean(code)] = key
            self._alias(name, key)
            if code in visible:
                project = self.projects.setdefault(key, Project(key, names[primary], "项目台账"))
                project.codes.add(code)

        # Only use explicitly linked business projects. Never infer a contract from a short keyword.
        visible_ops = set() if all_reports else {r.id for r in db.scalars(ops.visible_projects(p))
                                                  if ops.content_scope.can(db, p, r, "income")}
        links = dict(db.execute(select(OpsProjectControl.project_id, OpsProjectControl.business_project_code)).all())
        # A financial read grant never enters the directories used by edits, review or exports.
        extra_read = reading and p.has_section("profit", "operating") and p.can("profit:operations_read")
        for operation in db.scalars(select(OpsProject).where(OpsProject.status != "deleted").order_by(OpsProject.id)):
            ident, name = operation.id, operation.name
            linked = self.codes.get(clean(links.get(ident)))
            native = all_reports or (ident in visible_ops and (not linked or linked in self.projects))
            # Keep the independent business ledger and any restricted contracts out of a read-only view.
            separate = extra_read and not native
            key = f"ops:{ident}" if separate else linked or f"ops:{ident}"
            self._alias(name, key)
            if name == "学科运营":
                self._alias("学科项目", key)
            if native or separate:
                project = self.projects.setdefault(key, Project(key, name, "运营项目"))
                project.operation = operation
                project.report_only = separate

        for ident, number, name, code in db.execute(select(
                BizContract.id, BizContract.contract_no, BizContract.name, BizContract.project_code
        ).where(BizContract.is_deleted.is_(False), BizContract.status != 3).order_by(BizContract.id)):
            key = self.codes.get(clean(code)) if code else f"contract:{ident}"
            if not key:
                continue
            self.numbers[clean(number)] = key
            self._alias(name, key)
            if not code and (all_reports or (self.full and p.has_menu("contracts"))):
                self.projects[key] = Project(key, name or number, "独立合同", number=number)
            if key in self.projects:
                self.projects[key].contracts.add(ident)

        # Some approval choices (e.g. 无人机项目) have no business or operations record yet.
        if all_reports or self.full:
            for name in PROJECT_CATEGORIES:
                if name != "其他":
                    self._unlinked(name + "项目")
            a = SyncWecomApproval
            values = a.detail["fields"]["所属项目"].as_string()
            for label in db.scalars(select(values).where(
                    a.sp_name.in_(approvals.TEMPLATES), a.apply_time >= approvals.START,
                    values.is_not(None)).distinct().order_by(values)):
                self._unlinked(label)

        # Preserve aliases for matching, even when a project no longer appears in the picker.
        positions = {code: state for codes, state in db.execute(
            select(FinProfitPosition.members, FinProfitPosition.state).where(FinProfitPosition.state != "active"))
            for code in codes}
        for key, project in list(self.projects.items()):
            states = {positions.get(code) for code in project.codes}
            if "removed" in states:
                del self.projects[key]
            elif "archived" in states:
                project.group = "已归档项目"

    def _alias(self, name, key):
        if label := clean(name):
            self.aliases[label].add(key)
            short = label.removesuffix("项目")
            if len(short) >= 3:
                self.aliases[short].add(key)
                self.aliases[short + "项目"].add(key)

    def _unlinked(self, name):
        label = clean(name)
        if (not label or len(name) > 160 or label in self.aliases or self.match(name)
                or label in {"无", "公共", "公共费用", "其他", "其他项目", "不涉及", "行政费用"}):
            return
        key = "label:" + sha256(label.encode()).hexdigest()
        self._alias(name, key)
        self.projects[key] = Project(key, name, "企微项目")

    def match(self, value):
        label = clean(value)
        prefix = clean(str(value or "").strip().partition(" ")[0])
        if code := self.codes.get(label) or self.codes.get(prefix) or self.numbers.get(label):
            return code
        matches = self.aliases.get(label)
        return next(iter(matches)) if matches and len(matches) == 1 else None

    def require(self, key):
        if key not in self.projects:
            raise forbidden("无权查看该项目或项目已停用，请重新选择")
        return self.projects[key]
