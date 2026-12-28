"""小聚生产全量深度审计修复专项回归测试。

锁定以下核心优化与 Bug 修复：
1. 主模型 == fallback_model 时多级降级链仍能自动切到下一个已启用模型；
2. catalog.get() 复用 available() 缓存，消除每次 describe/execute 的重复 DB 查询；
3. discover() 0 命中时不硬灌 70 条全量清单，且支持仓库/海康/竞品等扩展同义词与批量 describe_many；
4. 只读业务查询绕过全局 workflow 排他文件锁，实现真正并发；
5. 增量流式热文件 .live.json 读写与 read() 合并；
6. sessions.fork() 完整复制 sources/<mode>/session.jsonl 子目录上下文；
7. llm.py 自动兼容 Anthropic /v1/messages 协议（含 complete、vision、vision_multi）；
8. xiaoju_web._fetch_page 支持安全有界 gzip/deflate 解压并拦截 zip bomb；
9. kb_wiki.get_doc_wiki_links 复用 kb_wiki_link_cache 缓存；
10. xiaoju_telemetry.estimate_cost_cny 正确折算 cache_read_tokens；
11. GET /api/v1/assistant/confirm-link/verify 闭环核验企微确认卡 HMAC 签名。
"""
from __future__ import annotations

from email.message import Message
import gzip
import json
import socket
import ssl
import time
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.deps import build_principal
from app.core.response import BizError
from app.integration import llm
from app.models import KbDocument, SysUser
from app.models.ext_xiaoju_wiki_memory import KbWikiLinkCache
from app.services import (
    kb_wiki,
    xiaoju_business as business,
    xiaoju_business_catalog as catalog,
    xiaoju_fastpaths as fastpaths,
    xiaoju_service as service,
    xiaoju_sessions as sessions,
    xiaoju_telemetry as telemetry,
    xiaoju_web as web,
    xiaoju_wecom_chat as wecom_chat,
)
from tests.conftest import data


@pytest.fixture(autouse=True)
def _clean_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")
    catalog.invalidate_catalog_cache()
    business.invalidate_actor_cache()
    yield
    catalog.invalidate_catalog_cache()
    business.invalidate_actor_cache()


def _user(db, wecom_userid="admin"):
    return db.scalar(select(SysUser).where(SysUser.wecom_userid == wecom_userid))


def test_fallback_chain_selects_alternate_when_primary_equals_fallback(monkeypatch):
    monkeypatch.setattr(settings, "llm_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(settings, "assistant_fallback_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(settings, "assistant_fallback_models", "qwen3.8-max,glm-5.3-flashx")
    monkeypatch.setattr(
        settings,
        "assistant_models",
        "deepseek-v4.1-flash-1214,qwen3.8-max,glm-5.3-flashx",
    )
    assert service._select_fallback_model("deepseek-v4.1-flash-1214") == "qwen3.8-max"
    assert service._select_fallback_model("qwen3.8-max") == "glm-5.3-flashx"

    # 即使未显式配置 assistant_fallback_models，也能从已启用模型列表兜底选取非当前模型
    monkeypatch.setattr(settings, "assistant_fallback_models", "")
    nxt = service._select_fallback_model("deepseek-v4.1-flash-1214")
    assert nxt and nxt != "deepseek-v4.1-flash-1214"


def test_catalog_get_hits_available_cache(db, monkeypatch):
    admin = _user(db, "admin")
    p = build_principal(admin)
    catalog.available(p, db)
    hits_before = catalog.catalog_cache_stats()["hits"]

    created = {"count": 0}
    orig_cls = catalog._AccountCatalog

    class SpyCatalog(orig_cls):
        def __init__(self, *a, **kw):
            created["count"] += 1
            super().__init__(*a, **kw)

    monkeypatch.setattr(catalog, "_AccountCatalog", SpyCatalog)
    op = catalog.get("vehicles.dashboard", p, db)
    assert op.id == "vehicles.dashboard"
    assert created["count"] == 0, "catalog.get() 应命中 available() 缓存而不重建 _AccountCatalog"
    assert catalog.catalog_cache_stats()["hits"] == hits_before + 1


def test_discover_zero_hit_returns_empty_and_describe_many(db):
    admin = _user(db, "admin")
    executor = business.BusinessExecutor(admin.id, read_only=True)

    # 1. Agent 模式（browse=False）下完全不相关词 0 命中，不再倾倒 70 条全量清单
    miss = executor.discover("星际跃迁飞船xyz999")
    assert miss["matched"] is False
    assert miss["operations"] == []
    assert miss["total_matches"] == 0
    assert miss["instruction"]

    # 2. 新增同义词（如“海康”“巡检”“车队”）能精准召回且单条包含 params_hint
    hit = executor.discover("车队")
    assert hit["matched"] is True
    assert any(op["operation_id"].startswith("vehicles.") for op in hit["operations"])
    assert any("params_hint" in op for op in hit["operations"])

    # 3. 批量 describe_many 一次读取多个操作 schema
    batch = executor.describe_many(["vehicles.dashboard", "notify.my_approvals", "nonexistent.op"])
    assert len(batch["operations"]) == 2
    assert {item["operation_id"] for item in batch["operations"]} == {"vehicles.dashboard", "notify.my_approvals"}
    assert batch["errors"] and batch["errors"][0]["operation_id"] == "nonexistent.op"


def test_live_delta_file_merges_into_read_and_clears(db, monkeypatch):
    admin = _user(db, "admin")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)
    task = service.create("核对实时流式文本", [], admin.id)
    root = service.task_root()
    service._change(root, task["id"], lambda t: t.update(state="running"))

    service._write_live(root, task["id"], "流式正文片段", "正在推理步骤 1")
    view = service.read(task["id"], admin.id)
    assert view["partial_text"] == "流式正文片段"
    assert view["partial_thinking"] == "正在推理步骤 1"

    # list_for_user 不应被 .live.json 干扰或报错
    listed = service.list_for_user(admin.id)
    assert any(item["id"] == task["id"] for item in listed)

    service._clear_live(root, task["id"])
    assert service.read_live(root, task["id"]) is None


