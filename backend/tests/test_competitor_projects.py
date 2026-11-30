from datetime import timedelta

from app.core.config import settings
from app.core.security import hash_password
from app.core.timeutil import today
from app.models import SysUser, SysUserPermission
from conftest import data

ENDPOINT = "/api/v1/competitor-projects"


def test_register_search_and_keep_competitor_history(client, login, db):
    editor = login("admin")
    account = SysUser(wecom_userid="competitor_ledger_reader", name="对手台账只读人员",
                      password_hash=hash_password(settings.demo_password))
    db.add(account)
    db.flush()
    db.add(SysUserPermission(user_id=account.id, menus=["projects", "intel"], buttons=[], data_scope="self", sections={}))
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
