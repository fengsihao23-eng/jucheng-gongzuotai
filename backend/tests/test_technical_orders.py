from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.api.dev import build_callback
from app.core.config import settings
from app.core.security import hash_password
from app.core.timeutil import TZ
from app.integration.wecom.mock import put_approval
from app.models import SyncWecomApproval, SysDepartment, SysUser, SysUserPermission
from app.services import dict_service, dispatch_service, technical_orders
from app.services.technical_order_source import DETAIL_KEY
from conftest import data, deletion_body


def _time(day, hour, minute=0, month=10):
    return datetime(2026, month, day, hour, minute, tzinfo=TZ)


@pytest.mark.parametrize(("submitted", "deadline"), [
    (_time(9, 8, 10), _time(9, 11, 30)),
    (_time(9, 15), _time(9, 18)),
    (_time(9, 17), _time(10, 10, 30)),
    (_time(9, 18), _time(10, 11, 30)),
    (_time(31, 21), _time(1, 11, 30, month=11)),
])
def test_response_deadline(submitted, deadline):
    assert technical_orders.response_deadline(submitted) == deadline


def _approval(number, owner, submitted, accepted=None, completed=None, *, status=None, transferred=None):
    def event(action, when, account=owner):
        return {"sp_yj": action, "sptime": int(when.timestamp()) if when else 0, "userid": account}

    handlers = [{"node_type": 3, "sp_status": 14 if accepted else 1, "apv_rel": 1,
                 "sub_node_list": [event(14 if accepted else 1, accepted, "delegate" if transferred else owner)]}]
    if transferred:
        handlers.insert(0, {"node_type": 3, "sp_status": 15, "apv_rel": 1, "sub_node_list": [event(15, transferred)]})
    return {
        "sp_no": f"TECH-TEST-{number}",
        "template_id": "project-order-test",
        "sp_name": "项目工单",
        "sp_status": status or (2 if completed else 1),
        "apply_time": submitted.isoformat(),
        "applicant_userid": "admin",
        "fields": {"工单负责人": owner, "工单主题": "设备故障", "所属项目": "测试项目"},
        "approved_time": (completed + timedelta(minutes=40)).isoformat() if completed else None,
        "process_list": {"node_list": [
            *handlers,
            {"node_type": 2, "sub_node_list": [event(2, submitted, "admin")]},
            {"node_type": 1, "sp_status": 2 if completed else 1, "apv_rel": 2,
             "sub_node_list": [event(2 if completed else 1, completed)]},
            {"node_type": 1, "sp_status": 2 if completed else 1, "apv_rel": 1,
             "sub_node_list": [event(2, completed + timedelta(minutes=40), "admin")] if completed else []},
        ]},
    }


def _deliver(client, source):
    put_approval(source)
    callback = build_callback(source)
    result = client.post("/api/v1/wecom/callback", params=callback["query"], content=callback["body"])
    assert result.status_code == 200
    assert result.text == "success"


