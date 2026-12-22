"""小聚目录、原业务入口与确认前校验必须以同一个账号为准。"""
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.deps import build_principal
from app.core.permissions import OPERATIONS_FEEDBACK, STARTER_ROLE
from app.core.response import BizError
from app.models import (BizProject, KeyProjectMember, McpTool, OpsMember, OpsMemberView, OpsProject, OpsProjectFeatures,
                        SysUser, SysUserPermission)
from app.services import xiaoju_business as business, xiaoju_business_catalog as catalog
from tests.test_business_workbook import source_only  # noqa: F401


def principal(db, *menus, buttons=(), sections=None, scope="self"):
    user = SysUser(wecom_userid="xj-" + uuid4().hex, name="目录验收", workbench_enabled=True)
    db.add(user)
    db.flush()
    db.add(SysUserPermission(user_id=user.id, menus=list(menus), buttons=list(buttons), data_scope=scope, sections=sections))
    db.flush()
    db.expire(user, ["permission_override"])
    return build_principal(user)


def project(db, owner_id, *sections):
    row = OpsProject(name="独立项目", owner_id=owner_id)
    db.add(row)
    db.flush()
    db.add(OpsProjectFeatures(project_id=row.id, sections=list(sections), updated_by=owner_id))
    db.flush()
    return row


def test_hidden_modules_do_not_reappear_via_catalog_or_mcp(db):
    p = principal(db)
    allowed = catalog.available(p, db)
    assert not ({"operations", "business_workbook", "market", "projects", "imports", "mcp_config"} &
                {op.module for op in allowed.values()})
    assert {"kb.search", "kb.doc", "kb.doc_chunks", "kb.meta"} <= allowed.keys()
    assert not {"kb.create_category", "kb.update_category", "kb.review"} & allowed.keys()
    without_kb = replace(p, menus=p.menus - {"kb"})
    assert not any(op.module == "kb" for op in catalog.available(without_kb, db).values())
    assert not {"wecom_approval.submit", "wecom_approval.template", "wecom_approval.records"} & allowed.keys()
    assert {"hr.my_profile", "mcp.oa.pending_approvals", "attachments.preview"} <= allowed.keys()
    assert "market.remove_key_project_member" not in catalog.operations()
    assert not any("password" in op.schema["body"].get("properties", {}) for op in catalog.operations().values())
    starter = replace(p, role_codes=[STARTER_ROLE], menus={"imports", "mcp", "kb"})
    starter_ops = catalog.available(starter, db)
    assert {"imports.upload", "kb.search", "attachments.preview"} <= starter_ops.keys()
    assert not {"hr.employees", "hr.import_attendance", "operations.operation_feedback",
                "service.register", "tender.upload", "contracts.create"} & starter_ops.keys()
    with pytest.raises(BizError):
        catalog.get("hr.employees", starter, db)


def test_feedback_requires_team_and_button_in_same_visible_project(db):
    p = principal(db, "operations", buttons=[OPERATIONS_FEEDBACK])
    assert "没有可见" in catalog.operation_scope(db, p).feedback_denial
    owner = principal(db, "operations")
    item = project(db, owner.id, "tasks", "reports", "team", "income")
    # 可跨项目查看但不属于本项目的人员，不与项目内的观察成员混淆。
    p.user.all_project_access = True
    db.flush()
    before = catalog.available(p, db)
    assert "operations.operation_task" in before
    assert "operations.operation_feedback" not in before and "mcp.ops.task_feedback" not in before
    p.user.all_project_access = False
    member = OpsMember(project_id=item.id, user_id=p.id, role="viewer")
    db.add_all([member, OpsMemberView(project_id=item.id, user_id=p.id, sections=["tasks", "income"], updated_by=owner.id)])
    db.flush()
    observed = catalog.available(p, db)
    assert not catalog.operation_scope(db, p).feedback_denial
    assert {"operations.operation_feedback", "operations.draft_feedback", "mcp.ops.task_feedback"} <= observed.keys()
    assert not {"operations.create_operation_task", "mcp.ops.task_create", "operations.operation_digest",
                "operations.save_operation_member", "operations.review_operation_task"} & observed.keys()
    member.role = "member"
    db.flush()
    active = catalog.available(p, db)
    for name in ("operations.create_operation_task", "mcp.ops.task_create"):
        assert active[name].schema["body"]["properties"]["source"]["enum"] == ["self"]
        assert "source" in active[name].schema["body"]["required"]
    revoked = replace(p, buttons=set())
    for name in ("operations.operation_feedback", "operations.draft_feedback", "mcp.ops.task_feedback"):
        with pytest.raises(BizError, match="反馈运营任务"):
            catalog.get(name, revoked, db)
    assert "operations.operation_task" in catalog.available(revoked, db)
    db.delete(member)
    db.flush()
    assert "mcp.ops.task_feedback" not in catalog.available(p, db)


