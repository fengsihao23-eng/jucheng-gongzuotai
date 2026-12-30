"""运营项目跟进：任务、学校基础资料、产品库及手工收入。"""
from datetime import date
from typing import Literal
from decimal import Decimal
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.feedback_payload import FeedbackPayload, attachment_request_schema, feedback_payload
from app.core.db import get_db
from app.core.deps import Principal, require_menu, require_recent_login
from app.core.deletion import DeletionIn, verify_deletion
from app.core.response import forbidden, ok
from app.models import LogOperation, OpsProduct, OpsProject, SysUser
from app.schemas.operations import (ArchiveIn, BatchMembersIn, CompetitorEditIn, CompetitorIn, DelayReasonIn, DelayReviewIn, DraftIn, EquipmentIn, FeedbackIn, IncomeIn, MemberIn, Month, ProductIn,
                                    ProjectIn, ProjectProgressEntriesIn, ProjectProgressIn, ReviewIn, SchoolIn, TaskIn, TaskPatch, TaskSource)
from app.services import notify_service
from app.services import operations_deadlines as deadlines
from app.services import operations_service as ops
from app.services import operations_plans as plans
from app.services import operations_digest as digest, operations_policy as policy, campus_income_file as income_file
from app.services import campus_proposal
from app.services import operations_followup as followups
from app.services import operations_reports as op_reports
from app.services import operations_scope as content_scope, operations_workspace as workspace, operations_income_feed as income_feed
from app.schemas.operations_workspace import (IncomeFeedIn, MemberViewIn, OutreachGoalIn, ProjectControlIn,
                                              ProjectUserCategory, ProjectUserEditIn, ProjectUserIn, SchoolRegionIn)
from app.schemas.operations import DiscussionIn, SchoolVisitIn, SchoolTransitionIn, DigestGenerateIn, DigestPreferenceIn
from app.schemas.operations_assets import AssetMovementIn, MaintenanceIn, MaintenanceKind
from app.services import operations_assets as assets
from app.services import operations_competitors as competitors
from app.services import operations_users as project_users
from app.services import sports_after_sales

router = APIRouter(prefix="/operations", tags=["operations"])
Menu = Depends(require_menu("operations"))


@router.get("/sports-after-sales/feed", include_in_schema=False)
def sports_report_feed(request: Request, db: Session = Depends(get_db)):
    data = sports_after_sales.feed(db, request.headers.get("X-Sports-Feed-Key", ""))
    return ok(data, headers={"Cache-Control": "no-store"})


