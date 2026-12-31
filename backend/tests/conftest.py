"""测试夹具。每个测试进程使用独立数据库（TEST_DB，默认 jucheng_test），会话开始时重建并写入种子数据。

“今天”固定为 FAKE_TODAY（默认 2026-10-20），保证验收数字可复现。
"""
import os
import subprocess
import tempfile
from contextlib import contextmanager

TEST_DB = os.environ.get("TEST_DB", "jucheng_test")
os.environ.setdefault("FAKE_TODAY", "2026-10-20")
os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = f"postgresql+psycopg://localhost/{TEST_DB}"
os.environ["DATA_SOURCE_MODE"] = "mock"
os.environ["DATA_SOURCE_OVERRIDES"] = ""
os.environ["STORAGE_DIR"] = os.path.join(tempfile.gettempdir(), f"{TEST_DB}_var", "files")
os.environ["LLM_API_KEY"] = ""
os.environ["ASSISTANT_HOST_ACCESS"] = "false"
os.environ["ASSISTANT_HOST_HOME"] = os.path.join(tempfile.gettempdir(), f"{TEST_DB}_host")

subprocess.run(["createdb", TEST_DB], capture_output=True)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def seeded():
    from scripts import seed
    seed.main()
    yield


@pytest.fixture(scope="session")
def client(seeded):
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture
def db():
    from app.core.db import SessionLocal
    s = SessionLocal()
    yield s
    s.close()


@pytest.fixture
def hikvision_test_scope(db):
    from app.core.timeutil import utcnow
    from app.models import HikvisionSchoolScope

    db.add(HikvisionSchoolScope(
        id=1, revision="test", file_name="测试学校台账.xlsx", synced_at=utcnow(), installed=2,
        identities={"names": {"测试区域": True, "测试点位": True}, "ips": {}, "codes": {}},
    ))
    db.commit()
    yield
    db.rollback()
    db.delete(db.get(HikvisionSchoolScope, 1))
    db.commit()


_tokens: dict[str, str] = {}


@pytest.fixture(scope="session")
def login(client):
    """login("chenjing") -> {"Authorization": "Bearer ..."}"""
    from app.core.config import settings

    def _login(userid: str) -> dict:
        if userid not in _tokens:
            r = client.post("/api/v1/auth/login", json={"username": userid, "password": settings.demo_password})
            assert r.status_code == 200, r.text
            _tokens[userid] = r.json()["data"]["token"]
        return {"Authorization": f"Bearer {_tokens[userid]}"}
    return _login


def deletion_body(**fields):
    from app.core.config import settings

    return {"password": settings.operations_delete_password, **fields}


@pytest.fixture
def grant_all_business(db):
    """Explicitly authorize a company-wide test and restore the user's previous scope."""
    from sqlalchemy import select
    from app.models import SysUser

    previous = {}

    def grant(userid):
        user = db.scalar(select(SysUser).where(SysUser.wecom_userid == userid))
        previous.setdefault(user, user.all_business_access)
        user.all_business_access = True
        db.commit()

    yield grant
    db.rollback()
    for user, flag in previous.items():
        user.all_business_access = flag
    db.commit()


@contextmanager
def collection_menu(db, user):
    """Temporarily grant the named workbook owner access to their collection rows."""
    from app.core.deps import build_principal
    from app.models import SysUserPermission

    original = db.get(SysUserPermission, user.id)
    if original:
        old_menus = list(original.menus)
        original.menus = sorted(set(old_menus) | {"collections"})
    else:
        p = build_principal(user)
        db.add(SysUserPermission(user_id=user.id, menus=sorted(p.menus | {"collections"}),
                                 buttons=sorted(p.buttons), data_scope=p.data_scope))
    db.commit()
    db.expire(user, ["permission_override"])
    try:
        yield
    finally:
        if original:
            original.menus = old_menus
        else:
            db.delete(db.get(SysUserPermission, user.id))
        db.commit()
        db.expire(user, ["permission_override"])


def add_project_test_members(db, codes, *accounts):
    from sqlalchemy import select
    from app.models import BizProject, KeyProjectMember, SysUser

    users = list(db.scalars(select(SysUser.id).where(SysUser.wecom_userid.in_(accounts))))
    projects = db.scalars(select(BizProject).where(BizProject.project_code.in_(codes))).unique().all()
    for project in projects:
        for user_id in users:
            if project.owner_id != user_id and db.get(KeyProjectMember, (project.id, user_id)) is None:
                db.add(KeyProjectMember(project_id=project.id, user_id=user_id))
    db.commit()


def data(resp, code: int = 0):
    """断言统一响应包并返回 data。"""
    body = resp.json()
    assert body["code"] == code, body
    return body["data"]


@pytest.fixture
def kb_review_enabled(client, login):
    """Exercise the original moderated workflow explicitly during large-import mode."""
    h = login("admin")
    path = "/api/v1/admin/kb-import-review"
    initial = data(client.get(path, headers=h))
    if not initial["enabled"]:
        data(client.put(path, headers=h, json={"version":initial["version"],"enabled":True}))
    try:
        yield
    finally:
        current = data(client.get(path, headers=h))
        if current["enabled"] != initial["enabled"]:
            data(client.put(path, headers=h, json={"version":current["version"],"enabled":initial["enabled"]}))
