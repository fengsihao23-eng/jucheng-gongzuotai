"""Isolated PostgreSQL fixtures. Do not read a remote workbook or send messages."""
from datetime import date, datetime

import pytest
from sqlalchemy import select

from app import models as m
from app.core.deps import Principal
from app.core.permissions import TECHNICAL_DEPARTMENT
from app.core.timeutil import TZ
from app.services.organizer import projects


def add(db, model, **values):
    record = model(**values)
    db.add(record)
    db.flush()
    return record


@pytest.fixture
def people(db):
    return [add(db, m.SysUser, wecom_userid=f"organizer-test-{n}", name=f"整理测试员{n}", workbench_enabled=True)
            for n in range(3)]


def viewer(user, *menus, buttons=(), sections=None):
    return Principal(user, [], menus=set(menus), buttons=set(buttons), sections=sections)


def project(db, user, code, name, **args):
    return add(db, m.BizProject, project_code=code, name=name, customer_name="整理测试学校", owner_id=user.id,
               business_line="XY", **args)


def edges(db, p, *menus):
    rows = list(projects.collect(db, p, set(menus) or projects.MODULES))
    assert len({(e.module, e.key) for e in rows}) == len(rows)
    assert all(not e.auto or len(e.targets) == 1 for e in rows)
    assert all(len({t.key for t in e.targets}) == len(e.targets) for e in rows)
    return rows


def test_project_sources_smoke(db, people):
    owner = people[0]
    owner.all_project_access = owner.all_business_access = True
    db.flush()
    background = {(e.module, e.key): e for e in edges(db, None)}
    for e in edges(db, viewer(owner, *projects.MODULES, "expenses", buttons=["*"])):
        if e.auto:
            other = background[e.module, e.key]
            assert other.version == e.version and other.targets[0].key == e.targets[0].key
    assert not db.new and not db.dirty


def test_workspaces_and_review_scope(db, people):
    owner, member, outsider = people
    key = project(db, owner, "ORG-K1", "核查重点", is_key=True)
    general = project(db, owner, "ORG-G1", "核查一般", in_general_workspace=True)
    history = project(db, owner, "ORG-H1", "核查归档", is_key=True, status=5)
    for row in (key, general, history):
        add(db, m.BizProjectMilestone, project_id=row.id, node_name=row.name + "节点", seq=1)
        add(db, m.BizProjectFeedback, project_id=row.id, content="不应展示的私有详情", feedback_date=date(2026, 1, 1))
    review = add(db, m.BizProjectReview, project_id=history.id, title="整理项目复盘", author_id=owner.id)
    add(db, m.KeyProjectMember, project_id=general.id, user_id=member.id)
    menus = ("market", "general_projects", "projects", "history_projects", "reviews")
    result = edges(db, viewer(owner, *menus, buttons=["review:write"]))
    assert {e.module for e in result} == set(menus)
    assert {e.title for e in result if e.kind == "项目节点" and e.module == "market"} == {"核查重点节点"}
    assert {e.title for e in result if e.kind == "项目节点" and e.module == "history_projects"} == {"核查归档节点"}
    assert any(e.reviewer and e.native and e.key == f"draft:{review.id}" for e in result)
    assert not any("私有详情" in str(e) for e in result)
    assert not edges(db, viewer(outsider, *menus, buttons=["*"]))
    permitted = edges(db, viewer(member, "general_projects", "history_projects"))
    assert permitted and {e.module for e in permitted} == {"general_projects"}
    assert not any(e.reviewer for e in permitted)
    result = edges(db, viewer(owner, "reviews"))
    assert len(result) == 1 and result[0].targets[0].path == "/reviews"
    history.is_deleted = True
    db.flush()
    assert not edges(db, viewer(owner, "reviews", "history_projects"))
    owner.workbench_enabled = False
    assert not edges(db, viewer(owner, *menus))


