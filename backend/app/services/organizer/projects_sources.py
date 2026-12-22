"""Cross-check project references using stored source snapshots only."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import re
from urllib.parse import urlencode

from sqlalchemy import func, select

from app.core.deps import owner_scope
from app.core.permissions import TECHNICAL_DEPARTMENT
from app.core.response import BizError
from app.core.timeutil import TZ
from app.models import (CsConsultRecord, CsTicket, MktCompetitorProject, MktCompetitorUpdate, MktIntel,
                        OpsCompetitor, ProdTenderDoc, SyncWecomApproval, SysDepartment, SysUser,
                        WorkbookProjectFeedback)
from app.services import (business_record_access as access, business_workbook as workbook,
                          technical_orders as technical, workbook_project_feedback as tracking)
from app.services.contract_workbook_layout import norm

from .base import Edge, Target

COMPETITORS = "/tender-projects?view=competitors"


def _editor(p, button, owner):
    return bool(p and p.can(button) and (p.is_admin or not owner or owner == p.id))


def _tender_projects(db, p, directory):
    try:
        wb = workbook.active_source(db, p, "tender") if p else workbook.configured_source(db)
        if not wb:
            return
        sheets = [s for s in workbook.module_sheets(wb, "tender") if not s.warning]
    except BizError:
        # The fixed workbook cannot be replaced with a different ledger.
        return
    feedback = WorkbookProjectFeedback
    latest = select(func.max(feedback.id)).where(feedback.workbook_id == wb.id).group_by(
        feedback.sheet_id, feedback.row_key)
    entries = {(f.sheet_id, f.row_key): f for f in db.execute(select(
        feedback.sheet_id, feedback.row_key, feedback.id, feedback.archive_category).where(feedback.id.in_(latest)))}
    for sheet in sheets:
        # A tender may span several lots. A visible child does not grant access to the parent.
        rows = access.workbook_rows(db, p, sheet.items)
        lots = defaultdict(list)
        for row in rows:
            if row["row"] != row["group_row"]:
                lots[row["group_row"]].append(row["row"])
        for r in rows:
            if r["row"] != r["group_row"]:
                continue
            n = r["row"]
            source = sheet.rows[n]
            tracking_key = tracking.tracking_key("tender", source)
            link = entries.get((sheet.id, tracking_key))
            url = "/tender-projects?" + urlencode(dict(sheet=sheet.id, row=n, revision=wb.revision or ""))
            owner_ids = access.owner_ids(db, r.get("owner"))
            writer = bool(p and (p.can("feedback:write") or p.can("milestone:write"))
                          and (p.is_admin or p.id in owner_ids))
            title = r.get("name") or f"招标与在建 · 第 {n} 行"
            if not tracking_key:
                if writer:
                    location = workbook.workbook_deletion_key(wb.id, sheet.id, str(n))
                    yield Edge("tender_projects", f"ambiguous:{location}", title, url,
                               "原表缺少可区分的项目标识，请先核对原表中的单位、主体和项目名称。",
                               [], [wb.revision, n], native=True, reviewer=True, kind="来源核对")
                continue
            identity = workbook.workbook_deletion_key(wb.id, sheet.id, tracking_key)
            for lot in lots[n]:
                # Explicit merged project title, checked on both rows. Row positions are revision-bound.
                location = workbook.workbook_deletion_key(wb.id, sheet.id, str(lot))
                yield Edge("tender_projects", f"lot:{location}", f"{title} · 第 {lot} 行标段", url,
                           "原表合并的项目名称明确标注该标段的所属项目。",
                           [Target(f"workbook-project:{identity}", title, url)], [wb.revision, identity, n, lot],
                           auto=True, native=True, reviewer=writer, kind="招标标段")
            if link:
                yield Edge("tender_projects", f"progress:{identity}", f"{title} · 跟进记录", url,
                           "按来源工作簿、工作表和唯一项目标识定位最近一次反馈。",
                           [Target(f"workbook-feedback:{link.id}", "已归档反馈" if link.archive_category else "项目反馈", url)],
                           [link.id, link.archive_category], auto=True, native=True, reviewer=writer, kind="招标跟进")
                if link.archive_category:
                    continue
            candidates = directory.matches(title, business_only=True)
            if candidates:
                yield Edge("tender_projects", f"tender:{identity}", title, url,
                           "原表与项目台账名称相同，请核实是否为同一项目。", candidates,
                           [title, r.get("customer"), r.get("party"), r.get("owner")],
                           reviewer=writer, kind="项目核对")


def _documents(db, p, directory):
    doc = ProdTenderDoc
    for d in db.execute(select(doc.id, doc.title, doc.doc_type, doc.project_code, doc.uploader_id)):
        path = f"/tender?tab=docs&doc={d.id}"
        code = (d.project_code or "").strip()
        target = directory.codes.get(code) if code else None
        can_write = _editor(p, "tender:write", d.uploader_id)
        if target:
            yield Edge("tender", f"document:{d.id}", d.title, path, "文档登记的项目编码与台账唯一匹配。",
                       [target], [code, d.doc_type, d.title], auto=True, reviewer=can_write, kind="标书项目")
            continue
        if d.doc_type == "material" and not code:
            continue
        # Keep a conflicting or invisible code separate. Never substitute a similarly named project.
        name = re.sub(r"[\s·—_-]*(?:招标文件|投标文件|需求书|标书)(?:\.\w+)?$", "", d.title)
        candidates = [] if code else directory.matches(name or d.title, business_only=True)
        if candidates or can_write:
            reason = ("项目编码未能匹配可查看的台账，请核实文档归属。" if code else
                      "文档缺少项目编码，请核对同名项目。" if candidates else
                      "文档缺少项目编码，暂未匹配到可查看的项目。")
            yield Edge("tender", f"document:{d.id}", d.title, path, reason, candidates,
                       [code, d.doc_type, d.title], reviewer=can_write, native=bool(code), kind="标书项目")


def _technical_orders(db, p, directory):
    # Mirror technical_orders.report's team / department / own selection, including reassignment.
    owners = None
    if p and not technical.can_view_team(p):
        if p.can("technical_orders:department"):
            owners = set(db.scalars(select(SysUser.wecom_userid).join(SysDepartment).where(
                ~SysUser.is_deleted, SysDepartment.name == TECHNICAL_DEPARTMENT)))
        else:
            owners = {p.user.wecom_userid} - {"", None}
    approvals = directory.allowed("approvals")
    applicants = None
    if approvals and p and p.data_scope != "all":
        applicants = set(db.scalars(select(SysUser.wecom_userid).where(
            ~SysUser.is_deleted, SysUser.wecom_userid != "", owner_scope(SysUser.id, p))))
    order = SyncWecomApproval
    query = select(order.id, order.sp_no, order.detail, order.apply_time, order.status, order.applicant_userid).where(
        order.sp_name == technical.TEMPLATE_NAME, order.status.in_(technical.ACTIVE_STATUSES),
        order.apply_time.is_not(None)).order_by(order.id)
    groups = defaultdict(list)
    for row in db.execute(query):
        detail = row.detail if isinstance(row.detail, dict) else {}
        fields = detail.get("fields") or {}
        if not isinstance(fields, dict) or not isinstance(detail.get(technical.DETAIL_KEY) or {}, dict):
            continue
        if not isinstance(fields.get("工单负责人") or "", str):
            continue
        owner = technical.order_owner(row) if detail else ""
        if not isinstance(owner, str) or (owners is not None and owner not in owners):
            continue
        # sp_no is unique in sync_wecom_approval. Re-check both ledger scope and order scope.
        month = row.apply_time.astimezone(TZ).strftime("%Y-%m")
        reviewer = bool(p and owner and p.user.wecom_userid == owner)
        if approvals and row.sp_no.strip() and (applicants is None or row.applicant_userid in applicants):
            yield Edge("technical_orders", f"approval-order:{row.id}", f"项目工单 {row.sp_no}",
                       f"/technical-orders?month={month}", "工单来源为同一编号的企微项目工单审批。",
                       [Target(f"approval:{row.id}", f"原审批 {row.sp_no}", "/approvals")],
                       [row.sp_no, row.status, owner], auto=True, native=True, reviewer=reviewer, kind="工单来源")
        # Only the explicit enumeration is authoritative. Free-form fields never grant an automatic link.
        category = fields.get("所属项目")
        category = category.strip() if isinstance(category, str) else ""
        text = fields.get("其他（项目名称）")
        other = text.strip() if isinstance(text, str) else ""
        controlled = category in technical.PROJECT_CATEGORIES and category != "其他"
        label = category if controlled else other or category
        groups[month, owner, label, controlled].append((row.id, row.sp_no, row.status))

    for (month, owner, name, controlled), entries in groups.items():
        reviewer = bool(p and owner and p.user.wecom_userid == owner)
        target = directory.categories.get(name) if controlled else None
        candidates = [target] if target else directory.matches(name)
        if controlled:
            candidates = [t for t in candidates if t.key.startswith("ops-project:")]
        if not candidates and (controlled or not reviewer or not any(status == 1 for _, _, status in entries)):
            continue
        key = sha256(f"{int(controlled)}:{len(owner)}:{owner}:{name}".encode()).hexdigest()
        if target:
            reason = "企微工单的所属项目为标准选项，且只对应一个有效运营项目。"
        elif candidates:
            reason = "工单项目名称与可见项目相符，请核对归属。"
        else:
            reason = "未匹配到可查看的项目，请核对原工单的所属项目。"
        ref = entries[0][1] if len(entries) == 1 else f"{len(entries)} 份"
        yield Edge("technical_orders", f"orders:{month}:{key}", f"{month} · {name or '未填项目'} · 工单 {ref}",
                   f"/technical-orders?month={month}", reason, candidates, entries,
                   auto=bool(target), reviewer=reviewer, native=not candidates, kind="工单项目")


def _service(db, p, directory):
    ticket = CsTicket
    tickets = {t.id: t for t in db.execute(select(ticket.id, ticket.ticket_no, ticket.duplicate_of,
                ticket.handler_id, ticket.device, ticket.customer_name))}
    for item in tickets.values():
        title = f"客服工单 {item.ticket_no}"
        writer = _editor(p, "ticket:write", item.handler_id)
        if item.duplicate_of:
            first = tickets.get(item.duplicate_of)
            if first and first.id != item.id:
                yield Edge("service", f"duplicate:{item.id}", title, "/service", "工单已经标注对应的原始工单。",
                           [Target(f"ticket:{first.id}", first.ticket_no, "/service")],
                           first.id, auto=True, native=True, reviewer=writer, kind="重复工单")
            continue
        if item.device and (targets := directory.matches(item.device)):
            yield Edge("service", f"ticket:{item.id}", title, "/service",
                       "工单系统或设备名称与项目相同，请核实。", targets, [item.device, item.customer_name],
                       reviewer=writer, kind="客服项目")
    # The source replaces a whole year during synchronization. IDs and Excel row positions are unstable.
    # Aggregate in SQL, using only the fields visible in consultation records (no contact or free text).
    c = CsConsultRecord
    valid = (c.filled_at >= datetime(2000, 1, 1, tzinfo=TZ)) & (c.filled_at < datetime(2101, 1, 1, tzinfo=TZ))
    query = (select(c.year, c.project_name, func.count(c.id), func.count(c.id).filter(~c.resolved),
                    func.array_agg(c.owner_name.distinct())).where(valid | ~c.resolved)
             .group_by(c.year, c.project_name))
    for year, name, count, pending, owners in db.execute(query):
        target = directory.categories.get(name.strip())
        targets = [target] if target else directory.matches(name)
        if name.strip() in technical.PROJECT_CATEGORIES:
            targets = [t for t in targets if t.key.startswith("ops-project:")]
        writer = bool(p and p.can("ticket:write") and any(p.id in access.owner_ids(db, who) for who in owners))
        if not targets and (name.strip() in technical.PROJECT_CATEGORIES or not (writer and pending)):
            continue
        key = sha256(name.encode()).hexdigest()
        title = f"{year} 年 · {name or '未填项目'} · {count} 条咨询"
        if target:
            reason = "咨询表的所属项目与全局唯一的标准运营项目完全一致。"
        elif targets:
            reason = "按原表所属项目分组，请核对是否对应以下项目。"
        else:
            reason = f"其中 {pending} 条尚未解决，请核对咨询表中的所属项目。"
        yield Edge("service", f"consult:{year}:{key}", title, "/service/consult", reason,
                   targets, [year, name], auto=bool(target), reviewer=writer, native=not targets, kind="咨询归集")


def _competitors(db, p, directory, projects):
    update = MktCompetitorUpdate
    totals = (select(update.project_id, func.count(update.id), func.max(update.id))
              .where(update.project_id.in_(projects)).group_by(update.project_id))
    for i, count, latest in db.execute(totals):
        row = projects[i]
        label = f"{row.school_name} · {row.competitor_name}"
        yield Edge("competitor_projects", f"competitor-news:{i}", f"{label} · {count} 条动态", COMPETITORS,
                   "动态记录已有对应的对手项目编号。", [Target(f"competitor:{i}", label, COMPETITORS)],
                   [count, latest], auto=True, native=True, reviewer=_editor(p, "competitor_projects:write", row.created_by),
                   kind="对手动态")
    ids = directory.ids("competitors")
    if not ids:
        return
    by_identity = defaultdict(list)
    c = OpsCompetitor
    for item in db.execute(select(c.id, c.name, c.school_name, c.project_id, c.signed_on, c.expires_on)
                           .where(c.project_id.in_(ids))):
        if norm(item.name) and norm(item.school_name):
            by_identity[norm(item.name), norm(item.school_name)].append(item)
    for row in projects.values():
        candidates = []
        for item in by_identity.get((norm(row.competitor_name), norm(row.school_name)), ()):
            if ((item.signed_on and row.signed_on and item.signed_on != row.signed_on)
                    or (item.expires_on and row.expires_on and item.expires_on != row.expires_on)):
                continue
            candidates.append(Target(f"ops-competitor:{item.id}",
                                     f"{directory.ops[item.project_id].name} · {item.school_name} · {item.name} #{item.id}",
                                     f"/operations/{item.project_id}?tab=competitors"))
        if candidates:
            yield Edge("competitor_projects", f"ops-competitor:{row.id}", f"{row.school_name} · {row.competitor_name}",
                       COMPETITORS, "学校和对手名称相同，请核对是否为同一项目。", candidates, row.revision,
                       reviewer=_editor(p, "competitor_projects:write", row.created_by), kind="运营对手信息")


def _intel(db, p, competitors):
    by_vendor = defaultdict(list)
    for row in competitors.values():
        by_vendor[norm(row.competitor_name)].append(row)
    intel = MktIntel
    for item in db.execute(select(intel.id, intel.title, intel.source_name, intel.source_url,
                                  intel.competitor, intel.author_id, intel.tags, intel.updated_at)):
        writer = _editor(p, "intel:write", item.author_id)
        if writer and not (item.source_name or item.source_url):
            yield Edge("intel", f"intel-source:{item.id}", item.title, "/intel",
                       "情报未注明来源，请在情报页核实并补充。", [], item.updated_at,
                       reviewer=True, native=True, kind="补充来源")
        if not item.competitor:
            continue
        tags = {norm(tag) for tag in item.tags or [] if isinstance(tag, str)}
        targets = []
        for c in by_vendor.get(norm(item.competitor), ()):
            school = norm(c.school_name)
            if school and (school in tags or school in norm(item.title)):
                label = f"{c.school_name} · {c.competitor_name} #{c.id}"
                targets.append(Target(f"competitor:{c.id}", label, COMPETITORS))
        if targets:
            yield Edge("intel", f"intel:{item.id}", item.title, "/intel",
                       "对手名称相同，且标题或标签提到该学校，请核实对应项目。", targets, item.updated_at,
                       reviewer=writer, kind="对手情报")


def collect(db, p, modules, directory):
    if "tender_projects" in modules:
        yield from _tender_projects(db, p, directory)
    if "tender" in modules:
        yield from _documents(db, p, directory)
    if "technical_orders" in modules:
        yield from _technical_orders(db, p, directory)
    if "service" in modules:
        yield from _service(db, p, directory)
    if modules.intersection({"intel", "competitor_projects"}):
        projects = {}
        if directory.allowed("competitor_projects"):
            projects = {c.id: c for c in db.scalars(select(MktCompetitorProject))}
        if "competitor_projects" in modules and projects:
            yield from _competitors(db, p, directory, projects)
        if "intel" in modules:
            yield from _intel(db, p, projects)
