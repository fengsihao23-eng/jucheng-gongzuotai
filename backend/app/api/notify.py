"""站内通知（FR-12-02）：右上角铃铛。"""
from fastapi import APIRouter, Body, Depends
from sqlalchemy import String, cast, exists, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import Principal, get_principal
from app.core.response import ok, page_data
from app.models import BizCollectionEntry, BizCollectionFollowup, BizContract, OpsProject, OpsTask, OpsTaskDiscussion, OpsDigestSnapshot, SysNotify

router = APIRouter(prefix="/notifications", tags=["通知"])


def _current_reminders(db, p):
    from app.services import vehicle_notices
    from app.services.milestone_notices import TYPES, visible_ids

    # 在筛选未读与分页前识别仍有效的提醒。已读最新一条后，旧重复提醒不能重新出现。
    milestones = or_(SysNotify.msg_type.not_in(TYPES), SysNotify.id.in_(visible_ids(db, p)))
    vehicles = or_((SysNotify.msg_type != vehicle_notices.NOTICE) & SysNotify.ref_type.is_distinct_from(vehicle_notices.REF),
                   SysNotify.id.in_(vehicle_notices.visible_ids(db, p)))
    return milestones & vehicles


def _visible_notifications(db: Session, p: Principal):
    from app.services.collection_service import scoped
    from app.services.operations_notifications import project_assignment_access
    from app.services.operations_policy import member_clause, task_access
    from app.services import operations_scope as scope, operations_reports as reports
    from app.services import collection_followups, collection_reminders, key_projects, market_service, record_followups
    from app.models import BizProject, BizProjectMilestone, RptReport

    task_notice = ("ops_task", "ops_task_reminder")
    projects = select(BizProject.id).where(BizProject.is_deleted.is_(False))
    accessible_keys = projects.where(key_projects.membership_scope(p))
    accessible_general = projects.where(key_projects.membership_scope(p, is_key=False))
    visible_project_task = exists(select(BizProjectMilestone.id).where(
        cast(BizProjectMilestone.id, String) == func.split_part(SysNotify.ref_id, ":", 1),
        or_((SysNotify.ref_type == key_projects.REF) & BizProjectMilestone.project_id.in_(accessible_keys),
            (SysNotify.ref_type == key_projects.GENERAL_REF) & BizProjectMilestone.project_id.in_(accessible_general))))
    visible_team_notice = exists(select(BizProject.id).where(cast(BizProject.id, String) == SysNotify.ref_id,
        BizProject.is_deleted.is_(False), key_projects.membership_scope(p, is_key=None)))
    visible_milestone = exists(select(BizProjectMilestone.id).where(cast(BizProjectMilestone.id, String) == SysNotify.ref_id,
        BizProjectMilestone.project_id.in_(accessible_general)))
    report_refs = select(SysNotify.ref_id).where(SysNotify.user_id == p.id, SysNotify.channel == "inapp", SysNotify.ref_type == "rpt_report")
    hidden_reports = [str(row.id) for row in db.scalars(select(RptReport).where(
        RptReport.report_type.in_(market_service.TEAM_SCOPED_REPORT_TYPES), cast(RptReport.id, String).in_(report_refs))
        .execution_options(include_removed_records=True)) if not market_service.can_read_project_report(db, p, row, team_only=True)]
    from app.services import kb_service
    refs = db.scalars(select(SysNotify.ref_id).where(SysNotify.user_id == p.id,
                      SysNotify.channel == "inapp", SysNotify.ref_type == "kb_document").distinct())
    visible_kb = [ref for ref in refs if kb_service.eligible_notice(db, p, ref)]
    from app.services import kb_sharing
    refs = db.scalars(select(SysNotify.ref_id).where(SysNotify.user_id == p.id,
                      SysNotify.channel == "inapp", SysNotify.ref_type == "kb_share").distinct())
    visible_requests = [ref for ref in refs if kb_sharing.eligible_notice(db, p, ref)]
    from app.services import kb_privacy
    refs = db.scalars(select(SysNotify.ref_id).where(SysNotify.user_id == p.id,
                      SysNotify.channel == "inapp", SysNotify.ref_type == "import_batch").distinct())
    visible_imports = [ref for ref in refs if kb_privacy.eligible_import_notice(db, p, ref)]
    from app.services import hr_service
    hr_kinds = ("hr_alert", "hr_monthly")
    allowed_hr = [kind for kind in hr_kinds if hr_service.eligible_notice(p, kind)]
    scoped_refs = (*hr_kinds, "kb_share", "import_batch", "kb_document", "ops_project", *task_notice, "ops_discussion", "ops_request_reminder", "ops_digest", "collection_entry",
        key_projects.REF, key_projects.GENERAL_REF, key_projects.TEAM_REF, "biz_project", "milestone",
        "project_weekly", "morning_report", record_followups.NOTICE, collection_followups.REF_TYPE, collection_reminders.REF)
    visible_project = exists(select(OpsProject.id).where(
        cast(OpsProject.id, String) == SysNotify.ref_id, project_assignment_access(p)))
    visible_task = exists(select(OpsTask.id).where(
        cast(OpsTask.id, String) == func.split_part(SysNotify.ref_id, ":", 1), task_access(p, team_only=True)))
    discussion_types = ("ops_discussion", "ops_request_reminder")
    visible_discussion = exists(select(OpsTaskDiscussion.id).join(OpsTask, OpsTask.id == OpsTaskDiscussion.task_id).where(
        cast(OpsTaskDiscussion.id, String) == func.split_part(SysNotify.ref_id, ":", 1), task_access(p, team_only=True)))
    report_ids = []
    if p.has_menu("operations"):
        own_report_notices = select(SysNotify.ref_id).where(SysNotify.user_id == p.id, SysNotify.ref_type == "ops_digest")
        for report in db.scalars(select(OpsDigestSnapshot).where(cast(OpsDigestSnapshot.id, String).in_(own_report_notices),
                OpsDigestSnapshot.project_id.in_(scope.content_project_ids(db, p, "reports")),
                OpsDigestSnapshot.project_id.in_(select(OpsProject.id).where(member_clause(p))))):
            if reports.can_read(db, p, report):
                report_ids.append(str(report.id))
    visible_collection = exists(select(BizCollectionEntry.id).join(BizCollectionFollowup).where(
        cast(BizCollectionEntry.id, String) == SysNotify.ref_id,
        BizCollectionFollowup.contract_id.in_(scoped(p).with_only_columns(BizContract.id))))
    collection_refs = list(db.scalars(select(SysNotify.ref_id).where(SysNotify.user_id == p.id,
        SysNotify.channel == "inapp", SysNotify.ref_type == collection_followups.REF_TYPE).distinct()))
    collection_visible = collection_followups.visible_notice_refs(db, p, collection_refs)
    collection_rules = list(db.scalars(select(SysNotify.ref_id).where(SysNotify.user_id == p.id,
        SysNotify.channel == "inapp", SysNotify.ref_type == collection_reminders.REF).distinct()))
    rule_refs = collection_reminders.visible_notice_refs(db, p, collection_rules)
    q = select(SysNotify).where(SysNotify.user_id == p.id, SysNotify.channel == "inapp", _current_reminders(db, p),
        or_(SysNotify.ref_type.is_(None) & (SysNotify.msg_type != "project_weekly"), ~SysNotify.ref_type.in_(scoped_refs),
            visible_project_task,
            SysNotify.ref_type.in_(allowed_hr),
            (SysNotify.ref_type == "import_batch") & SysNotify.ref_id.in_(visible_imports),
            (SysNotify.ref_type == "kb_document") & SysNotify.ref_id.in_(visible_kb),
            (SysNotify.ref_type == "kb_share") & SysNotify.ref_id.in_(visible_requests),
            SysNotify.ref_type.in_((key_projects.TEAM_REF, "biz_project", "project_weekly")) & visible_team_notice,
            (SysNotify.ref_type == "milestone") & visible_milestone,
            (SysNotify.ref_type == record_followups.NOTICE) & SysNotify.ref_id.in_(record_followups.visible_notice_refs(db, p)),
            (SysNotify.ref_type == "ops_project") & visible_project,
            SysNotify.ref_type.in_(task_notice) & visible_task,
            SysNotify.ref_type.in_(discussion_types) & visible_discussion,
            (SysNotify.ref_type == "ops_digest") & SysNotify.ref_id.in_(report_ids),
            (SysNotify.ref_type == "collection_entry") & visible_collection & p.has_menu("collections"),
            (SysNotify.ref_type == collection_followups.REF_TYPE) & SysNotify.ref_id.in_(collection_visible),
            (SysNotify.ref_type == collection_reminders.REF) & SysNotify.ref_id.in_(rule_refs)))
    if hidden_reports:
        q = q.where(or_(SysNotify.ref_type.is_distinct_from("rpt_report"), SysNotify.ref_id.not_in(hidden_reports)))
    return q


