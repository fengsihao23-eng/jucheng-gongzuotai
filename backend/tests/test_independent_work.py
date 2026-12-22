"""独立办公与知识确认卡在隔离数据库内的回归。"""
import uuid

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.response import BizError
from app.models import KbDocument, SysUser
from app.services import kb_privacy, xiaoju_business as business, xiaoju_work as work
from tests.conftest import data


@pytest.fixture(autouse=True)
def private_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")


def test_research_sends_topic_only(monkeypatch):
    calls = []
    monkeypatch.setattr(work.xiaoju_web, "search", lambda q, limit: calls.append((q, limit)))
    work.research("请整理公开资料，优先核对权威来源，附发布日期和原文链接。\n主题：教育数字化")
    work.research("上网搜索教育数字化，找一份教育部的政策")
    assert calls == [("教育数字化", 5)] * 2
    for q in ("上网查公司内部文件", "检索公开主题：某人 13812345678", "不要联网", "查我的合同", "搜一下人事员工档案信息登记表"):
        with pytest.raises(BizError):
            work.research(q)
    assert len(calls) == 2
    assert work.route("不要联网，写一份推广方案", web=True) == "office"
    assert work.route("上网查找公开资料，主题：人工智能") == "web"
    assert work.route("帮我写入本部门知识库", web=True) == "business"
    assert work.route("查我负责的运营项目并写反馈", files=True) == "business"
    assert work.route("把这两份表格合并去重并导出", files=True) == "office"
    assert work.requested_format("请起草一份可执行方案，列明目标、步骤、时间、预算和风险，整理成 Word。") == "docx"
    assert work.requested_format("帮我做成PPT") == "pptx"
    assert work.requested_format("不用生成 Word，先讨论") is None


def test_entry_card_confirm_once_and_revalidate(db):
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "huangqi"))
    other = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "xiekai"))

    def agent(user=uid):
        return business.BusinessExecutor(user, workflow_id=uuid.uuid4().hex, intent="更新部门知识库", confirm_writes=True)

    title = "交接清单" + uuid.uuid4().hex[:8]
    body = {"title": title, "category": "客服", "content_text": "请断电，再检查电源线。"}
    action = agent().execute("kb.create_entry", {"body": body})["action"]
    assert action["state"] == "pending" and "content_text" in [f["key"] for f in action["fields"]]
    query = select(KbDocument).where(KbDocument.title == title)
    assert not db.scalar(query)
    edited = business.revise(action["id"], uid, 0, {"content_text": "请先断电，再检查电源线并拍照留档。"})
    assert edited["version"] == 1 and not db.scalar(query)
    result = business.confirm(action["id"], uid, version=1)["result"]
    assert result["ok"] and business.confirm(action["id"], uid, version=1)["reused"]
    doc = db.scalars(query).one()
    try:
        assert doc.content_text == "请先断电，再检查电源线并拍照留档。"
        assert doc.visible_depts == ["KF"]
        read = agent().execute("kb.doc", {"path": {"doc_id": str(doc.id)}})
        with pytest.raises(BizError):
            agent(other).execute("kb.doc", {"path": {"doc_id": str(doc.id)}})
        with pytest.raises(BizError):
            agent(other).execute("kb.create_entry", {"body": {**body, "department_code": "KF"}})
        request = {"path": {"doc_id": doc.id}, "body": {**body, "expected_revision": read["data"]["revision"]}}
        pending = agent().execute("kb.edit_entry", request)["action"]
        assert db.scalar(query).content_text.endswith("留档。")
        assert business.confirm(pending["id"], uid)["result"]["ok"]
        db.refresh(doc)
        assert doc.content_text == body["content_text"]
        with pytest.raises(BizError):
            agent().execute("kb.edit_entry", request)
        doc.visible_depts = ["CP"]
        db.commit()
        with pytest.raises(BizError):
            business.read_result(read["result_id"], uid)
    finally:
        db.delete(doc)
        db.commit()


def test_personnel_data_does_not_enter_shared_knowledge(client, login, monkeypatch):
    from app.integration import llm
    h = login("huangqi")
    monkeypatch.setattr(llm, "complete", lambda *a, **k: pytest.fail("禁止传给模型"))
    for value in ("信息登记表.xlsx", "在职人员信息登记表", "姓名,电话,入职日期,工号", "人事员工档案"):
        assert kb_privacy.sensitive(value)
    assert not kb_privacy.sensitive("设备信息登记表.xlsx", "校园设备巡检与交接")
    for path in ("kb/entries", "kb/organize"):
        res = client.post("/api/v1/" + path, json={"title": "档案", "category": "客服",
                          "content_text": "姓名,联系电话,身份证号码,入职日期"}, headers=h)
        assert res.status_code == 400 and "no-store" in res.headers["cache-control"]
    for path in ("kb/suggest", "kb/docs"):
        assert client.post("/api/v1/" + path, files={"file": ("信息登记表.xlsx", b"test")}, headers=h).status_code == 400
    assert "no-store" in client.get("/api/v1/kb/meta", headers=h).headers["cache-control"]