def test_after_sales_submitter_filters_the_original_monthly_statistics(client, login, db, monkeypatch):
    department = SysDepartment(dept_code="TQAAPPLY", name="提单筛选验收部门")
    monkeypatch.setattr(technical_orders, "TECHNICAL_DEPARTMENT", department.name)
    db.add(department)
    db.flush()
    password = hash_password(settings.demo_password)
    engineer = SysUser(wecom_userid="tech_submitter_owner", name="提单筛选验收工程师",
                       department_id=department.id, position="售后工程师", password_hash=password)
    viewer = SysUser(wecom_userid="tech_submitter_viewer", name="仅本人验收工程师",
                     department_id=department.id, position="售后工程师", password_hash=password)
    db.add_all([engineer, viewer])
    db.flush()
    db.add(SysUserPermission(user_id=viewer.id, menus=["technical_orders"], buttons=[], data_scope="self"))
    db.commit()
    samples = [
        (_approval("requestor-a", engineer.wecom_userid, _time(3, 9, month=2), _time(3, 10, month=2),
                   _time(3, 16, month=2)), "zhangzhenhua"),
        (_approval("requestor-b", engineer.wecom_userid, _time(4, 14, month=2)), "chenjing"),
        (_approval("requestor-a-carry", engineer.wecom_userid, _time(31, 17, month=1), _time(1, 9, month=2),
                   _time(1, 14, month=2)), "zhangzhenhua"),
        (_approval("requestor-outside", "admin", _time(5, 9, month=2)), "admin"),
    ]
    for approval, applicant in samples:
        _deliver(client, {**approval, "applicant_userid": applicant})

    endpoint = "/api/v1/technical-orders"
    params = {"scope": "after_sales", "month": "2026-02"}
    headers = login("admin")
    everything = data(client.get(endpoint, headers=headers, params=params))
    assert everything["totals"]["order_count"] == 2 and everything["totals"]["completed_count"] == 2
    assert {person["id"] for person in everything["submitters"]} == {"zhangzhenhua", "chenjing"}

    chosen = {**params, "submitter": "zhangzhenhua"}
    filtered = data(client.get(endpoint, headers=headers, params=chosen))
    assert filtered["submitters"] == everything["submitters"]
    assert filtered["last_synced_at"] == everything["last_synced_at"]
    assert filtered["total"] == filtered["totals"]["order_count"] == 1
    assert filtered["totals"]["completed_count"] == 2 and filtered["totals"]["carryover_completed_count"] == 1
    assert filtered["totals"]["response_rate"] == filtered["totals"]["completion_rate"] == 1
    assert filtered["status_counts"] == {"completed": 1}
    assert sum(day["submitted"] for day in filtered["daily_activity"]) == 1
    assert sum(day["completed"] for day in filtered["daily_activity"]) == 2
    assert filtered["after_sales"]["order_count"] == 1 and filtered["after_sales"]["completed"] == 2
    assert sum(cell["order_count"] for cell in filtered["service_matrix"]["cells"]) == 1
    [order] = filtered["items"]
    applicant = db.scalar(select(SysUser).where(SysUser.wecom_userid == "zhangzhenhua"))
    assert order["submitter_id"] == applicant.wecom_userid and order["submitter_name"] == applicant.name
    assert order["owner_id"] == engineer.wecom_userid

    completed = data(client.get(endpoint, headers=headers, params={**chosen, "basis": "completed"}))
    assert {row["sp_no"] for row in completed["items"]} == {"TECH-TEST-requestor-a", "TECH-TEST-requestor-a-carry"}
    excluded = data(client.get(endpoint, headers=headers, params={**chosen, "owner": viewer.wecom_userid}))
    assert excluded["total"] == 0 and excluded["totals"] == filtered["totals"]
    mine = data(client.get(endpoint, headers=login(viewer.wecom_userid), params=chosen))
    assert mine["scope"] == "mine" and mine["submitters"] == [] and mine["total"] == 0


