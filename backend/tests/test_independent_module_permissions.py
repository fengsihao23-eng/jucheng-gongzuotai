from sqlalchemy import select

from app.models import SysUser
from tests.conftest import data


MODULES = {
    "collections": "/collections",
    "approvals": "/wecom-approval/records",
}


def test_module_switches_are_independent_on_the_existing_session(client, login, db):
    admin, staff = login("admin"), login("chenjing")
    actor = db.scalar(select(SysUser).where(SysUser.wecom_userid == "chenjing"))
    root = f"/api/v1/admin/users/{actor.id}"
    catalog = data(client.get("/api/v1/admin/roles", headers=admin))
    groups = {group["key"]: group for group in catalog["permission_groups"] if group["key"]}
    assert set(MODULES) <= groups.keys()
    assert "operations:feedback" in groups["operations"]["buttons"]
    baseline = data(client.get(root + "/effective-permissions", headers=admin))
    current = baseline

    def save(permissions):
        return data(client.put(root + "/permissions", headers=admin, json={
            "role_codes": baseline["assigned_roles"],
            "expected_revision": current["permission_revision"],
            "permissions": permissions,
        }))

    profile = data(client.get("/api/v1/auth/me", headers=staff))
    assert set(MODULES) <= set(profile["menus"])
    try:
        current = save({"menus": ["contracts", "receivables"], "buttons": [], "data_scope": "all"})
        for endpoint in MODULES.values():
            assert client.get("/api/v1" + endpoint, headers=staff).status_code == 403
        assert client.get("/api/v1/finance-ledgers/schema", headers=staff).status_code == 200
        assert client.get("/api/v1/business-workbook/collections", headers=staff).status_code == 403

        for key, endpoint in MODULES.items():
            current = save({"menus": [key], "buttons": [], "data_scope": "all"})
            actual = data(client.get("/api/v1/auth/me", headers=staff))
            assert key in actual["menus"] and not (set(MODULES) - {key}) & set(actual["menus"])
            assert client.get("/api/v1" + endpoint, headers=staff).status_code == 200
            for other in set(MODULES) - {key}:
                assert client.get("/api/v1" + MODULES[other], headers=staff).status_code == 403
    finally:
        save(baseline["individual_permissions"])
