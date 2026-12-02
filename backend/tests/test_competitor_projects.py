import json
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app.core.config import settings
from app.core.security import hash_password
from app.core.timeutil import today
from app.models import BusinessRecordDeletion, MktCompetitorProject, MktCompetitorUpdate, RecordFollowup, SysUser, SysUserPermission
from conftest import data, deletion_body

ENDPOINT = "/api/v1/competitor-projects"


def test_register_search_and_keep_competitor_history(client, login, db):
    editor = login("admin")
    account = SysUser(wecom_userid="competitor_ledger_reader", name="对手台账只读人员",
                      password_hash=hash_password(settings.demo_password))
    db.add(account)
    db.flush()
    db.add(SysUserPermission(user_id=account.id, menus=["competitor_projects"], buttons=[], data_scope="self", sections={}))
    db.commit()
    reader = login(account.wecom_userid)
    first = {
        "school_name": "星河实验学校", "competitor_name": "对手甲",
        "signed_on": "2026-09-11", "expires_on": (today() + timedelta(days=10)).isoformat(),
    }
    second = {"school_name": "海棠%学校", "competitor_name": "对手乙", "signed_on": "2026-10-12"}
    created = data(client.post(ENDPOINT, json={**first, "initial_update": "确认实施单位"}, headers=editor))
    other = data(client.post(ENDPOINT, json=second, headers=editor))
    detail_url = f"{ENDPOINT}/{created['id']}"
    assert client.post(ENDPOINT, json=first, headers=reader).status_code == 403
    assert client.get(ENDPOINT, headers=login("zengli")).status_code == 403
    assert client.get(detail_url, headers=login("zengli")).status_code == 403
    assert client.post(detail_url + "/updates", json={"content": "  "}, headers=editor).status_code == 400

    new = data(client.post(detail_url + "/updates", json={"content": "  对手已进校演示  "}, headers=editor))
    assert new["content"] == "对手已进校演示"
    timeline = data(client.get(detail_url, headers=reader))["updates"]
    assert [item["content"] for item in timeline] == ["对手已进校演示", "确认实施单位"]
    assert all(item["author"] and item["created_at"] for item in timeline)
    assert client.post(detail_url + "/updates", json={"content": "越权更新"}, headers=reader).status_code == 403

    for keyword in ("对手甲", "星河"):
        result = data(client.get(ENDPOINT, params={"keyword": keyword}, headers=reader))
        assert result["total"] == result["stats"]["expiring"] == 1
        assert result["items"][0]["latest_update"] == new["content"]
    assert data(client.get(ENDPOINT, params={"keyword": "%"}, headers=reader))["items"][0]["id"] == other["id"]
    for sort_by in ("school_name", "competitor_name"):
        asc = data(client.get(ENDPOINT, params={"sort_by": sort_by, "direction": "asc"}, headers=reader))["items"]
        desc = data(client.get(ENDPOINT, params={"sort_by": sort_by, "direction": "desc"}, headers=reader))["items"]
        assert [row["id"] for row in asc] == [row["id"] for row in reversed(desc)]
    dated = data(client.get(ENDPOINT, params={"signed_from": "2026-10-01", "signed_to": "2026-10-31"}, headers=reader))
    assert [row["id"] for row in dated["items"]] == [other["id"]]
    expires = data(client.get(ENDPOINT, params={"expires_from": first["expires_on"], "expires_to": first["expires_on"]},
                              headers=reader))
    assert [row["id"] for row in expires["items"]] == [created["id"]]
    second_page = data(client.get(ENDPOINT, params={"page": 2, "page_size": 1}, headers=reader))
    assert second_page["stats"]["records"] == 2 and len(second_page["items"]) == 1

    corrected = {**first, "school_name": "星河中学", "expected_revision": created["revision"]}
    edited = data(client.put(detail_url, json=corrected, headers=editor))
    assert edited["school_name"] == "星河中学" and edited["revision"] == created["revision"] + 1
    assert client.put(detail_url, json=corrected, headers=editor).status_code == 409
    assert data(client.get(detail_url, headers=reader))["updates"] == timeline
    assert client.post(ENDPOINT, json={**first, "expires_on": "2026-08-31"}, headers=editor).status_code == 400
    assert client.get(ENDPOINT, params={"expires_from": "2026-12-31", "expires_to": "2026-10-01"},
                      headers=reader).status_code == 400