def test_work_order_callback_monthly_report_and_permissions(client, login, db, monkeypatch):
    monkeypatch.setattr(technical_orders, "now", lambda: _time(12, 15, month=11))
    dept = SysDepartment(dept_code="TQATECH", name="技术服务部")
    db.add(dept)
    db.flush()
    first = SysUser(wecom_userid="tech_test_owner", name="售后甲", department_id=dept.id, position="售后工程师",
                    password_hash=hash_password(settings.demo_password))
    second = SysUser(wecom_userid="tech_test_empty", name="售后乙", department_id=dept.id, position="售后工程师",
                     password_hash=first.password_hash)
    db.add_all([first, second])
    db.flush()
    db.add(SysUserPermission(user_id=second.id, menus=["technical_orders"], buttons=[], data_scope="all", sections={}))
    db.commit()

    sources = [
        _approval("cross-month", first.wecom_userid, _time(31, 17), _time(1, 10, 30, 11), _time(2, 10, 30, 11)),
        _approval("late", first.wecom_userid, _time(11, 8, 30), _time(11, 12), _time(12, 13)),
        _approval("overdue", first.wecom_userid, _time(12, 9), _time(12, 10)),
        _approval("waiting", first.wecom_userid, _time(13, 9)),
        _approval("transferred", first.wecom_userid, _time(30, 13), _time(30, 17), _time(31, 17),
                  transferred=_time(30, 14)),
        _approval("outside-team", "admin", _time(14, 11), _time(14, 12), _time(14, 15)),
        _approval("revoked", first.wecom_userid, _time(14, 10), _time(14, 11), _time(14, 12), status=6),
    ]
    for source in sources:
        _deliver(client, source)
    _deliver(client, sources[0])

    endpoint = "/api/v1/technical-orders"
    october = data(client.get(endpoint, params={"month": "2026-10"}, headers=login("admin")))
    assert october["scope"] == "after_sales" and october["basis"] == "submitted"
    assert october["total"] == october["totals"]["order_count"] == 5
    assert october["totals"]["submitted_completed_count"] == 3 and october["totals"]["completed_count"] == 2
    assert october["status_counts"] == {"waiting": 1, "in_progress": 1, "completed": 3}
    assert sum(day["submitted"] for day in october["daily_activity"]) == 5
    assert sum(day["completed"] for day in october["daily_activity"]) == 2
    source = next(row for row in october["items"] if row["sp_no"] == "TECH-TEST-cross-month")
    assert source["accepted_at"] == "2026-11-01T10:30:00+08:00"
    assert source["completed_at"] == "2026-11-02T10:30:00+08:00"
    assert source["response"] == source["completion"] == "on_time"
    transfer = next(row for row in october["items"] if row["sp_no"] == "TECH-TEST-transferred")
    assert transfer["transferred_at"] == "2026-10-30T14:00:00+08:00"
    assert transfer["accepted_at"] == "2026-10-30T17:00:00+08:00" and transfer["accepted_by"] == "delegate"
    assert transfer["response"] == transfer["completion"] == "on_time"
    assert next(row for row in october["items"] if row["sp_no"] == "TECH-TEST-overdue")["completion"] == "overdue"
    after_sales = october["after_sales"]
    assert (after_sales["headcount"], after_sales["order_count"], after_sales["completed"], after_sales["average"]) == (2, 5, 2, 2.5)
    person = next(item for item in after_sales["people"] if item["owner_id"] == first.wecom_userid)
    assert (person["response_rate"], person["completion_rate"], person["average_rate"]) == (3 / 5, 2 / 4, 2 / 2.5)
    params = {"month": "2026-11", "stage": "completed"}
    submitted_november = data(client.get(endpoint, params=params, headers=login("admin")))
    assert submitted_november["total"] == 0 and submitted_november["totals"]["submitted_completed_count"] == 0
    november = data(client.get(endpoint, params={**params, "basis": "completed"}, headers=login("admin")))
    assert november["totals"]["order_count"] == 0
    assert november["totals"]["completed_count"] == november["after_sales"]["completed"] == november["total"] == 1
    assert november["totals"]["carryover_completed_count"] == november["after_sales"]["carryover_completed"] == 1
    assert november["after_sales"]["order_count"] == november["after_sales"]["average"] == 0
    assert all(item["average_rate"] is None for item in november["after_sales"]["people"])
    assert november["items"][0]["sp_no"] == source["sp_no"]
    assert november["daily_activity"][1] == {"day": "2026-11-02", "submitted": 0, "completed": 1}
    assert november["daily_activity"][-1]["day"] == "2026-11-12"
    daily_detail = data(client.get(endpoint, params={**params, "basis": "completed", "day": "2026-11-02"},
                                   headers=login("admin")))
    assert daily_detail["daily_activity"] == november["daily_activity"]
    assert daily_detail["total"] == 1 and daily_detail["items"][0]["sp_no"] == source["sp_no"]
    wrong_day = data(client.get(endpoint, params={**params, "basis": "completed", "day": "2026-11-01"},
                                headers=login("admin")))
    assert wrong_day["total"] == 0
    assert client.get(endpoint, params={**params, "day": "2026-10-31"}, headers=login("admin")).status_code == 400
    pending = data(client.get(endpoint, params={"month": "2026-10", "detail_subset": "pending"}, headers=login("admin")))
    assert pending["total"] == 2 and {item["stage"] for item in pending["items"]} == {"waiting", "in_progress"}
    assert pending["status_counts"] == october["status_counts"]
    assert data(client.get(endpoint, params={"month": "2026-11", "basis": "either", "sp_no": source["sp_no"]},
                           headers=login("admin")))["total"] == 1
    outside = {"month": "2026-10", "sp_no": "TECH-TEST-outside-team"}
    assert data(client.get(endpoint, params=outside, headers=login("admin")))["total"] == 0
    assert data(client.get(endpoint, params={**outside, "scope": "all"}, headers=login("admin")))["total"] == 1
    filtered = data(client.get(endpoint, params={"month": "2026-10", "scope": "all", "keyword": "测试项目",
                                               "page_size": 2, "page": 2},
                               headers=login("admin")))
    assert filtered["total"] == 6 and len(filtered["items"]) == 2
    assert filtered["after_sales"] == after_sales
    own = data(client.get(endpoint, params={"month": "2026-10", "scope": "all"}, headers=login(first.wecom_userid)))
    assert own["scope"] == "mine" and own["total"] == 5 and own["after_sales"] is None
    blocked = data(client.get(endpoint, params={"month": "2026-10", "owner": first.wecom_userid},
                              headers=login(second.wecom_userid)))
    assert blocked["total"] == 0 and blocked["after_sales"] is None
    assert client.get(endpoint, headers=login("songjia")).status_code == 403
    remove = "/api/v1/record-deletions/technical-order/TECH-TEST-waiting"
    assert client.request("DELETE", remove, headers=login(first.wecom_userid), json=deletion_body()).status_code == 403
    db.add(SysUserPermission(user_id=first.id, menus=["technical_orders"], buttons=["record:delete"], data_scope="self"))
    db.commit()
    assert client.request("DELETE", "/api/v1/record-deletions/technical-order/TECH-TEST-outside-team",
                          headers=login(first.wecom_userid), json=deletion_body()).status_code == 404
    assert data(client.request("DELETE", remove, headers=login(first.wecom_userid), json=deletion_body()))["deleted"]
    _deliver(client, sources[3])
    refreshed = data(client.get(endpoint, params={"month": "2026-10"}, headers=login("admin")))
    assert refreshed["after_sales"]["order_count"] == 4 and refreshed["totals"]["order_count"] == 4