def test_operations_sections_intersect_before_combining_projects(db):
    p = principal(db, "operations", buttons=[OPERATIONS_FEEDBACK])
    owner = principal(db, "operations")
    project(db, p.id, "products", "scrap", "progress", "team")
    other = project(db, owner.id, "outreach", "tasks", "income", "customers")
    db.add(OpsMember(project_id=other.id, user_id=p.id, role="reviewer"))
    db.flush()
    allowed = catalog.available(p, db)
    assert {"operations.review_operation_task", "mcp.ops.task_review", "operations.save_operation_member",
            "operations.record_project_progress", "operations.income_board"} <= allowed.keys()
    # A 的负责人不等于 B 的负责人，也不能跨项目拼接「产品库 + 市场开拓」生成方案。
    assert not {"operations.draft_proposal", "operations.create_school", "operations.add_school_income",
                "operations.save_outreach_goal", "operations.review_operation_delay"} & allowed.keys()
    assert allowed["operations.warehouse"].schema["query"]["properties"]["scrap"]["default"] is True
    assert allowed["operations.maintenance_records"].schema["query"]["properties"]["kind"]["enum"] == ["customers"]
    assert "operations.create_maintenance" not in allowed
    narrowed = replace(p, sections={"operations": ["progress"]})
    assert catalog.operation_scope(db, narrowed).sections == {"progress"}
    after = catalog.available(narrowed, db)
    assert "operations.record_project_progress" in after
    assert not {"operations.operation_task", "operations.operation_feedback", "operations.save_operation_member",
                "operations.warehouse", "mcp.ops.task_feedback", "mcp.ops.task_review"} & after.keys()


def test_independent_workbook_views_and_write_choices_do_not_change_global_schema(db, source_only):
    _, admin = source_only
    p = principal(db, "collections", "tender_projects", "opportunities", buttons=["feedback:write"])
    allowed = catalog.available(p, db)
    assert allowed["business_workbook.collection_detail"].page == "/collections"
    assert "business_workbook.save_collection_receipt_review" not in allowed
    assert "business_workbook.save_collection_reminder" not in allowed
    assert "collections.create_sporadic_project" not in allowed
    assert "business_workbook.synchronize" not in allowed
    assert "business_workbook.contract_detail" not in allowed
    feedback = allowed["business_workbook.record_project_feedback"]
    assert feedback.schema["path"]["properties"]["view"]["enum"] == ["tender"]
    assert feedback.page == "/tender-projects"
    page = allowed["business_workbook.page"]
    assert page.schema["path"]["properties"]["view"]["enum"] == ["collections", "opportunities", "tender"]
    with pytest.raises(BizError):
        business.validate(page, {"path": {"view": "contracts"}}, p.id)
    for other in (catalog.available(admin, db), catalog.operations()):
        assert "contracts" in other["business_workbook.page"].schema["path"]["properties"]["view"]["enum"]
    contract = principal(db, "contracts")
    assert "contracts.signing" not in catalog.available(contract, db)
    explicit = principal(db, "contracts", scope="all")
    assert "contracts.signing" in catalog.available(explicit, db)
    assert "business_workbook.collection_detail" not in catalog.available(explicit, db)


def test_team_only_project_entry_retains_task_feedback_but_not_reporting(db):
    p = principal(db)
    row = BizProject(project_code=uuid4().hex, name="成员项目", customer_name="验收", business_line="XY",
                     is_key=False, in_general_workspace=True)
    db.add(row)
    db.flush()
    db.add(KeyProjectMember(project_id=row.id, user_id=p.id))
    db.flush()
    allowed = catalog.available(p, db)
    assert "projects.project_task_feedback" in allowed
    board = allowed["market.board"]
    assert board.page == "/general-projects"
    assert business.validate(board, {}, p.id)["query"]["scope"] == "general"
    assert not {"market.list_reports", "market.key_task_feedback", "market.create_key_project",
                "projects.create_project", "projects.detail"} & allowed.keys()
    history = principal(db, "history_projects")
    detail = catalog.get("projects.detail", history, db)
    assert detail.page == "/history-projects"
    assert detail.schema["query"]["properties"]["scope"]["default"] == "history"


def test_service_buttons_gate_api_and_mcp_and_registry_is_independent(db):
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "yangyue"))
    p = build_principal(user)
    assert p.can("ticket:write")
    assert "mcp.cs.ticket_register" in catalog.available(p, db)
    read_only = replace(p, buttons=set())
    allowed = catalog.available(read_only, db)
    assert "service.tickets" in allowed
    for name in ("service.register", "mcp.cs.ticket_register"):
        assert name not in allowed
        with pytest.raises(BizError):
            catalog.get(name, read_only, db)
    tool = db.scalar(select(McpTool).where(McpTool.tool_code == "cs.ticket_register"))
    tool.enabled = False
    db.flush()
    reduced = catalog.available(p, db)
    assert "service.register" in reduced and "mcp.cs.ticket_register" not in reduced


