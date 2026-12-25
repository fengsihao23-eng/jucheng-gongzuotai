"""员工、部门与全公司范围应在本人入口、汇总、历史文件与业务操作之间保持一致。"""
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.deps import build_principal
from app.core.response import BizError
from app.core.security import create_jwt
from app.models import HrEmployee, SysNotify, SysUser, SysUserPermission
from app.services import hr_service, record_followup_targets
from tests.conftest import data


@pytest.fixture
def person(db):
    def make(*sections, scope="dept", buttons=("hr:write", "hr:attendance"), menu=True, department=None):
        u = SysUser(wecom_userid="hr-access-" + uuid4().hex, name="人事测试账号",
                    workbench_enabled=True, department_id=department or db.scalar(
                        select(SysUser.department_id).where(SysUser.wecom_userid == "caofang")))
        db.add(u)
        db.flush()
        db.add(SysUserPermission(user_id=u.id, menus=["hr", "portal"] if menu else ["portal"], buttons=list(buttons),
                                 data_scope=scope, sections={"hr": list(sections)}))
        db.commit()
        db.expire(u)
        token, _ = create_jwt(u.id)
        return build_principal(u), {"Authorization": f"Bearer {token}"}
    return make


def test_menu_and_section_are_required_even_with_button(client, person):
    for _, h in (person("attendance", "recruit", "docs", scope="all", menu=False), person("employees", scope="all")):
        for url, body in [("attendance/recheck", {"period": "2026-09"}), ("attendance/rule", {"late_grace_minutes": 1}),
                          ("docs/minutes", {"raw_text": "测试纪要"}), ("alerts/scan", {"notify": False}),
                          ("recruit/jd", {"position": "测试岗位"}), ("analysis/ppt", {"period": "2026-09"})]:
            method = "PUT" if url == "attendance/rule" else "POST"
            assert client.request(method, "/api/v1/hr/" + url, json=body, headers=h).status_code == 403
        for url in ("overview", "attendance/summary", "recruit/funnel", "analysis", "docs"):
            assert client.get("/api/v1/hr/" + url, headers=h).status_code == 403


def test_self_empty_scope_never_fabricates_profiles(client, person):
    _, h = person("overview", "employees", "analysis", scope="self")
    overview = data(client.get("/api/v1/hr/overview", headers=h))
    assert overview["profile_count"] == overview["kpi"]["active"] == 0
    assert overview["pending_profile_count"] == 1 and "尚未建档" in overview["profile_hint"]
    assert all(overview["kpi"][key] is None for key in ("attendance_exceptions", "alerts", "candidates"))
    analysis = data(client.get("/api/v1/hr/analysis", headers=h))
    assert analysis["turnover"]["year"]["avg_headcount"] == 0
    assert analysis["efficiency"]["payment_total"] is None
    assert not analysis["headcount"]["rows"]
    assert data(client.get("/api/v1/hr/employees", headers=h)) == []