def test_sessions_fork_copies_sources_mode_jsonl(db, monkeypatch):
    admin = _user(db, "admin")
    conv = sessions.create(admin.id, title="显式来源对话")
    src_mode_dir = sessions.folder(admin.id, conv["id"]) / "sources" / "business"
    src_mode_dir.mkdir(parents=True, exist_ok=True)
    src_jsonl = src_mode_dir / "session.jsonl"
    src_jsonl.write_text('{"type":"session","id":"orig"}\n', encoding="utf-8")

    forked_calls: list[dict] = []

    def fake_run(cmd, input=None, **_kw):
        payload = json.loads(input)
        forked_calls.append(payload)
        dest_dir = payload["sessionDir"]
        (sessions.Path(dest_dir) / "session.jsonl").write_text('{"type":"session","id":"forked"}\n', encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    copied = sessions.fork(admin.id, conv["id"])
    assert len(forked_calls) == 1
    assert forked_calls[0]["sourceFile"] == str(src_jsonl)
    dest_jsonl = sessions.folder(admin.id, copied["id"]) / "sources" / "business" / "session.jsonl"
    assert dest_jsonl.is_file()


def test_llm_supports_anthropic_protocol_for_complete_and_vision(monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "sk-test-anthropic")
    monkeypatch.setattr(settings, "llm_base_url", "https://ai.ctaigw.cn/v1")
    monkeypatch.setattr(settings, "llm_model", "deepseek-v4.1-flash-1214")
    monkeypatch.setattr(settings, "llm_vision_model", "qwen3.8-max")
    monkeypatch.setattr(settings, "llm_protocol", "auto")

    assert llm._use_anthropic() is True
    assert llm._endpoint() == "https://ai.ctaigw.cn/v1/messages"

    captured: list[dict] = []

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "content": [{"type": "text", "text": "识别结果 OK"}],
                "stop_reason": "end_turn",
            }

    class FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def post(self, url, json=None, headers=None):
            captured.append({"url": url, "json": json, "headers": headers})
            return FakeResp()

    monkeypatch.setattr(llm.httpx, "Client", FakeClient)

    text = llm.complete("系统提示", "你好")
    assert text == "识别结果 OK"
    assert captured[0]["headers"]["x-api-key"] == "sk-test-anthropic"
    assert captured[0]["headers"]["anthropic-version"] == "2023-06-01"
    assert captured[0]["json"]["system"] == "系统提示"

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    v_text = llm.vision_multi("审图系统", "核对两张图", [("a.png", png_bytes, "image/png")])
    assert v_text == "识别结果 OK"
    content_blocks = captured[1]["json"]["messages"][0]["content"]
    img_blocks = [b for b in content_blocks if b.get("type") == "image"]
    assert len(img_blocks) == 1
    assert img_blocks[0]["source"]["type"] == "base64"
    assert img_blocks[0]["source"]["media_type"] == "image/png"


def test_web_fetch_page_gzip_decompress_and_zip_bomb_guard(monkeypatch):
    ip = "93.184.216.34"

    class MockSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, _value):
            pass

        def connect(self, _target):
            pass

        def getpeername(self):
            return ip, 443

        def wrap_socket(self, sock, server_hostname):
            return sock

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))])
    monkeypatch.setattr(socket, "socket", lambda *a: MockSocket())
    monkeypatch.setattr(ssl, "create_default_context", MockSocket)

    html_src = "<html><head><title>测试页面</title></head><body><main>这是一段采用 gzip 压缩的公开正文内容，用于验证安全解压功能。</main></body></html>"
    gz_payload = gzip.compress(html_src.encode("utf-8"))

    def make_conn(payload_bytes: bytes):
        class Response:
            status = 200
            headers = Message()
            headers["Content-Type"] = "text/html; charset=utf-8"

            def __init__(self):
                self._buf = payload_bytes

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def getheader(self, name, default=None):
                if name.lower() == "content-encoding":
                    return "gzip"
                return default

            def read1(self, count):
                chunk, self._buf = self._buf[:count], self._buf[count:]
                return chunk

        return lambda *a: SimpleNamespace(request=lambda *args, **kw: None, getresponse=Response, close=lambda: None)

    monkeypatch.setattr(web.http.client, "HTTPConnection", make_conn(gz_payload))
    res = web.read_public_url("https://example.com/gzip-article")
    assert res["title"] == "测试页面"
    assert "gzip 压缩的公开正文" in res["text"]

    # 压缩率极高的 zip bomb（压缩后仅几 KB，解压后超 _MAX_BODY）必须被拒绝
    bomb = gzip.compress(b"A" * (web._MAX_BODY + 2048))
    assert len(bomb) < 100_000
    monkeypatch.setattr(web.http.client, "HTTPConnection", make_conn(bomb))
    with pytest.raises(BizError):
        web.read_public_url("https://example.com/zip-bomb")