def _count(q):
    return select(func.count()).select_from(q.subquery())


def unread_count(db: Session, p: Principal) -> int:
    return db.scalar(_count(_visible_notifications(db, p).where(SysNotify.read_status.is_(False))))


@router.get("")
def my_notifications(page: int = 1, page_size: int = 20, unread: bool = False,
                     p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from app.services.milestone_notices import display_content

    q = _visible_notifications(db, p)
    unread_q = q.where(SysNotify.read_status.is_(False))
    unread_n = db.scalar(_count(unread_q))
    if unread:
        q = unread_q
    total = unread_n if unread else db.scalar(_count(q))
    rows = db.scalars(q.order_by(SysNotify.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    items = [{"id": r.id, "type": r.msg_type, "title": r.title, "content": display_content(r), "link": r.link,
              "read": r.read_status, "created_at": r.created_at,
              **({"ref_type": r.ref_type, "ref_id": r.ref_id} if r.ref_type in {"kb_document", "import_batch"} else {})} for r in rows]
    return ok(page_data(items, total, page, page_size, unread=unread_n))


@router.post("/read")
def mark_read(ids: list[int] | None = Body(default=None, embed=True), p: Principal = Depends(get_principal),
              db: Session = Depends(get_db)):
    q = update(SysNotify).where(SysNotify.user_id == p.id, SysNotify.channel == "inapp", _current_reminders(db, p))
    if ids:
        q = q.where(SysNotify.id.in_(ids))
    db.execute(q.values(read_status=True))
    db.commit()
    return ok()


account = APIRouter(prefix="/account", tags=["个人中心"])


@account.get("/approvals")
def my_approvals(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """我提交的企微审批与自动登记结果（与 MCP oa.pending_approvals 同源）。"""
    from app.mcp_server.server import t_pending_approvals
    return ok(t_pending_approvals(db, p, type="submitted")["data"])


@account.get("/expenses")
def my_expenses(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from app.models import BizExpenseReport
    rows = db.scalars(select(BizExpenseReport).where(BizExpenseReport.applicant_id == p.id)
                      .order_by(BizExpenseReport.expense_date.desc()).limit(30)).all()
    return ok([{"approval_no": r.approval_no, "amount": r.amount, "category": r.category, "expense_date": r.expense_date,
                "project_code": r.project_code, "status": r.status, "pay_status": r.pay_status} for r in rows])
