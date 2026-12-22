"""仅使用虚构资料。人事登记表不进入后台模型、共享池或知识审核。"""
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.storage import file_brief
from app.models import ImportBatch, SysFile
from app.services import intake_agent, smart_intake
from tests.conftest import data, deletion_body
from tests.test_intake_agent import _book


@pytest.fixture
def local_only(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("私密资料不能发给模型或加入共享池")

    monkeypatch.setattr(intake_agent.pi_bridge, "run", reject)
    monkeypatch.setattr(smart_intake, "describe_table", reject)
    monkeypatch.setattr(smart_intake, "describe_document", reject)


def _upload(client, owner, filename="人事信息登记表.xlsx", intelligent=True):
    content = _book({"说明": [["测试样例", uuid4().hex]] * 3,
                     "资料": [["姓名", "工号", "入职日期", "联系电话"], ["虚拟员工", "员工甲", "测试日期", "无"]]})
    return data(client.post("/api/v1/imports", headers=owner, files={"file": (filename, content)},
                            data={"intelligent": str(intelligent).lower()}))


def _ids(client, user, scope):
    result = data(client.get("/api/v1/imports", headers=user, params={"scope": scope, "page_size": 100}))
    return {x["id"] for x in result["items"]}


@pytest.mark.parametrize("filename,intelligent", [("人事信息登记表.xlsx", True), ("资料.xlsx", True), ("资料.xlsx", False)])
def test_private_upload_not_listed_shared_or_planned(client, login, local_only, filename, intelligent):
    owner = login("wujun")
    row = _upload(client, owner, filename, intelligent)
    root = f"/api/v1/imports/{row['id']}"
    assert row["sensitive"] and row["stage"] == "private" and row["actions"] == ["withdraw"]
    assert not row.get("agent_plan") and not row.get("kb_doc")
    assert row["id"] in _ids(client, owner, "mine")
    assert client.get(row["file"]["url"], headers=owner).status_code == 200
    for user in (login("admin"), login("songjia"), login("zengli")):
        for path in (root, root + "/text", row["file"]["url"], f"/api/v1/files/{row['file']['id']}"):
            assert client.get(path, headers=user).status_code == 404
    for scope in ("all", "pool", "todo"):
        assert row["id"] not in _ids(client, login("admin"), scope)
    for action, body in (("to-pool", {"note": "协助整理"}), ("analyze", {}), ("retry", {}),
                         ("to-kb", {}), ("to-clean", {"target": "contract"}),
                         ("confirm-kb", {"category": "制度", "visibility": "all"})):
        assert client.post(f"{root}/{action}", headers=owner, json=body).status_code == 403
    withdrawn = data(client.post(f"{root}/withdraw", headers=owner, json=deletion_body()))
    assert withdrawn["stage"] == "withdrawn" and not withdrawn["file"] and not withdrawn["actions"]
    assert data(client.get(root, headers=owner))["filename"] == "已撤回的资料"
    assert client.get(root + "/text", headers=owner).status_code == 404
    assert client.get(row["file"]["url"], headers=owner).status_code == 404


def test_historical_draft_protected_on_decision_and_background_replay(client, login, db, local_only):
    owner = login("wujun")
    receipt = _upload(client, owner)
    row = db.get(ImportBatch, receipt["id"])
    version = uuid4().hex
    plan = {"version": version, "state": "draft", "steps": [{"kind": "knowledge", "title": "人事信息登记表"}]}
    row.route, row.status, row.filename = "agent", "pending", "之前的文件.xlsx"
    row.suggestion = {"agent_plan": plan}
    db.commit()
    root = f"/api/v1/imports/{row.id}"
    assert row.id not in _ids(client, login("admin"), "all")
    assert client.post(root + "/decision", headers=owner, json={"version": version, "approve": True}).status_code == 403
    row.status = "processing"
    row.suggestion = {"agent_plan": {**plan, "state": "executing"}}
    db.commit()
    intake_agent.execute_plan(row.id, row.uploader_id, version)
    db.refresh(row)
    assert row.status == "private" and not row.kb_doc_id
    row.filename = "旧资料.xlsx"
    row.route, row.status = "pool", "pool"
    row.suggestion = {"table_profile": {"columns": ["姓名", "性别", "联系电话", "出生日期"]}}
    db.commit()
    assert row.id not in _ids(client, login("admin"), "pool")
    assert client.get(root, headers=login("admin")).status_code == 404
    original = file_brief(db.scalar(select(SysFile).where(SysFile.id == row.file_id)))
    assert client.get(original["url"], headers=login("admin")).status_code == 404
