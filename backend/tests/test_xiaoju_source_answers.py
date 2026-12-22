"""核对文件和工作簿来源时按页面权限只读，不能把文本追问当成业务确认。"""
from io import BytesIO

import pytest
from PIL import Image

from app.core.config import settings
from app.core.timeutil import utcnow
from app.services import xiaoju_business_state as state
from app.services.xiaoju_source_answers import answer
from app.services.xiaoju_tools import XiaoJuTools
from tests.conftest import data
from tests.test_business_workbook import BASE, source_only, market_source  # noqa: F401
from tests.test_contract_workbook import older
from tests.test_technical_engineer_orders import _headers
from tests.test_xiaoju_catalog_access import principal


FILE_QUESTION = "能把文档里面的这份数据核对并导入吗"
LEDGER = "2、已签合同台账（维护人甲）"
MARKET = "把市场商机的那块数据接进来，不要错，保证链路通"
STAGE = "按此导入 + 阶段选 X"
COLLECTION = "你好，当月回款的数据源在那里更改"


@pytest.fixture(autouse=True)
def storage(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "data/files")


def ask(p, text, prior=(), files=None):
    tools = XiaoJuTools(p.id, intent=text)
    history = []
    for prompt in prior:
        history.extend([{"role": "user", "content": prompt}, {"role": "assistant", "content": "之前错误地列了 99 条"}])
    response = answer(text, history, p, tools, files)
    assert not tools.business.actions and all(r["ok"] and not r["changed"] for r in tools.business.results)
    return response, tools.business.results


def test_import_request_receives_real_image_dimensions_and_no_import(db):
    p = principal(db, "imports")
    other = principal(db, "imports")
    db.commit()
    buf = BytesIO()
    Image.new("RGB", (71, 132)).save(buf, format="PNG")
    item = state.upload(p.id, "源数据.png", buf.getvalue())
    (status, message), receipts = ask(p, FILE_QUESTION, files=[item["id"]])
    assert [r["operation_id"] for r in receipts] == ["attachments.preview"]
    assert status == "waiting_input" and "PNG" in message and "71 × 132" in message
    assert "未识别" in message and "未导入" in message
    (status, message), receipts = ask(other, FILE_QUESTION, files=[item["id"]])
    assert status == "waiting_input" and "71" not in message and not receipts
    csv = state.upload(p.id, "原表.csv", b"x,y\n3,4")
    assert ask(p, FILE_QUESTION, files=[csv["id"]])[0] is None


def test_collection_source_actions_are_shown_only_to_authorized_manager(db, source_only, client):
    workbook, admin = source_only
    workbook.sheets = [*workbook.sheets, older()]
    workbook.checked_at = workbook.synced_at = utcnow()
    reader = principal(db, "collections")
    db.commit()
    for p in [reader, admin]:
        page = data(client.get(BASE + "/collections", params={"basis": "current"}, headers=_headers(p.user)))
        text, receipts = ask(p, COLLECTION)
        assert [r["operation_id"] for r in receipts] == ["business_workbook.page"]
        assert "当月回款" in text and "回款进度" in text and "不能直接切换" in text
        assert ("检查表格更新" in text) == (p.is_admin and page["source"]["can_sync"])
        assert ("打开企微原表" in text) == (p.is_admin and page["source"]["can_sync"])
        assert "https" not in text
        if not p.is_admin:
            assert workbook.config["title"] not in text and "原表维护人" in text


def test_title_alone_cannot_claim_identity_or_trigger_import(db, source_only):
    workbook, p = source_only
    workbook.checked_at = workbook.synced_at = utcnow()
    db.commit()
    reply, receipts = ask(p, LEDGER, [FILE_QUESTION])
    assert "仅凭提供的文档名无法验证" in reply and "未重复导入" in reply
    assert [r["operation_id"] for r in receipts] == ["business_workbook.page"]


@pytest.mark.parametrize("request_index", [0, 1, 2])
def test_market_source_is_read_from_current_page_including_followups(request_index, db, source_only, market_source, client):
    workbook, admin = source_only
    workbook.checked_at = workbook.synced_at = utcnow()
    reader = principal(db, "opportunities")
    db.commit()
    prompts = [MARKET, STAGE, "留空"]
    for p in [reader, admin]:
        page = data(client.get(BASE + "/opportunities", params={"size": 1}, headers=_headers(p.user)))
        reply, receipts = ask(p, prompts[request_index], prompts[:request_index])
        assert [r["operation_id"] for r in receipts] == ["business_workbook.page"]
        assert page["sheet"]["name"] in reply and "未另行导入" in reply
        if request_index:
            assert "未填写阶段或清空字段" in reply
        if p is admin:
            assert page["total"] == 3 and f"**{page['total']} 条**" in reply
        else:
            assert page["total"] == 0 and "本人负责" in reply and "暂无匹配记录" in reply
            assert workbook.config["title"] not in reply and "原表联系人" not in reply


def test_unavailable_sources_never_claim_success(db, source_only):
    workbook, admin = source_only
    restricted = principal(db, "imports")
    db.commit()
    text, receipts = ask(restricted, MARKET)
    assert not receipts and not any(key in text for key in [workbook.config["title"], workbook.config["url"]])
    text, _ = ask(admin, MARKET)
    assert "未能核实市场商机子表" in text and "需核对" in text
    workbook.last_error = "仅限管理者的内部错误"
    workbook.authorization_required = True
    db.commit()
    text, _ = ask(admin, MARKET)
    assert "授权待更新" in text and workbook.last_error not in text


@pytest.mark.parametrize("message", ["留空", STAGE, "帮我做本月营收和回款分析", "请把商机导出成 PDF", "同步商机后发送给客户", "帮我登记一笔新到账"])
def test_other_questions_are_not_intercepted(message):
    assert answer(message, [], None, None) is None


def test_worker_keeps_authorized_source_context_without_reimport(monkeypatch, db, source_only, market_source, client):
    from app.services import xiaoju_service as service
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda fn, *args: fn(*args))
    _, p = source_only
    stream = BytesIO()
    Image.new("RGB", (28, 41)).save(stream, format="PNG")
    item = state.upload(p.id, "待核文件.png", stream.getvalue())
    sid = None
    cases = [(FILE_QUESTION, "28 × 41"), (LEDGER, "未重复导入"), (MARKET, "**3 条**"),
             (STAGE, "未填写阶段"), ("留空", "未填写阶段")]
    for i, (message, expected) in enumerate(cases):
        task = service.create(message, [], p.id, attachment_ids=[item["id"]] if not i else [], session_id=sid)
        sid = task["session_id"]
        result = service.read(task["id"], p.id)
        assert result["state"] == ("waiting_input" if not i else "succeeded")
        assert expected in result["message"] and len(result["business_results"]) == 1
        assert not result.get("business_actions")
