from datetime import date, datetime

from app.core.security import create_jwt
from app.core.timeutil import TZ
from app.models import (BizProject, BizProjectMilestone, BusinessRecordDeletion, OpsProject, OpsTask, OpsTaskPolicy,
                        SysUser, SysUserPermission)
from app.services import dict_service, technical_engineer_orders as engineers
from tests.conftest import data

BASE = "/api/v1/technical-orders/engineers"
PREVIOUS = date(2026, 11, 25)
CURRENT = date(2026, 12, 10)


def _staff(db, key, name, *, buttons=None):
    user = SysUser(wecom_userid=key, name=name)
    db.add(user)
    db.flush()
    if buttons is not None:
        db.add(SysUserPermission(user_id=user.id, menus=["technical_orders"], buttons=buttons, data_scope="self"))
    db.commit()
    return user


def _headers(user):
    return {"Authorization": "Bearer " + create_jwt(user.id)[0]}


def _ops_task(db, project, owner, due, *, status="doing", approval="approved"):
    task = OpsTask(project_id=project.id, creator_id=project.owner_id, owner_id=owner.id, title="月度验收任务",
                   due_date=due, plan_month=due.strftime("%Y-%m"), status=status, approval_status=approval,
                   completed_at=datetime.combine(due, datetime.min.time(), TZ) if status == "done" else None)
    db.add(task)
    db.flush()
    return task


def _project_task(db, code, owner, due, *, key=False, general=False, project_status=2, done=False):
    project = BizProject(project_code=code, name=code, owner_id=owner.id, customer_name="验收客户", business_line="XY",
                         status=project_status, is_key=key, in_general_workspace=general)
    task = BizProjectMilestone(project=project, node_name="验收任务", owner_id=owner.id, seq=1, plan_date=due,
                               status=3 if done else 2, finish_date=due if done else None)
    db.add(task)
    db.flush()
    return task


def test_engineer_monthly_counts_track_live_owners_and_task_states(client, db, login):
    owner = _staff(db, "engineer-test-one", "工程师甲")
    zero = _staff(db, "engineer-test-two", "工程师乙")
    outside = _staff(db, "engineer-test-outside", "名单外员工")
    dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, [owner.id, zero.id])
    project = OpsProject(name="技术工程师月度统计验收", owner_id=owner.id)
    db.add(project)
    db.flush()
    pending = _ops_task(db, project, owner, PREVIOUS)
    _ops_task(db, project, owner, CURRENT, status="done")
    _ops_task(db, project, owner, PREVIOUS, status="done")
    _ops_task(db, project, owner, CURRENT, approval="department_pending")
    _ops_task(db, project, outside, CURRENT, status="done")
    archived = _ops_task(db, project, owner, CURRENT, status="done")
    db.add(OpsTaskPolicy(task_id=archived.id, archived_at=datetime(2026, 12, 10, tzinfo=TZ), archived_by=owner.id))
    key = _project_task(db, "TEST-TECH-KEY", owner, CURRENT, key=True)
    _project_task(db, "TEST-TECH-GEN", owner, CURRENT, general=True, done=True)
    _project_task(db, "TEST-TECH-GEN-PREV", owner, PREVIOUS, general=True)
    _project_task(db, "TEST-TECH-LEDGER", owner, CURRENT)
    _project_task(db, "TEST-TECH-ENDED", owner, CURRENT, general=True, project_status=5)
    erased = _project_task(db, "TEST-TECH-ERASED", owner, CURRENT, key=True, done=True)
    db.add(BusinessRecordDeletion(resource="biz_project_milestone", record_key=str(erased.id), removed_by=owner.id))
    db.commit()

    def stats(month="2026-12"):
        response = client.get(BASE, params={"month": month}, headers=login("admin"))
        assert response.headers["cache-control"] == "no-store"
        return data(response)["people"]

    primary, empty = stats()
    assert primary == {"user_id": owner.id, "name": owner.name, "operations_count": 2, "key_count": 1,
                       "general_count": 2, "completed_count": 2, "completion_rate": 0.4}
    assert empty == {"user_id": zero.id, "name": zero.name, "operations_count": 0, "key_count": 0,
                     "general_count": 0, "completed_count": 0, "completion_rate": None}
    assert stats("2026-11")[0]["operations_count"] == 2
    assert stats("2026-11")[0]["key_count"] == 0
    assert client.get(BASE, params={"month": "2026-13"}, headers=login("admin")).status_code == 400

    pending.status, pending.completed_at = "done", datetime(2026, 12, 11, 9, tzinfo=TZ)
    key.owner_id = zero.id
    _project_task(db, "TEST-TECH-NEW", zero, CURRENT, general=True)
    db.commit()
    primary, moved = stats()
    assert primary["key_count"] == 0 and primary["completed_count"] == 3 and primary["completion_rate"] == 0.75
    assert moved["key_count"] == moved["general_count"] == 1 and moved["completed_count"] == 0


def test_roster_is_saved_by_existing_technical_orders_lead(client, db):
    worker = _staff(db, "engineer-roster-new", "新人验收")
    self_only = _staff(db, "engineer-roster-self", "仅本人", buttons=[])
    reader = _staff(db, "engineer-roster-reader", "部门查看人", buttons=["technical_orders:department"])
    lead = _staff(db, "engineer-roster-lead", "部门牵头人", buttons=["technical_orders:department"])
    prior_lead = dict_service.get(db, engineers.ROSTER_TYPE, "lead")
    dict_service.put(db, engineers.ROSTER_TYPE, "lead", {"userid": lead.wecom_userid})
    dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, [])
    db.commit()
    try:
        assert client.get(BASE, headers=_headers(self_only)).status_code == 403
        assert client.get(BASE, headers=_headers(worker)).status_code == 403
        assert not data(client.get(BASE, headers=_headers(reader)))["can_manage_roster"]
        assert client.post(BASE, headers=_headers(reader), json={"user_id": worker.id}).status_code == 403
        assert client.get(BASE + "/options", headers=_headers(reader)).status_code == 403
        headers = _headers(lead)
        assert data(client.get(BASE, headers=headers)) == {"month": "2026-10", "can_manage_roster": True, "people": []}
        [candidate] = data(client.get(BASE + "/options", params={"keyword": worker.name}, headers=headers))
        assert candidate["user_id"] == worker.id
        assert client.post(BASE, headers=headers, json={"user_id": 9999999}).status_code == 404
        for _ in range(2):
            assert data(client.post(BASE, json={"user_id": worker.id}, headers=headers))["user_id"] == worker.id
        assert dict_service.get(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY) == [worker.id]
        assert [row["user_id"] for row in data(client.get(BASE, headers=_headers(reader)))["people"]] == [worker.id]
        assert data(client.get(BASE + "/options", params={"keyword": worker.name}, headers=headers)) == []
    finally:
        dict_service.put(db, engineers.ROSTER_TYPE, "lead", prior_lead)
        dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, [])
        db.commit()