def test_operations_tasks_progress_receipts_and_sections(db, people):
    from app.services import dict_service, operations_daily_income as daily
    owner, member, outsider = people
    op = add(db, m.OpsProject, name="整理专项运营", owner_id=owner.id)
    i = op.id
    add(db, m.OpsProjectFeatures, project_id=i, updated_by=owner.id,
        sections=["tasks", "progress", "income", "user_list", "customers"])
    add(db, m.OpsMember, project_id=i, user_id=member.id)
    permitted = add(db, m.OpsMemberView, project_id=i, user_id=member.id, sections=["tasks", "progress"],
                    task_scope="self", updated_by=owner.id)
    def task(title, uid, status="approved"):
        return add(db, m.OpsTask, project_id=i, owner_id=uid, creator_id=owner.id, title=title,
                   due_date=date(2026, 12, 24), approval_status=status, plan_month="2026-12")
    mine = task("本人可读", member.id)
    hidden = task("他人不可读", owner.id)
    add(db, m.OpsTaskPolicy, task_id=hidden.id, restricted=True)
    archived = task("已归档", member.id)
    add(db, m.OpsTaskPolicy, task_id=archived.id, archived_at=datetime(2026, 12, 21, tzinfo=TZ))
    task("未批准", member.id, status="pending")
    for t in (hidden, mine, archived):
        add(db, m.OpsProjectProgress, project_id=i, task_id=t.id, author_id=owner.id, progress="不展示进展原文")
        add(db, m.OpsTaskUpdate, task_id=t.id, author_id=owner.id, content="不展示反馈原文", status="doing", progress=20)
    for n, source in enumerate(("bank", "bank", "qr", "xiyou")):
        add(db, m.OpsDailyReceipt, project_id=i, received_on=date(2026, 10, 1), amount=1000,
            source=source, sheet_id="test-income", sheet_name="模拟", source_row=n, fingerprint=f"test-{n}",
            project_label="模拟运营", memo="不展示回款备注")
    dict_service.put(db, daily.EXCLUSIONS, str(i), [{"source":"bank", "sheet_id":"test-income", "fingerprint":"test-0"}])
    add(db, m.OpsProjectUser, project_id=i, category="education", name="隐私姓名", contact="内部联系人")
    add(db, m.OpsMaintenanceRecord, project_id=i, kind="customers", title="不展示客户", owner_id=owner.id)
    read = viewer(member, "operations")
    result = edges(db, read)
    assert {e.key for e in result} == {f"task:{mine.id}", f"progress:{i}:{mine.id}", f"task-feedback:{mine.id}"}
    assert not edges(db, viewer(outsider, "operations", buttons=["operations:manage"]))
    assert not edges(db, viewer(member, "operations", sections={"operations": ["progress"]}))
    permitted.sections = ["tasks", "progress", "income"]
    db.flush()
    income = [e for e in edges(db, read) if e.kind == "日收入来源"]
    assert sorted(e.key for e in income) == [f"daily:{i}:bank:2026-10", f"daily:{i}:qr:2026-10"]
    assert all("1 笔" in e.title for e in income)
    result = edges(db, viewer(owner, "operations"))
    assert {"用户清单", "客户维护", "运营任务", "任务反馈", "日收入来源"} <= {e.kind for e in result}
    assert "隐私姓名" not in str(result) and "不展示" not in str(result)
    op.status = "deleted"
    db.flush()
    assert not edges(db, read)


def test_operations_funds_need_both_project_and_expense_access(db, people):
    owner, member, _ = people
    row = project(db, owner, "ORG-M1", "关联业务")
    op = add(db, m.OpsProject, name="关联运营", owner_id=owner.id)
    add(db, m.OpsMember, project_id=op.id, user_id=member.id)
    add(db, m.OpsProjectControl, project_id=op.id, business_project_code=row.project_code, updated_by=owner.id)
    assert not edges(db, viewer(owner, "operations", "projects"))
    assert not edges(db, viewer(owner, "operations", "expenses"))
    menus = ("operations", "projects", "expenses")
    assert not edges(db, viewer(member, *menus))
    assert not edges(db, viewer(owner, *menus, sections={"operations":["tasks"]}))
    result = edges(db, viewer(owner, *menus))
    assert len(result) == 1 and result[0].auto and result[0].targets[0].key == f"project:{row.id}"