@router.get("/{project_id}/after-sales")
def sports_report(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    project = ops.get_project(db, p, project_id)
    content_scope.require(db, p, project, "after_sales")
    return ok(sports_after_sales.view(db, p, project), headers={"Cache-Control": "no-store"})


@router.post("/{project_id}/after-sales/sync")
def sync_sports_report(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    project = ops.get_project(db, p, project_id)
    content_scope.require(db, p, project, "after_sales")
    return ok(sports_after_sales.sync(db, p, project), headers={"Cache-Control": "no-store"})


@router.get("/{project_id}/income/operations-performance")
def operations_performance_income(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import operations_daily_income

    project = ops.get_project(db, p, project_id)
    content_scope.require(db, p, project, "income")
    return ok(operations_daily_income.monthly_performance(db, p, project), headers={"Cache-Control": "no-store"})


@router.get("/{project_id}/income/daily-receipts")
def daily_receipts(project_id: int, month: str = Query("", pattern=r"^(?:20[0-9]{2}-(?:0[1-9]|1[0-2]))?$"),
                   day: date | None = None, page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
                   p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import operations_daily_income

    project = ops.get_project(db, p, project_id)
    content_scope.require(db, p, project, "income")
    return ok(operations_daily_income.view(db, p, project, month, day, page, size),
              headers={"Cache-Control": "no-store"})


@router.post("/{project_id}/income/xiyou-orders/preview")
def preview_xiyou_orders(project_id: int, file: UploadFile = File(...), p: Principal = Menu,
                         db: Session = Depends(get_db)):
    from app.services import operations_xiyou as xiyou

    project = xiyou.upload_project(db, p, project_id)
    report, _, _ = xiyou.prepare(db, project, file.file.read(xiyou.MAX_BYTES + 1), file.filename or "")
    return ok(report, headers={"Cache-Control": "no-store"})


@router.post("/{project_id}/income/xiyou-orders/confirm")
def confirm_xiyou_orders(project_id: int, file: UploadFile = File(...),
                         expected_preview: str = Form(..., pattern=r"^[0-9a-f]{64}$"),
                         p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import operations_xiyou as xiyou

    project = xiyou.upload_project(db, p, project_id, lock=True)
    report = xiyou.confirm(db, project, p.id, file.file.read(xiyou.MAX_BYTES + 1), file.filename or "", expected_preview)
    db.commit()
    return ok(report, headers={"Cache-Control": "no-store"})


@router.get("/{project_id}/warehouse")
def warehouse(project_id: int, scrap: bool = False, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(assets.overview(db, p, project_id, scrap=scrap))


@router.get("/{project_id}/warehouse/wecom-report")
def warehouse_wecom_report(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import operations_warehouse_reports

    project = ops.get_project(db, p, project_id)
    content_scope.require(db, p, project, "warehouse")
    return ok(operations_warehouse_reports.view(db, p, project), headers={"Cache-Control": "no-store"})


@router.post("/{project_id}/warehouse/wecom-report/sync")
def sync_warehouse_wecom_report(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import operations_warehouse_reports

    project = ops.get_project(db, p, project_id)
    content_scope.require(db, p, project, "warehouse")
    return ok(operations_warehouse_reports.sync(db, p, project), headers={"Cache-Control": "no-store"})


@router.post("/{project_id}/warehouse/movements")
def stock_movement(project_id: int, body: AssetMovementIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = assets.move(db, p, project_id, body)
    db.commit()
    return ok({"id": row.id})


@router.get("/{project_id}/maintenance")
def maintenance_records(project_id: int, kind: MaintenanceKind, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(assets.records(db, p, project_id, kind))


@router.post("/{project_id}/maintenance")
def create_maintenance(project_id: int, body: MaintenanceIn, p: Principal = Menu, db: Session = Depends(get_db)):
    result = assets.save_record(db, p, project_id, body)
    db.commit()
    return ok(result)


@router.put("/{project_id}/maintenance/{record_id}")
def update_maintenance(project_id: int, record_id: int, body: MaintenanceIn, p: Principal = Menu, db: Session = Depends(get_db)):
    result = assets.save_record(db, p, project_id, body, record_id)
    db.commit()
    return ok(result)


@router.get("/{project_id}/maintenance/{record_id}/history")
def maintenance_history(project_id: int, record_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(assets.record_history(db, p, project_id, record_id))


@router.get("")
def list_operations(keyword: str = "", category: str = "", key_only: bool = False,
                    p: Principal = Menu, db: Session = Depends(get_db)):
    """本人参与或获管理授权的运营项目，以及当前待办。"""
    return ok(ops.list_projects(db, p, keyword, category, key_only))


@router.get("/options")
def options(project_id: int | None = None, p: Principal = Menu, db: Session = Depends(get_db)):
    project = ops.get_project(db, p, project_id) if project_id else None
    manager = ops.can_create(p) or (project and ops.role(db, p, project) == "manager")
    q = select(SysUser).where(SysUser.status == 1, SysUser.is_deleted.is_(False)).order_by(SysUser.id)
    if not manager:
        q = q.where(SysUser.id.in_([m["user_id"] for m in ops.members(db, project)] if project else [p.id]))
    return ok({"users": [{"id": u.id, "name": u.name, "dept": u.dept_code, "department": u.department.name if u.department else None} for u in db.scalars(q)],
               "categories": ops.project_categories(db, p),
               **content_scope.feature_options(project),
               **(plans.options(db, p, project) if project else {})})


@router.get("/digest")
def operation_digest(mode: Literal["week", "month"] = "week", period: str = "", project_id: int | None = None,
                     mine: bool = False, owner_id: int | None = None, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(digest.period_summary(db, p, mode, period, project_id, mine, owner_id))


@router.get("/monthly")
def monthly_plan(month: Month | None = None, owner_id: int | None = None, project_id: int | None = None,
                 mine: bool = False, source: TaskSource | None = None,
                 review_mine: bool = False, delay_review_mine: bool = False, p: Principal = Menu, db: Session = Depends(get_db)):
    """按月查询负责人计划、公司安排及自行安排；stats 和 owner_stats 含按时、逾期完成和未完成数。"""
    return ok(plans.monthly(db, p, month, owner_id, project_id, mine, source, review_mine, delay_review_mine))


@router.get("/digest/reports")
def saved_digests(project_id: int | None = None, mode: Literal["week", "month"] | None = None,
                  period: str = "", mine: bool = False, owner_id: int | None = None, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok({"items": op_reports.listing(db, p, project_id, mode, period, mine, owner_id)})


@router.post("/digest/reports")
def generate_digest(body: DigestGenerateIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = op_reports.generate(db, p, **body.model_dump())
    db.commit()
    return ok(op_reports.get(db, p, row.id))


@router.get("/digest/reports/{report_id}")
def saved_digest(report_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(op_reports.get(db, p, report_id))


@router.get("/{project_id}/digest-settings")
def digest_settings(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(op_reports.preferences(db, p, project_id))


@router.put("/{project_id}/digest-settings")
def save_digest_settings(project_id: int, body: DigestPreferenceIn, p: Principal = Menu, db: Session = Depends(get_db)):
    op_reports.set_preferences(db, p, project_id, body)
    db.commit()
    return ok(op_reports.preferences(db, p, project_id))


@router.get("/products")
def product_library(keyword: str = "", p: Principal = Menu, db: Session = Depends(get_db)):
    """检索可访问项目的产品库，供跨项目复用。"""
    q = select(OpsProduct, OpsProject.name).join(OpsProject, OpsProject.id == OpsProduct.project_id).where(
        OpsProduct.project_id.in_(ops.reusable_product_project_ids(db, p)))
    if keyword:
        q = q.where(OpsProduct.name.ilike(f"%{keyword}%"))
    return ok({"items": [{**ops.product_dict(r), "source_project": name} for r, name in db.execute(q.order_by(OpsProduct.id.desc()))]})


@router.get("/{project_id}/product-choices")
def product_choices(project_id: int, section: Literal["procurement", "warehouse", "scrap"],
                    p: Principal = Menu, db: Session = Depends(get_db)):
    project = ops.get_project(db, p, project_id)
    ops.manage(db, p, project)
    content_scope.require(db, p, project, section)
    q = select(OpsProduct, OpsProject.name).join(OpsProject, OpsProject.id == OpsProduct.project_id).where(
        OpsProduct.project_id.in_(ops.reusable_product_project_ids(db, p, project.id)))
    items = []
    for row, name in db.execute(q.order_by(OpsProduct.id.desc())):
        item = {"id": row.id, "name": row.name}
        if section == "procurement":
            item.update(brand=row.brand, model=row.model, reference_price=row.reference_price, source_project=name)
        items.append(item)
    return ok({"items": items})


@router.post("")
def create_operation(body: ProjectIn, p: Principal = Menu, db: Session = Depends(get_db)):
    project = ops.save_project(db, p, body)
    db.commit()
    return ok({**ops.project_dict(db, p, project), "feature_settings": content_scope.feature_settings(db, project)})


@router.delete("/{project_id}")
def delete_operation(project_id: int, body: DeletionIn, p: Principal = Menu, db: Session = Depends(get_db)):
    """删除运营项目：仅梁道灿、冯思皓、聚成数智管理员，软删除并留审计。"""
    project = ops.get_project(db, p, project_id)
    verify_deletion(db, body)
    return ok(ops.delete_project(db, p, project))


@router.get("/tasks")
def operation_tasks(project_id: int | None = None, mine: bool = False, archived: bool = False,
                    p: Principal = Menu, db: Session = Depends(get_db)):
    if project_id:
        ops.get_project(db, p, project_id)
    return ok({"items": ops.tasks(db, p, project_id, mine, archived=archived)})


@router.get("/tasks/{task_id}")
def operation_task(task_id: int, archived: bool = False, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(ops.task_detail(db, p, task_id, archived=archived))


@router.put("/tasks/{task_id}", openapi_extra=attachment_request_schema(TaskPatch))
def edit_operation_task(task_id: int, background: BackgroundTasks, p: Principal = Menu, db: Session = Depends(get_db),
                        submission: FeedbackPayload[TaskPatch] = Depends(feedback_payload(TaskPatch, payload_label="任务内容"))):
    notices = []
    task = ops.edit_task(db, p, task_id, submission.body, notice_ids=notices)
    submission.uploads.save(db, p, task)
    submission.uploads.commit(db)
    if notices:
        background.add_task(notify_service.deliver_committed, notices)
    return ok(ops.task_detail(db, p, task_id))


@router.delete("/tasks/{task_id}")
def delete_task(task_id: int, body: DeletionIn, p: Principal = Menu, db: Session = Depends(get_db)):
    verify_deletion(db, body)
    ops.delete_task(db, p, task_id)
    db.commit()
    return ok()


@router.post("/tasks/{task_id}/archive")
def archive_operation_task(task_id: int, body: ArchiveIn, request: Request, p: Principal = Menu, db: Session = Depends(get_db)):
    require_recent_login(request)
    policy.archive(db, p, task_id, body.reason)
    db.commit()
    return ok()


@router.post("/tasks/{task_id}/restore")
def restore_operation_task(task_id: int, request: Request, p: Principal = Menu, db: Session = Depends(get_db)):
    require_recent_login(request)
    policy.archive(db, p, task_id, "", restore=True)
    db.commit()
    return ok(ops.task_detail(db, p, task_id))


@router.post("/tasks/{task_id}/feedback")
def operation_feedback(task_id: int, p: Principal = Menu, db: Session = Depends(get_db),
                       submission: FeedbackPayload[FeedbackIn] = Depends(feedback_payload(FeedbackIn))):
    """反馈本人有权查看且可反馈的项目任务，保留节点完成记录、结果和下一步安排。"""
    ops.feedback(db, p, task_id, submission.body, uploads=submission.uploads)
    submission.uploads.commit(db)
    return ok(ops.task_detail(db, p, task_id))


@router.post("/tasks/{task_id}/review")
def review_operation_task(task_id: int, body: ReviewIn, background: BackgroundTasks, p: Principal = Menu, db: Session = Depends(get_db)):
    """指定审核人对最新任务版本完成当前级别审核；部门通过后才能进入公司审核。"""
    notices = []
    plans.review_task(db, p, task_id, body, notice_ids=notices)
    db.commit()
    if notices:
        background.add_task(notify_service.deliver_committed, notices)
    return ok(ops.task_detail(db, p, task_id))


@router.post("/tasks/{task_id}/discussions")
def discuss_task(task_id: int, body: DiscussionIn, background: BackgroundTasks, p: Principal = Menu, db: Session = Depends(get_db)):
    notices = []
    followups.add_discussion(db, p, task_id, body, notice_ids=notices)
    db.commit()
    if notices:
        background.add_task(notify_service.deliver_committed, notices)
    return ok(ops.task_detail(db, p, task_id))


@router.post("/tasks/{task_id}/delay-reason")
def submit_operation_delay_reason(task_id: int, body: DelayReasonIn, p: Principal = Menu, db: Session = Depends(get_db)):
    """在原任务补充或更正延期原因。提交新版本时保留已有说明和复核记录。"""
    deadlines.submit_reason(db, p, task_id, body)
    db.commit()
    return ok(ops.task_detail(db, p, task_id))


@router.post("/tasks/{task_id}/delay-review")
def review_operation_delay(task_id: int, body: DelayReviewIn, p: Principal = Menu, db: Session = Depends(get_db)):
    """有公司审核权限的人认可或不认可指定版本的延期原因；决定不改变任务完成日期和原定期限。"""
    deadlines.review_reason(db, p, task_id, body)
    db.commit()
    return ok(ops.task_detail(db, p, task_id))


@router.post("/tasks/{task_id}/draft")
def draft_feedback(task_id: int, body: DraftIn, p: Principal = Menu, db: Session = Depends(get_db)):
    """只整理用户提供的反馈文字；不提交、不改变任务状态。"""
    task = ops.get_task(db, p, task_id)
    project = ops.get_project(db, p, task.project_id)
    if not ops.can_feedback(db, p, project, task):
        raise forbidden("当前账号没有这条运营任务的反馈权限")
    return ok(followups.draft_progress(body.text))


@router.get("/{project_id}")
def operation_detail(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(ops.project_detail(db, p, project_id))


@router.put("/{project_id}")
def edit_operation(project_id: int, body: ProjectIn, p: Principal = Menu, db: Session = Depends(get_db)):
    ops.save_project(db, p, body, project_id)
    db.commit()
    return ok(ops.project_detail(db, p, project_id))


@router.get("/{project_id}/brief")
def operation_brief(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    """生成基于已录入事实的进展摘要，包含任务、节点、投入与收入来源。"""
    return ok(ops.brief(db, p, project_id))


@router.get("/{project_id}/competitors")
def list_competitors(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(competitors.listing(db, p, project_id), headers={"Cache-Control": "no-store"})


@router.post("/{project_id}/competitors")
def add_competitor(project_id: int, body: CompetitorIn, p: Principal = Menu, db: Session = Depends(get_db)):
    result = competitors.save(db, p, project_id, body)
    db.commit()
    return ok(result)


@router.put("/{project_id}/competitors/{competitor_id}")
def edit_competitor(project_id: int, competitor_id: int, body: CompetitorEditIn, p: Principal = Menu,
                    db: Session = Depends(get_db)):
    result = competitors.save(db, p, project_id, body, competitor_id)
    db.commit()
    return ok(result)


@router.get("/{project_id}/user-list")
def list_project_users(project_id: int, category: ProjectUserCategory, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(project_users.listing(db, p, project_id, category), headers={"Cache-Control": "no-store"})


@router.post("/{project_id}/user-list")
def add_project_user(project_id: int, body: ProjectUserIn, p: Principal = Menu, db: Session = Depends(get_db)):
    result = project_users.save(db, p, project_id, body)
    db.commit()
    return ok(result)


@router.put("/{project_id}/user-list/{user_id}")
def edit_project_user(project_id: int, user_id: int, body: ProjectUserEditIn, p: Principal = Menu, db: Session = Depends(get_db)):
    result = project_users.save(db, p, project_id, body, user_id)
    db.commit()
    return ok(result)


@router.get("/{project_id}/progress")
def project_progress_history(project_id: int, before_id: int | None = Query(None, gt=0), p: Principal = Menu, db: Session = Depends(get_db)):
    """按最新在前读取项目进度情况、问题、下一步计划及计划完成日期。"""
    return ok(ops.project_progress(db, p, project_id, before_id))


@router.post("/{project_id}/progress")
def record_project_progress(project_id: int, p: Principal = Menu, db: Session = Depends(get_db),
                            submission: FeedbackPayload[ProjectProgressIn] = Depends(feedback_payload(ProjectProgressIn))):
    """仅保存项目情况说明；保留旧接口，不新增待跟进事项。新填写项目进度请使用 record_project_progress_entries。"""
    result = ops.record_project_progress(db, p, project_id, submission.body, uploads=submission.uploads)
    submission.uploads.commit(db)
    return ok(result)


@router.post("/{project_id}/progress/entries")
def record_project_progress_entries(project_id: int, p: Principal = Menu, db: Session = Depends(get_db),
                                    submission: FeedbackPayload[ProjectProgressEntriesIn] = Depends(
                                        feedback_payload(ProjectProgressEntriesIn, group_count=lambda body: len(body.entries)))):
    """一次填写一条或多条进度。每条同时给出下一步和计划日期时，新增一条归项目负责人的可跟踪计划；无计划则仅保存汇报。已有事项更新请用任务反馈。"""
    body = submission.body
    result = ops.record_project_progress_entries(db, p, project_id, body.entries, body.expected_owner_id, uploads=submission.uploads)
    submission.uploads.commit(db)
    return ok(result)


@router.post("/{project_id}/members")
def save_operation_member(project_id: int, body: MemberIn, p: Principal = Menu, db: Session = Depends(get_db)):
    ops.set_member(db, p, project_id, body)
    db.commit()
    return ok(ops.members(db, ops.get_project(db, p, project_id)))


@router.post("/{project_id}/members/batch")
def add_project_members(project_id: int, body: BatchMembersIn, p: Principal = Menu, db: Session = Depends(get_db)):
    project = ops.get_project(db, p, project_id, lock=True)
    ops.manage(db, p, project)
    existing = {m["user_id"] for m in ops.members(db, project)}
    added = sorted(set(body.user_ids) - existing)
    for uid in added:
        ops.set_member(db, p, project_id, MemberIn(user_id=uid, role=body.role))
    db.commit()
    return ok({"added": len(added), "already_member": len(set(body.user_ids)) - len(added), "items": ops.members(db, project)})


@router.delete("/{project_id}/members/{user_id}")
def remove_operation_member(project_id: int, user_id: int, body: DeletionIn, transfer: bool = False, p: Principal = Menu,
                            db: Session = Depends(get_db)):
    """移除团队成员；transfer=true 时把其未完成任务/待审任务转交给项目负责人。"""
    verify_deletion(db, body)
    ops.remove_member(db, p, project_id, user_id, transfer=transfer)
    db.commit()
    return ok()


@router.post("/{project_id}/tasks", openapi_extra=attachment_request_schema(TaskIn))
def create_operation_task(project_id: int, background: BackgroundTasks, p: Principal = Menu, db: Session = Depends(get_db),
                          submission: FeedbackPayload[TaskIn] = Depends(feedback_payload(TaskIn, payload_label="任务内容"))):
    notices = []
    task = ops.create_task(db, p, project_id, submission.body, notice_ids=notices)
    submission.uploads.save(db, p, task)
    submission.uploads.commit(db)
    if notices:
        background.add_task(notify_service.deliver_committed, notices)
    return ok(ops.task_detail(db, p, task.id))


@router.post("/{project_id}/proposal")
def draft_proposal(project_id: int, body: campus_proposal.ProposalIn, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(campus_proposal.draft(db, p, project_id, body))


@router.post("/{project_id}/income-file/preview")
async def preview_campus_income(project_id: int, file: UploadFile = File(...), p: Principal = Menu, db: Session = Depends(get_db)):
    report, _, batch = income_file.prepare(db, p, project_id, await file.read(income_file.MAX_BYTES + 1), file.filename or "")
    return ok({**report, "already_imported": bool(batch)})


@router.post("/{project_id}/income-file/confirm")
async def confirm_campus_income(project_id: int, file: UploadFile = File(...), expected_sha: str = Form(...),
                                expected_rows: int = Form(...), expected_amount: Decimal = Form(...),
                                p: Principal = Menu, db: Session = Depends(get_db)):
    result = income_file.confirm(db, p, project_id, await file.read(income_file.MAX_BYTES + 1), file.filename or "",
                                 expected_sha, expected_rows, expected_amount)
    db.commit()
    return ok(result)


@router.post("/{project_id}/schools")
def create_school(project_id: int, body: SchoolIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = ops.save_school(db, p, project_id, body)
    db.commit()
    return ok({"id": row.id})


@router.get("/{project_id}/schools/{school_id}/history")
def school_history(project_id: int, school_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    """学校阶段、跟进安排和基础资料的变更记录。"""
    project = ops.get_project(db, p, project_id)
    content_scope.require(db, p, project, "outreach")
    if not ops.has_project_content(db, p, project):
        raise forbidden("仅项目成员可查看学校资料")
    ops.school(db, project_id, school_id)
    rows = db.execute(select(LogOperation, SysUser.name).outerjoin(SysUser, SysUser.id == LogOperation.user_id)
        .where(LogOperation.target_type == "ops_school", LogOperation.target_id == str(school_id))
        .order_by(LogOperation.id.desc())).all()
    def permitted(value):
        if not value:
            return value
        return value if content_scope.can(db, p, project, "procurement") else {k: v for k, v in value.items() if k not in {"labor_cost", "other_cost"}}
    return ok({"items": [{"id": row.id, "author": name or "系统", "at": row.created_at,
                          "before": permitted(row.before), "after": permitted(row.after)} for row, name in rows]})


@router.get("/{project_id}/member-visibility")
def member_visibility(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(content_scope.members_config(db, p, ops.get_project(db, p, project_id)))


@router.put("/{project_id}/member-visibility/{user_id}")
def save_member_visibility(project_id: int, user_id: int, body: MemberViewIn, p: Principal = Menu, db: Session = Depends(get_db)):
    content_scope.save_member_view(db, p, project_id, user_id, body)
    db.commit()
    return ok(content_scope.members_config(db, p, ops.get_project(db, p, project_id)))


@router.get("/{project_id}/controls")
def project_controls(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    project = ops.get_project(db, p, project_id)
    ops.manage(db, p, project)
    content_scope.require(db, p, project, "settings")
    sections = content_scope.view(db, p, project)["sections"]
    from app.services import project_service
    projects = list(db.scalars(project_service.visible_query(p))) if "funds" in sections and p.has_menu("projects") else []
    return ok({**content_scope.controls(db, project_id), "members": ops.members(db, project) if "reports" in sections else [],
        "business_projects": [{"code": x.project_code, "name": x.name} for x in projects]})


@router.put("/{project_id}/controls")
def save_project_controls(project_id: int, body: ProjectControlIn, p: Principal = Menu, db: Session = Depends(get_db)):
    content_scope.save_controls(db, p, project_id, body)
    db.commit()
    return ok(content_scope.controls(db, project_id))


@router.get("/{project_id}/outreach-goals")
def outreach_goals(project_id: int, year: int | None = Query(None, ge=2000, le=2100), region: str = "", owner_id: int | None = None,
                   p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(workspace.outreach(db, p, project_id, year, region, owner_id))


@router.post("/{project_id}/outreach-goals")
def save_outreach_goal(project_id: int, body: OutreachGoalIn, p: Principal = Menu, db: Session = Depends(get_db)):
    result = workspace.save_goal(db, p, project_id, body)
    db.commit()
    return ok(result)


@router.put("/{project_id}/schools/{school_id}/region")
def save_school_region(project_id: int, school_id: int, body: SchoolRegionIn, p: Principal = Menu, db: Session = Depends(get_db)):
    workspace.region_update(db, p, project_id, school_id, body.region)
    db.commit()
    return ok()


@router.get("/{project_id}/income-board")
def income_board(project_id: int, year: int | None = Query(None, ge=2000, le=2100), region: str = "", period: str = "all",
                 p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(workspace.income_board(db, p, project_id, year, region, period))


@router.post("/{project_id}/income-feed/preview")
def preview_income_feed(project_id: int, body: IncomeFeedIn, p: Principal = Menu, db: Session = Depends(get_db)):
    report, _, _ = income_feed.prepare(db, p, project_id, body)
    return ok(report)


@router.post("/{project_id}/income-feed/confirm")
def confirm_income_feed(project_id: int, body: IncomeFeedIn, p: Principal = Menu, db: Session = Depends(get_db)):
    result = income_feed.confirm(db, p, project_id, body)
    db.commit()
    return ok(result)


@router.get("/{project_id}/funds")
def project_funds(project_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok(workspace.funds(db, p, project_id))


@router.put("/{project_id}/schools/{school_id}")
def edit_school(project_id: int, school_id: int, body: SchoolIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = ops.save_school(db, p, project_id, body, school_id)
    db.commit()
    return ok({"id": row.id})


@router.delete("/{project_id}/schools/{school_id}")
def delete_school(project_id: int, school_id: int, body: DeletionIn, p: Principal = Menu, db: Session = Depends(get_db)):
    """删除学校，连带设备清单、每日收入、跟进记录与年度目标，并解除任务关联。"""
    verify_deletion(db, body)
    result = ops.delete_school(db, p, project_id, school_id)
    db.commit()
    return ok(result)


@router.get("/{project_id}/schools/{school_id}/visits")
def visits(project_id: int, school_id: int, p: Principal = Menu, db: Session = Depends(get_db)):
    return ok({"items": followups.school_visits(db, p, project_id, school_id)})


@router.post("/{project_id}/schools/{school_id}/visits")
def add_visit(project_id: int, school_id: int, p: Principal = Menu, db: Session = Depends(get_db),
              submission: FeedbackPayload[SchoolVisitIn] = Depends(feedback_payload(SchoolVisitIn))):
    row = followups.add_visit(db, p, project_id, school_id, submission.body, uploads=submission.uploads)
    submission.uploads.commit(db)
    return ok({"id": row.id})


@router.post("/{project_id}/schools/{school_id}/visits/draft")
def draft_school_visit(project_id: int, school_id: int, body: DraftIn, p: Principal = Menu, db: Session = Depends(get_db)):
    """整理市场开拓反馈草稿。"""
    followups.school_access(db, p, project_id, school_id, write=True)
    return ok(followups.draft_progress(body.text))


@router.post("/{project_id}/schools/{school_id}/transition")
def transition_school(project_id: int, school_id: int, body: SchoolTransitionIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = followups.transition(db, p, project_id, school_id, body)
    db.commit()
    return ok({"id": row.id, "stage": row.stage})


@router.post("/{project_id}/products")
def create_product(project_id: int, body: ProductIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = ops.save_product(db, p, project_id, body)
    db.commit()
    return ok(ops.product_dict(row))


@router.put("/{project_id}/products/{product_id}")
def edit_product(project_id: int, product_id: int, body: ProductIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = ops.save_product(db, p, project_id, body, product_id)
    db.commit()
    return ok(ops.product_dict(row))


@router.post("/{project_id}/schools/{school_id}/equipment")
def add_school_equipment(project_id: int, school_id: int, body: EquipmentIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = ops.save_equipment(db, p, project_id, school_id, body)
    db.commit()
    return ok({"id": row.id})


@router.put("/{project_id}/schools/{school_id}/equipment/{equipment_id}")
def edit_school_equipment(project_id: int, school_id: int, equipment_id: int, body: EquipmentIn,
                          p: Principal = Menu, db: Session = Depends(get_db)):
    row = ops.save_equipment(db, p, project_id, school_id, body, equipment_id)
    db.commit()
    return ok({"id": row.id})


@router.post("/{project_id}/schools/{school_id}/income")
def add_school_income(project_id: int, school_id: int, body: IncomeIn, p: Principal = Menu, db: Session = Depends(get_db)):
    row = ops.save_income(db, p, project_id, school_id, body)
    db.commit()
    return ok({"id": row.id})


@router.put("/{project_id}/schools/{school_id}/income/{income_id}")
def edit_school_income(project_id: int, school_id: int, income_id: int, body: IncomeIn,
                       p: Principal = Menu, db: Session = Depends(get_db)):
    row = ops.save_income(db, p, project_id, school_id, body, income_id)
    db.commit()
    return ok({"id": row.id})