def test_school_is_optional_and_edit_appends_to_competitor_history(client, login):
    editor = login("admin")
    name = "仅对手名-" + uuid4().hex[:8]
    created = data(client.post(ENDPOINT, json={"competitor_name": name}, headers=editor))
    assert created["school_name"] == "" and created["signed_on"] is None and created["expires_on"] is None
    assert client.post(ENDPOINT, json={"competitor_name": "   "}, headers=editor).status_code == 400
    route = f"{ENDPOINT}/{created['id']}"
    edit = {"competitor_name": name, "expected_revision": created["revision"]}
    first = data(client.put(route, json={**edit, "school_name": "核对学校", "signed_on": "2026-10-01",
        "expires_on": "2026-11-01", "latest_update": "首条动态"}, headers=editor))
    edit["expected_revision"] = first["revision"]
    assert client.put(route, json={**edit, "signed_on": "2026-12-01"}, headers=editor).status_code == 400
    cleared = data(client.put(route, json={**edit, "school_name": "", "latest_update": "追加动态"}, headers=editor))
    assert cleared["school_name"] == "" and cleared["signed_on"] == "2026-10-01" and cleared["expires_on"] == "2026-11-01"
    result = data(client.get(ENDPOINT, params={"keyword": name}, headers=editor))
    assert result["stats"]["records"] == 1 and result["stats"]["schools"] == 0
    assert result["items"][0]["latest_update"] == "追加动态"
    assert [row["content"] for row in data(client.get(route, headers=editor))["updates"]] == ["追加动态", "首条动态"]