def test_alarm_ledger_needs_global_unique_project_and_feature(db, people):
    owner, other, _ = people
    # Keep seeded and synthetic alarms independent in this transaction.
    for old in db.scalars(select(m.OpsProject).where(m.OpsProject.name == "一键报警")):
        old.status = "deleted"
    alarm = add(db, m.OpsProject, name="一键报警", owner_id=owner.id)
    add(db, m.ArrearsLedger, operator="mobile", school="无需展示学校")
    p = viewer(owner, "operations")
    assert any(e.key == f"arrears_ledger:{alarm.id}:mobile" for e in edges(db, p))
    assert not edges(db, viewer(owner, "operations", sections={"operations":["tasks"]}))
    add(db, m.OpsProject, name="一键报警", owner_id=other.id)
    assert not edges(db, p)


def test_tender_code_is_strong_names_never_prove_identity(db, people):
    owner, other, _ = people
    first = project(db, owner, "ORG-T1", "同名模拟项目")
    second = project(db, other, "ORG-T2", first.name)
    docs = []
    for code in (first.project_code, second.project_code, None):
        docs.append(add(db, m.ProdTenderDoc, title=first.name+"招标文件", doc_type="tender", project_code=code,
                        content_text="不允许提取原文", uploader_id=owner.id))
    p = viewer(owner, "tender", "projects", buttons=["tender:write"])
    def mine():
        return {e.key:e for e in edges(db, p, "tender")}
    key, hidden, candidate = [f"document:{d.id}" for d in docs]
    entries = mine()
    assert entries[key].auto and len(entries[key].targets) == 1
    assert not entries[hidden].auto and not entries[hidden].targets
    assert not entries[candidate].auto and len(entries[candidate].targets) == 1
    assert second.project_code not in str([e.targets for e in entries.values()]) and "不允许提取原文" not in str(entries)
    owner.all_project_access = True
    db.flush()
    entries = mine()
    assert entries[hidden].auto
    assert not entries[candidate].auto and len(entries[candidate].targets) == 2
    p.menus.remove("projects")
    assert not any(e.auto or e.targets for e in mine().values())


def test_tender_workbook_project_identity_ownership_and_archive(db, people):
    from app.services import business_workbook as wb, dict_service, workbook_project_feedback as tracking
    from tests.test_contract_workbook import tender
    owner, member, _ = people
    row = project(db, owner, "ORG-W1", "验收招标项目")
    raw = tender()
    raw["rows"][1]["cells"][1] = owner.name
    source = add(db, m.ContractWorkbook, source_key="organizer-tests", config={"profiles": {raw["id"]: "tender"}},
                 revision="7", sheets=[raw])
    dict_service.put(db, wb.CONFIG, "primary", {"enabled":True, "source_key":source.source_key})
    sheet = wb.module_sheets(source, "tender")[0]
    feedback = add(db, m.WorkbookProjectFeedback, workbook_id=source.id, sheet_id=sheet.id,
                   row_key=tracking.tracking_key("tender", sheet.rows[2]), author_id=owner.id, status="done",
                   content="不输出反馈原文", problems="", next_step="")
    p = viewer(owner, "tender_projects", "projects", buttons=["feedback:write"])
    result = edges(db, p)
    assert len(result) == 3
    assert len([e for e in result if e.auto and e.key.startswith("lot:")]) == 1
    assert len([e for e in result if e.auto and e.key.startswith("progress:")]) == 1
    assert all("revision=7" in e.path and e.reviewer for e in result)
    assert any(not e.auto and e.targets[0].key == f"project:{row.id}" for e in result)
    assert not edges(db, viewer(member, "tender_projects", "projects", buttons=["*"]))
    feedback.archive_category = "converted"
    feedback.archived_at = datetime(2026,10,1,tzinfo=TZ)
    db.flush()
    assert len(edges(db, p)) == 2 and all(e.auto for e in edges(db, p))
    raw = tender()
    raw["rows"][1]["cells"][1] = owner.name
    raw["rows"][2]["cells"][1] = member.name
    source.sheets = [raw]
    source.revision = "8"
    db.flush()
    assert not any(e.kind == "招标标段" for e in edges(db, p))
    assert not edges(db, viewer(member, "tender_projects", buttons=["feedback:write"]))
    source.sheets = []
    db.flush()
    assert not edges(db, p)