def test_reconcile_refreshes_existing_work_orders_and_preserves_missing_node(db, monkeypatch):
    submitted = _time(5, 8, 30)
    initial = _approval("reconcile", "some-owner", submitted)
    original = SyncWecomApproval(
        sp_no=initial["sp_no"], sp_name="项目工单", template_id=initial["template_id"], template_key="unknown",
        status=1, apply_time=submitted, dispatch_status=3, detail={"fields": initial["fields"]},
    )
    db.add(original)
    db.commit()
    changed = _approval("reconcile", "some-owner", submitted, submitted + timedelta(hours=1))
    put_approval(changed)
    monkeypatch.setattr(dispatch_service, "now", lambda: _time(20, 15))
    dispatch_service.reconcile(db)
    db.refresh(original)
    assert original.dispatch_status == 3
    assert original.detail[DETAIL_KEY]["accepted_at"] == int(_time(5, 9, 30).timestamp())

    closed = _approval("reconcile", "some-owner", submitted, _time(5, 9, 30), _time(5, 14))
    closed.pop("process_list")
    put_approval(closed)
    dispatch_service.reconcile(db)
    db.refresh(original)
    assert original.status == 2 and original.detail[DETAIL_KEY]["completed_at"] is None
    assert original.detail["approved_time"] is not None
    assert db.scalar(select(SyncWecomApproval).where(SyncWecomApproval.sp_no == initial["sp_no"])).id == original.id