def test_competitor_permissions_shared_progress_and_removal(client, login, db):
    admin = login("admin")
    user = SysUser(wecom_userid="competitor_workflow", name="对手跟进专员", password_hash=hash_password(settings.demo_password))
    db.add(user)
    db.commit()
    actor = login(user.wecom_userid)
    settings_url = f"/api/v1/admin/users/{user.id}"
    catalog = data(client.get("/api/v1/admin/roles", headers=admin))
    group = next(group for group in catalog["permission_groups"] if group["key"] == "competitor_projects")
    assert group["label"] == "对手信息"
    assert set(group["buttons"]) == {
        "competitor_projects:write", "competitor_projects:feedback", "competitor_projects:delete",
    }

    def grant(menus, buttons):
        current = data(client.get(settings_url + "/effective-permissions", headers=admin))
        return data(client.put(settings_url + "/permissions", headers=admin, json={
            "role_codes": [], "expected_revision": current["permission_revision"], "workbench_enabled": True,
            "permissions": {"menus": menus, "buttons": buttons, "data_scope": "self"},
        }))

    grant(["projects", "intel"], ["intel:write"])
    assert client.get(ENDPOINT, headers=actor).status_code == 403
    profile = grant(["competitor_projects"], ["competitor_projects:feedback"])
    assert "competitor_projects" in profile["menu_keys"] and "projects" not in profile["menu_keys"]
    assert client.get("/api/v1/business-workbook/tender", headers=actor).status_code == 403
    fields = {"school_name": "跟进验收学校", "competitor_name": "联调对手"}
    assert client.post(ENDPOINT, json=fields, headers=actor).status_code == 403

    project = data(client.post(ENDPOINT, json={**fields, "initial_update": "旧动态"}, headers=admin))
    grant(["competitor_projects"], ["competitor_projects:write"])
    denied = client.put(f"{ENDPOINT}/{project['id']}", json={**fields, "expected_revision": project["revision"],
        "latest_update": "越权追加"}, headers=actor)
    assert denied.status_code == 403
    grant(["competitor_projects"], ["competitor_projects:feedback"])
    target = f"/api/v1/record-followups/competitor-project/{project['id']}"
    existing = data(client.get(target, headers=actor))
    assert existing["can_feedback"] and existing["can_discuss"] and existing["legacy"][0]["content"] == "旧动态"
    progress = {"client_id": str(uuid4()), "action": "progress", "content": "现场情况已核对", "status": "blocked",
                "problems": "仍缺清单", "next_step": "再次约时间", "expected_progress": existing["progress_revision"]}
    saved = data(client.post(target, headers=actor, data={"payload": json.dumps(progress)},
                             files={"files": ("记录.txt", b"fixture", "text/plain")}))
    assert saved["latest"]["content"] == progress["content"]
    assert saved["items"][0]["problems"] == "仍缺清单" and saved["items"][0]["next_step"] == "再次约时间"
    assert [row["content"] for row in saved["legacy"]] == ["旧动态"]
    file_url = saved["items"][0]["attachments"][0]["url"]
    assert client.get(file_url, headers=actor).content == b"fixture"
    history = data(client.get(f"{ENDPOINT}/{project['id']}", headers=actor))["updates"]
    assert [row["content"] for row in history] == [progress["content"], "旧动态"]

    remove = "/api/v1/record-deletions"
    remove_update = f"{remove}/competitor-update/{history[0]['id']}"
    remove_project = f"{remove}/competitor-project/{project['id']}"
    assert client.request("DELETE", remove_update, headers=actor, json=deletion_body()).status_code == 403
    grant(["competitor_projects"], ["competitor_projects:delete"])
    listing = data(client.get(target, headers=actor))
    assert not listing["can_discuss"] and not listing["can_feedback"]
    assert client.post(target, headers=actor, json={"client_id": str(uuid4()), "action": "note", "content": "越权"}).status_code == 403
    assert client.request("DELETE", remove_update, headers=actor, json={"password": "错误口令"}).status_code == 400
    assert data(client.request("DELETE", remove_update, headers=actor, json=deletion_body()))["deleted"]
    assert client.get(file_url, headers=actor).status_code == 404
    assert not data(client.get(target, headers=actor))["items"]
    before = data(client.get(ENDPOINT, params={"keyword": fields["school_name"]}, headers=actor))["items"][0]
    assert before["latest_update"] == "旧动态"

    grant(["competitor_projects"], ["competitor_projects:feedback", "competitor_projects:delete"])
    requested = data(client.post(target, headers=admin, json={
        "client_id": str(uuid4()), "action": "request", "recipient_id": user.id, "content": "请核对合同",
    }))
    request_id = next(item["id"] for item in requested["items"] if item["action"] == "request")
    answer = {"client_id": str(uuid4()), "action": "reply", "reply_to_id": request_id, "content": "已核对"}
    replied = data(client.post(target, headers=actor, json=answer))
    reply_id = next(item["id"] for item in replied["items"] if item["action"] == "reply")
    assert data(client.request("DELETE", f"{remove}/competitor-discussion/{reply_id}",
                               headers=actor, json=deletion_body()))["deleted"]
    remaining = data(client.get(target, headers=actor))
    assert remaining["pending"] == 0 and remaining["items"][0]["replied"]
    assert client.post(target, headers=actor, json={**answer, "client_id": str(uuid4())}).status_code == 409
    assert data(client.request("DELETE", f"{remove}/competitor-discussion/{request_id}",
                               headers=actor, json=deletion_body()))["deleted"]
    assert not data(client.get(target, headers=actor))["items"]

    assert data(client.request("DELETE", remove_project, headers=actor, json=deletion_body()))["deleted"]
    assert client.get(target, headers=actor).status_code == 404
    assert client.get(f"{ENDPOINT}/{project['id']}", headers=actor).status_code == 404
    assert client.put(f"{ENDPOINT}/{project['id']}", headers=admin, json={**fields, "expected_revision": 1}).status_code == 404
    assert data(client.get(ENDPOINT, params={"keyword": fields["school_name"]}, headers=actor))["total"] == 0

    assert db.scalar(select(MktCompetitorProject.id).where(MktCompetitorProject.id == project["id"])
                     .execution_options(include_removed_records=True)) == project["id"]
    assert db.scalar(select(MktCompetitorUpdate.id).where(MktCompetitorUpdate.id == history[0]["id"])
                     .execution_options(include_removed_records=True)) == history[0]["id"]
    assert db.get(BusinessRecordDeletion, (RecordFollowup.__tablename__, str(saved["items"][0]["id"])))