def test_technical_orders_transfer_department_and_withdrawal(db, people):
    owner, member, outsider = people
    dept = db.scalar(select(m.SysDepartment).where(m.SysDepartment.name == TECHNICAL_DEPARTMENT))
    if not dept:
        dept = add(db, m.SysDepartment, name=TECHNICAL_DEPARTMENT, dept_code="ORG-TEC")
    owner.department_id = dept.id
    op = add(db, m.OpsProject, name="测试运营工单", owner_id=owner.id)
    def create(number, who, status=2):
        return add(db, m.SyncWecomApproval, sp_no=number, template_key="unknown", sp_name="项目工单", status=status,
                   apply_time=datetime(2026,12,22,tzinfo=TZ), detail={
                       "technical_order": {"owner_id":who.wecom_userid},
                       "fields": {"工单负责人": member.wecom_userid, "所属项目": op.name, "备注": "不公开备注"}})
    order = create("ORG-TO-001", owner)
    create("ORG-TO-002", member)
    create("ORG-TO-003", owner, 4)
    def orders(who,*buttons):
        who.all_project_access = True
        db.flush()
        p = viewer(who, "technical_orders", "operations", buttons=buttons)
        return [e for e in edges(db, p, "technical_orders") if "ORG-TO" in e.title]
    result = orders(owner)
    assert len(result) == 1 and "ORG-TO-001" in result[0].title and result[0].reviewer
    assert not result[0].auto and result[0].targets[0].key == f"ops-project:{op.id}"
    assert not orders(outsider)
    result = orders(outsider,"technical_orders:department")
    assert len(result) == 1 and "ORG-TO-001" in result[0].title and not result[0].reviewer
    assert len(orders(outsider,"technical_orders:team")) == 2
    assert "不公开备注" not in str(result)
    order.status = 4
    db.flush()
    assert not orders(owner)


def test_service_grouped_consults_and_original_ticket(db, people):
    from app.services.organizer import engine
    owner, other, _ = people
    op = add(db, m.OpsProject, name="专项咨询运营", owner_id=owner.id)
    for n in range(5):
        add(db, m.CsConsultRecord, year=2026, project_name=op.name, owner_name=owner.name,
            filled_at=datetime(2026,12,22,tzinfo=TZ), customer_name=f"不公开昵称{n}", description="隐私内容")
    ticket = dict(customer_name="不公开客户", channel="电话", problem_desc="不公开问题", category="其他",
                  dedupe_hash="demo", handler_id=owner.id)
    first = add(db, m.CsTicket, ticket_no="ORG-KF-1", **ticket)
    duplicate = add(db, m.CsTicket, ticket_no="ORG-KF-2", duplicate_of=first.id, **ticket)
    p = viewer(owner, "service", "operations", buttons=["ticket:write"])
    records = edges(db, p, "service")
    group = [e for e in records if op.name in e.title]
    assert len(group) == 1 and "5 条咨询" in group[0].title
    assert not group[0].auto and group[0].reviewer and group[0].targets[0].key == f"ops-project:{op.id}"
    assert "不公开" not in str(records) and "隐私内容" not in str(records)
    linked = next(e for e in records if e.key == f"duplicate:{duplicate.id}")
    assert linked.auto and linked.targets[0].key == f"ticket:{first.id}"
    assert not edges(db, viewer(other, "operations"), "service")
    assert not any(e.targets and e.targets[0].key == f"ops-project:{op.id}"
                   for e in edges(db, viewer(other, "service", "operations")))
    assert engine.organize(db, module="service")["linked"] >= 1
    assert not engine.organize(db, module="service")["linked"]
    assert db.get(m.CsTicket, duplicate.id).status == 1


