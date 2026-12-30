"""One project content policy for pages, reports, notifications and assistant calls."""
from sqlalchemy import select
from app.core.audit import log_op
from app.core.config import settings
from app.core.permission_catalog import OPERATION_SECTIONS
from app.core.response import bad_request, conflict, forbidden
from app.models import OpsMember, OpsMemberView, OpsProject, OpsProjectControl, OpsProjectFeatures, SysUser

LEGACY_SECTIONS = {"tasks", "progress", "outreach", "procurement", "income", "products",
                   "team", "reports", "funds", "competitors", "warehouse", "settings"}
ALARM_FEATURES = {"device_maintenance", "arrears", "collection_maintenance", "customers", "warehouse", "scrap"}
SECTIONS = {**OPERATION_SECTIONS, "tasks": "任务情况", "arrears": "欠费维护"}
SCHOOL_FEATURES = {"outreach", "procurement", "income"}


def sports_project(project):
    return bool(project and project.id == settings.sports_after_sales_project_id
                and project.name.strip() == "体育综合" and project.status != "deleted")


def feature_options(project=None):
    common = {"tasks", "team", "competitors", "progress", "reports", "outreach", "user_list", "settings"}
    presets = {"campus": common | LEGACY_SECTIONS, "alarm": common | ALARM_FEATURES | {"products"},
               "general": common}
    return {"features": [{"value": key, "label": label, "required": False, "depends_on": []}
                         for key, label in SECTIONS.items() if key != "after_sales" or sports_project(project)],
            "feature_presets": {name: [key for key in SECTIONS if key in keys] for name, keys in presets.items()}}


def _legacy_features(project):
    return LEGACY_SECTIONS | (ALARM_FEATURES if project.name.strip() == "一键报警" else set())


def enabled_features(db, project):
    row = db.get(OpsProjectFeatures, project.id)
    return set(row.sections) if row else _legacy_features(project)


def feature_settings(db, project):
    row = db.get(OpsProjectFeatures, project.id)
    enabled = set(row.sections) if row else _legacy_features(project)
    return {"configured": bool(row), "revision": row.revision if row else 0,
            "sections": [key for key in SECTIONS if key in enabled],
            "legacy_campus_income": row.legacy_campus_income if row else project.name == "智慧校园"}


def save_features(db, p, project, sections, expected_revision, *, creating, legacy_campus_income=False):
    before = feature_settings(db, project)
    if not creating and expected_revision != before["revision"]:
        raise conflict("项目标准功能已变化，请刷新后重试")
    chosen = set(sections)
    if "after_sales" in chosen and not sports_project(project):
        raise bad_request("售后处理登记仅适用于已绑定的体育综合项目")
    selected = [key for key in SECTIONS if key in chosen]
    row = db.get(OpsProjectFeatures, project.id)
    if row and row.sections == selected:
        return
    if not row:
        row = OpsProjectFeatures(project_id=project.id, revision=0, legacy_campus_income=legacy_campus_income)
    row.sections, row.updated_by, row.revision = selected, p.id, row.revision + 1
    db.add(row)
    db.flush()
    log_op(db, p.id, "operations.project.features", "ops_project", project.id, before=before,
           after=feature_settings(db, project))


def _view(p, role, enabled, member_view):
    """单个项目和批量目录复用同一分区交集与任务范围规则。"""
    from app.services import operations_service as ops
    if role is None:
        return {"sections": [], "task_scope": "self", "revision": 0, "managed": False}
    if not ops.can_manage_all(p):
        enabled = {key for key in enabled if p.has_section("operations", key)}
    if role != "manager":
        enabled.discard("settings")
    if role == "manager" or ops.can_view_all(p):
        member_view = None
    return {"sections": [key for key in (member_view.sections if member_view else SECTIONS) if key in enabled],
            "task_scope": member_view.task_scope if member_view else "team",
            "revision": member_view.revision if member_view else 0, "managed": role == "manager"}


def view(db, p, project):
    from app.services import operations_service as ops
    role = ops.role(db, p, project)
    member_view = None
    if role and role != "manager" and not ops.can_view_all(p):
        member_view = db.get(OpsMemberView, (project.id, p.id))
    return _view(p, role, enabled_features(db, project), member_view)


def visible_views(db, p):
    """按项目编号返回 (id, 分区与任务范围, 本人团队角色)，不加载负责人和其他团队成员。"""
    from app.services import operations_service as ops
    if not p.has_menu("operations"):
        return []
    query = (ops.visible_projects(p).with_only_columns(
        OpsProject.id, OpsProject.name, OpsProject.owner_id, OpsProject.status,
        OpsProjectFeatures.sections.label("features"), OpsMember.role.label("membership"))
        .select_from(OpsProject)
        .outerjoin(OpsProjectFeatures, OpsProjectFeatures.project_id == OpsProject.id)
        .outerjoin(OpsMember, (OpsMember.project_id == OpsProject.id) & (OpsMember.user_id == p.id))
        .order_by(OpsProject.id))
    all_projects = ops.can_view_all(p)
    if not all_projects:
        query = query.add_columns(OpsMemberView).outerjoin(
            OpsMemberView, (OpsMemberView.project_id == OpsProject.id) & (OpsMemberView.user_id == p.id))
    result = []
    for row in db.execute(query):
        role = ops.role_from_membership(p, row, row.membership)
        enabled = set(row.features) if row.features is not None else _legacy_features(row)
        access = _view(p, role, enabled, None if all_projects else row.OpsMemberView)
        result.append((row.id, access, "manager" if row.owner_id == p.id else row.membership))
    return result


def can(db, p, project, section):
    return section in view(db, p, project)["sections"]