def test_role_specific_actions_use_effective_buttons(db):
    p = principal(db, "technical_orders", "kb", "imports", "reports", "approvals")
    base = catalog.available(p, db)
    assert "technical_orders.monthly_orders" in base
    assert base["wecom_approval.records"].page == "/approvals"
    assert not {"technical_orders.engineer_monthly_orders", "technical_orders.add_engineer", "kb.create_category",
                "kb.update_category", "imports.dismiss", "imports.to_clean", "wecom_approval.submit"} & base.keys()
    extended = replace(p, menus=p.menus | {"clean", "expenses"}, buttons={
        "technical_orders:department", "kb:manage", "imports:handle", "clean:import", "report:generate"})
    granted = catalog.available(extended, db)
    assert {"technical_orders.engineer_monthly_orders", "kb.create_category", "kb.review",
            "imports.dismiss", "imports.to_clean"} <= granted.keys()
    assert "technical_orders.add_engineer" not in granted
    assert granted["wecom_approval.submit"].schema["body"]["properties"]["kind"]["enum"] == ["expense"]
    reports = granted["reports.generate"].schema["body"]["properties"]["report_type"]["enum"]
    assert "daily_expense" in reports and "weekly_profit" not in reports


@pytest.mark.parametrize("all_projects,manager", [(False, False), (True, False), (False, True), (True, True)])
def test_bulk_scope_matches_each_project_with_only_one_query(db, all_projects, manager):
    from sqlalchemy import event
    from app.services import operations_scope as scope, operations_service as ops

    p = principal(db, "operations", buttons=["operations:manage"] if manager else (),
                  sections={"operations": ["tasks", "team", "settings", "reports", "arrears"]})
    p.user.all_project_access = all_projects
    other = principal(db, "operations")
    own = project(db, p.id, "tasks", "income", "settings")
    regular = project(db, other.id, "tasks", "team", "settings")
    stranger = project(db, other.id, "team", "reports", "settings")
    legacy = OpsProject(name="一键报警", owner_id=other.id)
    removed = OpsProject(name="已删除项目", owner_id=p.id, status="deleted")
    db.add_all([legacy, removed])
    db.flush()
    db.add_all([OpsMember(project_id=regular.id, user_id=p.id, role="viewer"),
                OpsMember(project_id=legacy.id, user_id=p.id, role="co_owner"),
                OpsMemberView(project_id=regular.id, user_id=p.id, sections=["tasks"], task_scope="self",
                              revision=3, updated_by=other.id)])
    db.flush()
    queries = []
    connection = db.connection()

    def capture(_conn, _cursor, statement, *_):
        queries.append(statement)

    event.listen(connection, "before_cursor_execute", capture)
    try:
        bulk = scope.visible_views(db, p)
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    assert len(queries) == 1
    if all_projects:
        assert "ops_member_view" not in queries[0]
    expected = [(row.id, scope.view(db, p, row)) for row in db.scalars(ops.visible_projects(p).order_by(OpsProject.id))]
    assert [(ident, view) for ident, view, _ in bulk] == expected
    views = dict(expected)
    assert (stranger.id in views) == all_projects
    assert views[own.id]["managed"] and views[legacy.id]["managed"]
    assert removed.id not in views and "arrears" in views[legacy.id]["sections"]
    if not manager and not all_projects:
        assert views[regular.id] == {"sections": ["tasks"], "revision": 3, "task_scope": "self", "managed": False}
    if manager and all_projects:
        assert "income" in views[own.id]["sections"]
    else:
        assert "income" not in views[own.id]["sections"]


def test_mcp_report_types_and_shared_catalog_templates(db):
    p = principal(db, "reports", buttons=["report:generate"])
    p = replace(p, role_codes=["CW-01"])
    tool = db.scalar(select(McpTool).where(McpTool.tool_code == "fin.daily_expense_report"))
    tool.allowed_roles = ["CW-01"]
    db.flush()
    assert "mcp.fin.daily_expense_report" not in catalog.available(p, db)
    granted = replace(p, menus=p.menus | {"expenses"})
    assert "mcp.fin.daily_expense_report" in catalog.available(granted, db)
    assert "mcp.fin.daily_expense_report" not in catalog.available(replace(granted, buttons=set()), db)
    assert "enum" not in catalog.operations()["reports.generate"].schema["body"]["properties"]["report_type"]
    assert all(not op.title.split(" · ")[-1].isascii() for op in catalog.operations().values())