def test_competitor_updates_intel_and_operations_need_visible_sections(db, people):
    owner = people[0]
    op = add(db, m.OpsProject, name="整理对手运营", owner_id=owner.id)
    row = add(db, m.MktCompetitorProject, school_name="整理第一中学", competitor_name="整理服务商",
              signed_on=date(2025, 9, 1), created_by=owner.id)
    add(db, m.MktCompetitorUpdate, project_id=row.id, author_id=owner.id, content="不输出动态全文")
    for year in (2025, 2026):
        add(db, m.OpsCompetitor, project_id=op.id, name=row.competitor_name, school_name=row.school_name,
            signed_on=date(year,9,1), details="不输出运营详情", response="", updated_by=owner.id)
    item = add(db, m.MktIntel, title="整理第一中学最新情况", competitor=row.competitor_name, kind="competitor",
               summary="不输出情报全文", author_id=owner.id)
    p = viewer(owner, "operations", "competitor_projects", "intel",
               buttons=["competitor_projects:write", "intel:write"])
    found = {e.key:e for e in edges(db, p, "competitor_projects", "intel")}
    assert found[f"competitor-news:{row.id}"].auto
    assert len(found[f"ops-competitor:{row.id}"].targets) == 1
    assert not found[f"ops-competitor:{row.id}"].auto
    assert found[f"intel-source:{item.id}"].native
    assert found[f"intel:{item.id}"].targets[0].key == f"competitor:{row.id}"
    assert "不输出" not in str(found)
    p.sections = {"operations":["tasks"]}
    assert not any(e.key == f"ops-competitor:{row.id}" for e in edges(db, p))
    p.menus.remove("competitor_projects")
    assert not any(e.key == f"intel:{item.id}" for e in edges(db, p))


def test_controlled_categories_resolve_only_globally_and_do_not_link_free_text(db, people):
    owner, other, _ = people
    name = "智慧校园"
    for old in db.scalars(select(m.OpsProject).where(m.OpsProject.name == name)):
        old.status = "deleted"
    op = add(db, m.OpsProject, name=name, owner_id=owner.id)
    def order(number, category, assignee, custom=""):
        return add(db, m.SyncWecomApproval, sp_no=f"ORG-ENUM-{number}", template_key="unknown",
                   applicant_userid=other.wecom_userid, status=1, sp_name="项目工单",
                   apply_time=datetime(2026,12,22,tzinfo=TZ),
                   detail={"fields":{"所属项目":category,"其他（项目名称）":custom,"工单负责人":assignee,"备注":name}})
    for n in range(12):
        order(n, name, owner.wecom_userid)
    order(12, "其他", owner.wecom_userid, name)
    order(13, "其他", "")
    for n in range(12):
        add(db, m.CsConsultRecord, year=2026, project_name=name, owner_name=owner.name, resolved=False,
            filled_at=datetime(2026,12,22,tzinfo=TZ), source_text=f"例{n}")
    p = viewer(owner, "technical_orders", "operations", "service", "approvals", buttons=["ticket:write"])
    def items():
        return edges(db, p, "technical_orders", "service")
    def mine():
        return [e for e in items() if name in e.title]
    assert not any(e.kind == "工单来源" for e in items())  # applicant outside this person's scope
    good = [e for e in mine() if e.auto]
    assert len(good) == 2 and {e.kind for e in good} == {"工单项目", "咨询归集"}
    assert all(e.targets[0].key == f"ops-project:{op.id}" and "12 " in e.title for e in good)
    custom = next(e for e in mine() if "ORG-ENUM-12" in e.title)
    assert not custom.auto and custom.reviewer
    p.data_scope = "all"
    assert len([e for e in items() if e.kind == "工单来源" and "ORG-ENUM-" in e.title]) == 13
    p.menus.remove("approvals")
    assert not any(e.kind == "工单来源" for e in items())
    p.menus.remove("operations")
    assert not any(e.targets for e in mine())
    p.menus.add("operations")
    add(db, m.OpsProject, name=name, owner_id=other.id)
    # The other project is invisible, but the remaining one still cannot be selected automatically.
    assert all(not e.auto for e in mine())
    assert all(len(e.targets) == 1 for e in mine())
    other_view = viewer(other, *p.menus, buttons=["technical_orders:team", "ticket:write"])
    other_view.role_codes = ["ADMIN-01"]
    assert not any(e.reviewer for e in edges(db, other_view, "technical_orders") if "ORG-ENUM" in e.title)
    assert not any(e.reviewer for e in edges(db, other_view, "service") if name in e.title)