def test_type_breakdown_and_department_lead(client, login, db):
    department = SysDepartment(dept_code="TQATYPE", name="技术服务部")
    db.add(department)
    db.flush()
    password_hash = hash_password(settings.demo_password)
    worker = SysUser(wecom_userid="tech_type_worker", name="分类验收工程师", department_id=department.id,
                     position="技术支持工程师", password_hash=password_hash)
    lead = SysUser(wecom_userid="tech_type_lead", name="牵头人验收", password_hash=password_hash)
    db.add_all([worker, lead])
    db.flush()
    db.add(SysUserPermission(user_id=lead.id, menus=["technical_orders"],
                             buttons=["technical_orders:department"], data_scope="self", sections={}))
    dict_service.put(db, "technical_orders", "lead", {"userid": lead.wecom_userid})
    db.commit()

    orders = [
        (_approval("type-form", worker.wecom_userid, _time(2, 8, month=4), _time(2, 10, month=4), _time(2, 15, month=4)),
         {"工单主题": "设备故障", "工单类型": "现场确认", "备注": "已确认交接"}),
        (_approval("type-carryover", worker.wecom_userid, _time(31, 15, month=3), _time(1, 10, month=4), _time(1, 13, month=4)),
         {"工单主题": "设备安装调试"}),
        (_approval("type-unclear", worker.wecom_userid, _time(3, 13, month=4)),
         {"工单主题": "安装及故障维修", "单选": "智慧校园"}),
        (_approval("type-external", "admin", _time(2, 9, month=4)), {"工单主题": "设备巡检"}),
    ]
    for approval, fields in orders:
        approval["fields"].update(fields)
        _deliver(client, approval)

    endpoint = "/api/v1/technical-orders"
    params = {"month": "2026-04", "scope": "all", "page_size": 1}
    report = data(client.get(endpoint, params=params, headers=login(lead.wecom_userid)))
    assert report["scope"] == "department" and report["lead_name"] == lead.name
    assert report["total"] == 2 and len(report["items"]) == 1
    breakdown = {row["order_type"]: row for row in report["type_breakdown"]}
    assert set(breakdown) == {"现场确认", "安装调试", "未分类"}
    assert all(row["owner_id"] == worker.wecom_userid for row in breakdown.values())
    assert sum(row["order_count"] for row in breakdown.values()) == report["totals"]["order_count"] == 2
    assert sum(row["completed_count"] for row in breakdown.values()) == report["totals"]["completed_count"] == 2
    assert breakdown["安装调试"]["carryover_completed_count"] == 1

    filtered = data(client.get(endpoint, params={**params, "basis": "completed", "order_type": "现场确认"},
                               headers=login(lead.wecom_userid)))
    assert filtered["type_breakdown"] == report["type_breakdown"]
    [order] = filtered["items"]
    assert order["sp_no"] == "TECH-TEST-type-form" and order["order_type_source"] == "form"
    assert order["remarks"] == "已确认交接"
    own = data(client.get(endpoint, params={**params, "basis": "completed", "order_type": "安装调试"},
                          headers=login(worker.wecom_userid)))
    assert own["scope"] == "mine" and own["items"][0]["order_type_source"] == "subject"
    admin = data(client.get(endpoint, params={**params, "order_type": "巡检维护"}, headers=login("admin")))
    assert admin["total"] == 1 and admin["items"][0]["owner_id"] == "admin"