def require(db, p, project, section):
    if not can(db, p, project, section):
        raise forbidden(f"本项目未授权查看{SECTIONS[section]}")


def require_school_features(db, p, project):
    if not set(view(db, p, project)["sections"]) & SCHOOL_FEATURES:
        raise forbidden("本项目未开通或未授权使用学校相关功能")


def members_config(db, p, project):
    from app.services import operations_service as ops
    from app.core.deps import build_principal
    ops.manage(db, p, project)
    require(db, p, project, "team")
    rows = {r.user_id: r for r in db.scalars(select(OpsMemberView).where(OpsMemberView.project_id == project.id))}
    enabled = enabled_features(db, project) - {"settings"}
    return {"sections": {k: v for k, v in SECTIONS.items() if k in enabled}, "items": [{**m,
        "sections": [k for k in (rows[m["user_id"]].sections if m["user_id"] in rows else SECTIONS) if k in enabled],
        "task_scope": rows[m["user_id"]].task_scope if m["user_id"] in rows else "team",
        "revision": rows[m["user_id"]].revision if m["user_id"] in rows else 0,
        "locked": ops.role(db, build_principal(db.get(SysUser, m["user_id"])), project) == "manager"}
        for m in ops.members(db, project)]}


def save_member_view(db, p, project_id, user_id, body):
    from app.services import operations_service as ops
    from app.core.deps import build_principal
    project = ops.get_project(db, p, project_id, lock=True)
    ops.manage(db, p, project)
    require(db, p, project, "team")
    member = db.scalar(select(OpsMember).where(OpsMember.project_id == project_id, OpsMember.user_id == user_id))
    if not member or ops.role(db, build_principal(ops.user(db, user_id)), project) == "manager":
        raise bad_request("项目管理者保留完整管理范围；请为普通成员配置可见内容")
    row = db.get(OpsMemberView, (project_id, user_id))
    if body.expected_revision != (row.revision if row else 0):
        raise conflict("此人的项目可见范围已变更，请重新查看")
    before = {"sections": row.sections, "task_scope": row.task_scope} if row else None
    row = row or OpsMemberView(project_id=project_id, user_id=user_id, revision=0, updated_by=p.id)
    enabled = enabled_features(db, project) - {"settings"}
    stored = (set(before["sections"]) if before else set(SECTIONS)) - {"settings"}
    row.sections = sorted((stored - enabled) | (set(body.sections) & enabled) | {"tasks"})
    row.task_scope, row.updated_by = body.task_scope, p.id
    row.revision += 1
    db.add(row)
    log_op(db, p.id, "operations.member.visibility", "ops_project", project_id, before=before,
           after={"user_id": user_id, "sections": row.sections, "task_scope": row.task_scope})
    return row


def controls(db, project_id):
    row = db.get(OpsProjectControl, project_id)
    return {"wecom_reminders": row.wecom_reminders if row else True,
            "business_project_code": row.business_project_code if row else None,
            "report_audience": row.report_audience if row else "all",
            "report_user_ids": row.report_user_ids if row else [], "revision": row.revision if row else 0}


def save_controls(db, p, project_id, body):
    from app.services import operations_service as ops, project_service
    project = ops.get_project(db, p, project_id, lock=True)
    ops.manage(db, p, project)
    require(db, p, project, "settings")
    before = controls(db, project_id)
    if body.expected_revision != before["revision"]:
        raise conflict("项目设置已变化，请刷新后重试")
    code = body.business_project_code or None
    enabled = set(view(db, p, project)["sections"])
    if "funds" not in enabled and code != before["business_project_code"]:
        raise forbidden("本项目未开通经费与审批")
    report_ids = sorted(set(body.report_user_ids)) if body.report_audience == "selected" else []
    if "reports" not in enabled and (body.report_audience, report_ids) != (before["report_audience"], before["report_user_ids"]):
        raise forbidden("本项目未开通周报月报")
    if code and code != before["business_project_code"]:
        if not p.has_menu("projects"):
            raise forbidden("关联业务项目需项目台账查看权限")
        project_service.get_project(db, code, p)
    valid = {m["user_id"] for m in ops.members(db, project) if m["active"] and m["role"] != "viewer"}
    if "reports" in enabled and set(body.report_user_ids) - valid:
        raise bad_request("报告对象须为本项目有效执行成员")
    row = db.get(OpsProjectControl, project_id) or OpsProjectControl(project_id=project_id, revision=0, updated_by=p.id)
    row.wecom_reminders, row.business_project_code = body.wecom_reminders, code
    row.report_audience, row.report_user_ids = body.report_audience, report_ids
    row.updated_by, row.revision = p.id, row.revision + 1
    db.add(row)
    db.flush()
    log_op(db, p.id, "operations.project.control", "ops_project", project_id, before=before, after=controls(db, project_id))


def content_project_ids(db, p, section):
    return [project_id for project_id, access, _ in visible_views(db, p) if section in access["sections"]]


def require_settings(p):
    from app.services import operations_service as ops
    if not ops.can_manage_all(p) and not p.has_section("operations", "settings"):
        raise forbidden("未授权使用运营项目工作设置")


def redact_schools(rows, sections):
    allowed = {"id", "name", "region"}
    if "outreach" in sections:
        allowed |= {"stage", "potential", "next_action", "next_contact_date", "note", "latest_visit"}
    if "procurement" in sections:
        allowed |= {"equipment", "equipment_cost", "equipment_quantity", "procurement_meta", "labor_cost", "other_cost", "total_investment", "unpriced_count", "review_count"}
    if "income" in sections:
        allowed |= {"incomes", "total_income"}
    return [{k: v for k, v in r.items() if k in allowed} for r in rows]