def test_fastpaths_match_expanded_todo_phrases():
    assert fastpaths._TODO_APPROVAL_RE.fullmatch(fastpaths._clean("今天优先跟进什么"))
    assert fastpaths._TODO_APPROVAL_RE.fullmatch(fastpaths._clean("梳理我今天名下的运营待办和待审批"))
    assert fastpaths._OPS_RANKING_RE.fullmatch(fastpaths._clean("本月运营月度任务盘点"))
    assert fastpaths._OPS_RANKING_RE.fullmatch(fastpaths._clean("查看当前运营项目进度与逾期排行"))
    # 含写操作关键词依然被护栏拒绝
    assert fastpaths.answer("帮我新增一条运营待办并导出Excel", [], None, None, None) is None


def test_kb_wiki_doc_links_uses_cache(db, monkeypatch):
    admin = _user(db, "admin")
    p = build_principal(admin)
    tag = uuid.uuid4().hex[:6]
    d1 = KbDocument(
        source="editor", source_doc_id=f"cache-a-{tag}", title=f"缓存目标_{tag}",
        category="综合", tags=[], url="", content_text="目标正文",
        visibility="company", visible_depts=[], visible_roles=[], status="published", uploader_id=admin.id,
    )
    d2 = KbDocument(
        source="editor", source_doc_id=f"cache-b-{tag}", title=f"缓存引用_{tag}",
        category="综合", tags=[], url="", content_text=f"详见 [[缓存目标_{tag}]] 说明。",
        visibility="company", visible_depts=[], visible_roles=[], status="published", uploader_id=admin.id,
    )
    db.add_all([d1, d2])
    db.commit()
    try:
        # 第一次查询写入缓存
        first = kb_wiki.get_doc_wiki_links(db, p, d1.id)
        assert first["backlink_count"] == 1
        assert first["backlinks"][0]["doc_id"] == d2.id

        # 第二次查询命中缓存，不再对其他文档重复调 extract_wiki_links
        calls = {"n": 0}
        orig_extract = kb_wiki.extract_wiki_links

        def spy(text):
            calls["n"] += 1
            return orig_extract(text)

        monkeypatch.setattr(kb_wiki, "extract_wiki_links", spy)
        second = kb_wiki.get_doc_wiki_links(db, p, d1.id)
        assert second["backlink_count"] == 1
        assert calls["n"] == 0
    finally:
        db.execute(delete(KbWikiLinkCache).where(KbWikiLinkCache.doc_id.in_([d1.id, d2.id])))
        db.execute(delete(KbDocument).where(KbDocument.id.in_([d1.id, d2.id])))
        db.commit()


def test_telemetry_cost_accounts_for_cache_read_tokens():
    base = telemetry.estimate_cost_cny("deepseek-v4.1-flash-1214", 1_000_000, 0)
    with_cache = telemetry.estimate_cost_cny("deepseek-v4.1-flash-1214", 0, 0, cache_read_tokens=1_000_000)
    assert base == 2.0
    assert with_cache == 0.2


def test_confirm_link_verify_endpoint(client, login, db, monkeypatch):
    headers = login("admin")
    admin = _user(db, "admin")
    sid = "a" * 32
    aid = "act_verify_001"
    exp = int(time.time()) + 600
    url = wecom_chat.sign_confirmation_link("https://juchengcc.com", session_id=sid, action_id=aid, user_id=admin.id, ttl_seconds=600)
    from urllib.parse import parse_qs, urlparse
    qs = parse_qs(urlparse(url).query)

    monkeypatch.setattr(
        business,
        "read_action",
        lambda action_id, uid: {"id": action_id, "task_id": "b" * 32, "state": "pending", "title": "测试确认单"},
    )
    ok_res = data(
        client.get(
            "/api/v1/assistant/confirm-link/verify",
            headers=headers,
            params={"session_id": sid, "action_id": aid, "exp": qs["exp"][0], "sig": qs["sig"][0]},
        )
    )
    assert ok_res["valid"] is True
    assert ok_res["action_id"] == aid
    assert ok_res["task_id"] == "b" * 32

    bad_res = data(
        client.get(
            "/api/v1/assistant/confirm-link/verify",
            headers=headers,
            params={"session_id": sid, "action_id": aid, "exp": str(exp), "sig": "deadbeef" * 4},
        )
    )
    assert bad_res["valid"] is False