def test_service_matrix_uses_approval_categories_and_cell_details(client, login, db):
    department = SysDepartment(dept_code="TQMATRIX", name="技术服务部")
    db.add(department)
    db.flush()
    password_hash = hash_password(settings.demo_password)
    worker = SysUser(wecom_userid="tech_matrix_worker", name="售后甲", department_id=department.id,
                     position="售后工程师", password_hash=password_hash)
    empty = SysUser(wecom_userid="tech_matrix_empty", name="售后乙", department_id=department.id,
                    position="售后工程师", password_hash=password_hash)
    db.add_all([worker, empty])
    db.commit()

    in_month = (_time(2, 8, month=6), _time(2, 9, month=6), _time(2, 11, month=6))
    cross_month = (_time(31, 17, month=5), _time(1, 9, month=6), _time(1, 12, month=6))
    support = "技术支撑（技术、培训等支撑）"
    orders = [
        ("support", in_month, "智慧校园", support, {}),
        ("carryover", cross_month, "智慧校园", support, {}),
        ("waiting", in_month[:1], "智慧校园", support, {}),
        ("alarm", in_month, "一键报警", support, {}),
        ("school", in_month, "智慧校园", "工单补录", {"售后内容": "一中售后"}),
        ("removal", in_month, "无人机", "设备／线路拆除、迁移", {}),
        ("other", in_month, "自填项目", "历史工单主题", {"其他（项目名称）": "临时项目"}),
    ]
    for ident, times, project, subject, fields in orders:
        approval = _approval(f"matrix-{ident}", worker.wecom_userid, *times)
        approval["fields"].update({"所属项目": project, "工单主题": subject, **fields})
        _deliver(client, approval)
    _deliver(client, _approval("matrix-outside", "admin", *in_month))

    endpoint = "/api/v1/technical-orders"
    params = {"month": "2026-06", "page_size": 1}
    headers = login("admin")
    report = data(client.get(endpoint, params=params, headers=headers))
    assert report["total"] == 6 and len(report["items"]) == 1
    matrix = report["service_matrix"]
    assert matrix["projects"] == ["智慧校园", "一键报警", "体育综合", "英语听说", "无人机", "阳光饭堂", "学科运营", "安全管理中心", "其他"]
    assert len(matrix["contents"]) == 11 and matrix["contents"][-3:] == ["高级中学售后", "一中售后", "其他"]
    roster = {person["owner_id"] for person in report["after_sales"]["people"]}
    assert {person["id"] for person in matrix["people"]} == roster
    assert {worker.wecom_userid, empty.wecom_userid} <= roster
    cells = {(cell["project_category"], cell["service_content"]): cell for cell in matrix["cells"]}
    assert set(cells) == {("智慧校园", support), ("一键报警", support), ("智慧校园", "一中售后"),
                          ("无人机", "设备/线路拆除、迁移"), ("其他", "其他")}
    cell = cells[("智慧校园", support)]
    assert [cell[key] for key in ("order_count", "accepted_count", "completed_count", "carryover_completed_count")] == [2, 1, 2, 1]
    for metric in ("order_count", "accepted_count", "completed_count", "carryover_completed_count"):
        assert sum(item[metric] for item in cells.values()) == report["totals"][metric]
    assert all(item["owner_id"] == worker.wecom_userid for item in cells.values())

    filters = {**params, "owner": worker.wecom_userid, "project_category": "智慧校园", "service_content": support}
    for basis, subset, metric in [("submitted", None, "order_count"), ("submitted", "accepted", "accepted_count"),
                                  ("completed", None, "completed_count"), ("completed", "carryover", "carryover_completed_count")]:
        query = {**filters, "basis": basis, **({"detail_subset": subset} if subset else {})}
        drilldown = data(client.get(endpoint, params=query, headers=headers))
        assert drilldown["total"] == cell[metric] and drilldown["service_matrix"] == matrix
        assert drilldown["items"][0]["project_category"] == "智慧校园" and drilldown["items"][0]["service_content"] == support
        if subset:
            assert drilldown["items"][0]["sp_no"] == "TECH-TEST-matrix-" + ("support" if subset == "accepted" else "carryover")

    personal = data(client.get(endpoint, params={**params, "scope": "all"}, headers=login(empty.wecom_userid)))
    assert personal["scope"] == "mine" and not personal["service_matrix"]["cells"] and not personal["service_matrix"]["people"]