def test_department_attendance_docs_and_mcp(client, db, person, login):
    from app.mcp_server.server import t_attendance
    p, h = person("overview", "employees", "analysis", "attendance", "alerts", "docs", "recruit")
    users = set(db.scalars(hr_service.visible_user_ids(p)))
    ids = set(db.scalars(select(HrEmployee.user_id).where(HrEmployee.user_id.in_(users))))
    assert ids and {r["user_id"] for r in data(client.get("/api/v1/hr/employees", headers=h))} == ids
    overview = data(client.get("/api/v1/hr/overview", headers=h))
    assert overview["profile_count"] == len(ids) and overview["kpi"]["candidates"] is None
    assert {r["dept_code"] for r in overview["headcount"]} == {p.dept_code}
    assert all(a["user_id"] in users for a in overview["alerts"])
    assert client.get("/api/v1/hr/recruit/candidates", headers=h).status_code == 403
    assert client.get("/api/v1/hr/attendance/export?period=2026-09", headers=h).status_code == 403
    assert client.post("/api/v1/hr/analysis/ppt", headers=h, json={"period": "2026-09"}).status_code == 403
    summary = data(client.get("/api/v1/hr/attendance/summary?period=2026-09", headers=h))
    assert summary["summary_rows"] and not summary["file"] and not summary["import"]["row_errors"]
    for group in ("summary_rows", "exceptions", "crosscheck"):
        assert all(r.get("user_id") in users for r in summary[group])
    mcp = t_attendance(db, p, "2026-09")
    assert not mcp["files"] and "人均回款" not in mcp["summary"]
    assert all(row["user_id"] in users for row in mcp["data"]["summary_rows"])
    outside = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "dingrui"))
    with pytest.raises(BizError):
        record_followup_targets.resolve(db, p, "hr-attendance", {"id": f"2026-09:{outside}"})
    for target, code in ((outside, 404), (None, 403), (next(iter(ids)), 200)):
        r = client.post("/api/v1/hr/docs/generate", json={"doc_type": "leave_cert", "user_id": target}, headers=h)
        assert r.status_code == code
    file = data(r)["document"]["file"]
    assert client.get(file["url"], headers=h).status_code == 200
    assert client.get(file["url"], headers=login("zengli")).status_code == 404
    other, headers = person("docs", department=db.get(SysUser, outside).department_id)
    assert client.get(file["url"], headers=headers).status_code == 404
    assert client.get(f"/api/v1/files/{file['id']}", headers=headers).status_code == 404
    with pytest.raises(BizError):
        t_attendance(db, other, "2026-09")


def test_hr_links_and_notifications_are_rechecked_on_downgrade(client, db, person, login):
    p, h = person("attendance", "analysis", "alerts", scope="all")
    periods = data(client.get("/api/v1/hr/attendance/periods", headers=h))
    # 其他套件也可以在临时目录生成考勤原件，使用当前测试存储中实际存在的附件。
    from app.core.storage import file_path
    from app.models import SysFile
    source = next(i["source"] for i in periods if i.get("source") and
                  file_path(db.get(SysFile, i["source"]["id"])).is_file())
    export = data(client.get("/api/v1/hr/attendance/export?period=2026-09", headers=h))
    for f in (source, export):
        assert client.get(f["url"]).status_code == 401
        assert client.get(f["url"], headers=h).status_code == 200
        assert client.get(f["url"], headers=login("zengli")).status_code == 404
    notice = SysNotify(user_id=p.id, channel="inapp", msg_type="hr_monthly", title="测试月报",
                       content="全公司统计", ref_type="hr_monthly", ref_id="2026-09")
    db.add(notice)
    db.commit()
    assert data(client.get("/api/v1/notifications", headers=h))["total"] == 1
    db.get(SysUserPermission, p.id).data_scope = "self"
    db.commit()
    assert data(client.get("/api/v1/notifications", headers=h))["total"] == 0
    for f in (source, export):
        assert client.get(f["url"], headers=h).status_code == 404


def test_documents_can_select_their_scoped_employee_without_roster_access(client, db, person):
    actor, headers = person("docs", scope="self")
    route = "/api/v1/hr/docs/targets"
    options = data(client.get(route, headers=headers))
    assert options == [{"user_id": actor.id, "name": actor.user.name,
                        "dept_name": actor.user.department.name, "position": actor.user.position}]
    assert client.get("/api/v1/hr/employees", headers=headers).status_code == 403
    other, roster_headers = person("employees", scope="all")
    assert client.get(route, headers=roster_headers).status_code == 403
    assert client.post("/api/v1/hr/docs/risk-check", headers=headers,
                       json={"doc_type": "labor_contract", "user_id": other.id}).status_code == 404


def test_employee_answers_do_not_use_sample_policies_in_production(client, login, monkeypatch):
    monkeypatch.setattr(hr_service.settings, "environment", "prod")
    monkeypatch.setattr(hr_service, "_kb_search", lambda *args, **kwargs: [])
    result = data(client.post("/api/v1/hr/qa", headers=login("zengli"),
                              json={"question": "工资什么时候发"}))
    assert result["engine"] == "no_match"
    assert "暂未找到" in result["answer"]
    assert result["sources"] == []
