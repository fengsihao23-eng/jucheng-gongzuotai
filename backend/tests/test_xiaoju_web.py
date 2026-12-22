"""公开检索只发送主题，来源地址及可读正文都必须通过验证。"""
import socket
import ssl
from email.message import Message
from types import SimpleNamespace

import httpx
import pytest

from app.core.response import BizError
from app.services import xiaoju_web as web


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("XIAOJU_BRAVE_API_KEY", raising=False)

    def deny(*args, **kwargs):
        pytest.fail("单元测试不应访问外部网络")

    monkeypatch.setattr(web, "_json", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)


def test_search_official_links_and_no_duplicate_result(monkeypatch):
    providers = []
    source = {"title": "关于推进<em>数字化</em>教育的意见",
              "url": "https://www.gov.cn/education?report=1", "summary": "<p>学校</p>使用数字化平台&amp;工具",
              "pubtimeStr": "2026.01.02"}

    def respond(url, params):
        providers.append(url)
        if "gov.cn" in url:
            assert params["q"] == "数字化教育"
            return {"code": 200, "searchVO": {"catMap": {
                "gongwen": {"listVO": [source]}, "bumenfile": {"listVO": [
                    source, {**source, "url": "javascript:void(0)"},
                    {"title": "关于区域贸易发展的意见", "url": "https://www.gov.cn/trade"}]}}}}
        if "crossref" in url:
            return {"message": {"items": [{"title": ["数字化教育研究"], "URL": "https://doi.org/10.1/article",
                                           "published": {"date-parts": [[2024, 3, 12]]}}]}}
        if "github" in url:
            raise httpx.ReadTimeout("test")
        return {"documents": [{"title": "数字签名", "mdn_url": "/zh-CN/docs/sign"}]}

    monkeypatch.setattr(web, "_json", respond)
    rows = web.search("  数字化教育 ")
    assert len(providers) == 4
    assert [row["source"] for row in rows] == ["www.gov.cn", "doi.org"]
    assert rows[0]["url"] == source["url"] and rows[0]["title"] == "关于推进数字化教育的意见"
    assert rows[0]["snippet"] == "学校使用数字化平台&工具" and rows[0]["published_at"] == "2026.01.02"
    assert rows[1]["published_at"] == "2024-03-12"


def test_search_public_web_provider_is_preferred_and_receives_only_query(monkeypatch):
    monkeypatch.setenv("XIAOJU_BRAVE_API_KEY", "fake-key")
    received = []

    def fetch(url, params, headers=None):
        assert "fake-key" not in url and "fake-key" not in str(params)
        received.append((url, params, headers))
        return {"web": {"results": [{"title": "Technical report", "url": "https://example.com/article",
                                      "description": "New update"}, {"title": "second", "url": "https://example.com/b"}]}}

    monkeypatch.setattr(web, "_json", fetch)
    result = web.search("WebRTC status", 1)
    assert len(result) == 1 and result[0]["source"] == "example.com"
    assert len(received) == 1 and received[0][1]["q"] == "WebRTC status"
    assert received[0][2] == {"X-Subscription-Token": "fake-key"}
    assert "fake-key" not in str(result)


def test_research_and_docs_fallback_when_one_source_is_unavailable(monkeypatch):
    def respond(url, params):
        if "openalex.org" in url:
            return {"results": [{"title": "How WebRTC works", "publication_date": "2024-03-04",
                                 "primary_location": {"landing_page_url": "https://example.com/report"}}]}
        if "github.com" in url:
            return {"items": [{"html_url": "https://github.com/test/browser", "full_name": "test/browser",
                               "description": "WebRTC sample"}]}
        if "mozilla.org" in url:
            return {"documents": [{"title": "WebRTC", "mdn_url": "/en-US/docs/WebRTC"}]}
        raise httpx.ReadTimeout("test")

    monkeypatch.setattr(web, "_json", respond)
    assert {v["source"] for v in web.search("WebRTC")} == {"example.com", "github.com", "developer.mozilla.org"}


def test_unavailable_is_distinct_from_no_results(monkeypatch):
    def down(*_):
        raise httpx.ReadTimeout("test")
    monkeypatch.setattr(web, "_json", down)
    with pytest.raises(BizError) as error:
        web.search("查不到的公开信息")
    assert error.value.http_status == 502
    monkeypatch.setattr(web, "_government", lambda _: [])
    assert web.search("查不到的公开信息") == []


@pytest.mark.parametrize("query", ["", None, "word " * 100, "财务 data@example.com", "访问 https://example.com",
                                   "密钥：test"])
def test_reject_bad_query_before_network(query):
    with pytest.raises(BizError) as error:
        web.search(query)
    assert error.value.http_status == 400


@pytest.mark.parametrize("url", ["file:///tmp/a", "ftp://example.com/a", "https://user:secret@example.com",
                                 "https://localhost/foo", "https://example.com:8765/", "http://127.0.0.1/",
                                 "http://[::1]/", "https://example.com/?access_token=secret"])
def test_public_url_format(url):
    with pytest.raises(BizError):
        web.read_public_url(url)


@pytest.mark.parametrize("address", ["::1", "10.0.0.1", "169.254.169.254", "127.0.0.1", "::ffff:127.0.0.1"])
def test_require_entire_address_set_to_be_public(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))])
    monkeypatch.setattr(socket, "socket", lambda *a: pytest.fail("不允许连接内网"))
    with pytest.raises(BizError):
        web.read_public_url("https://public.example.com/x")


def test_read_redirect_and_extract_text_without_scripts(monkeypatch):
    visited = []

    def read(url, deadline):
        visited.append(url)
        if len(visited) == 1:
            return "/final", None
        return None, """<html><head><title>数字教育标准</title><style>not in answer</style></head>
          <body><nav>网站导航</nav><script>bad()</script><h1>标准的解读</h1><p>有价值的正文</p>
          <article>面向各个阶段的数字化教育测评。</article></body></html>"""

    monkeypatch.setattr(web, "_fetch_page", read)
    data = web.read_public_url("https://example.com/start")
    assert visited == ["https://example.com/start", "https://example.com/final"]
    assert data["title"] == "数字教育标准" and data["url"] == visited[-1]
    assert "正文" in data["text"] and "bad()" not in data["text"] and "导航" not in data["text"]


@pytest.mark.parametrize("next_url", ["http://example.com/b", "https://localhost/", "https://0.0.0.0/"])
def test_refuse_invalid_redirect(monkeypatch, next_url):
    visited = []
    def read(url, deadline):
        visited.append(url)
        return next_url, None
    monkeypatch.setattr(web, "_fetch_page", read)
    with pytest.raises(BizError):
        web.read_public_url("https://example.com/a")
    assert len(visited) == 1


def test_safe_socket_dns_pinned_correct_host_and_size_limit(monkeypatch):
    calls = []
    ip = "93.184.216.34"
    def addresses(*a, **kw):
        calls.append("dns")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]

    class MockSocket:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def settimeout(self, value):
            assert value > 0
        def connect(self, target):
            assert target == (ip, 443)
            calls.append("connect")
        def getpeername(self):
            return ip, 443
        def wrap_socket(self, sock, server_hostname):
            assert server_hostname == "example.com"
            return sock

    class Response:
        status = 200
        headers = Message()
        headers["Content-Type"] = "text/html; charset=utf-8"
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def getheader(self, name, default):
            return default
        def read1(self, count):
            return b"x" * (web._MAX_BODY + 1)

    def request(method, target, headers):
        assert target == "/article" and method == "GET" and headers["Host"] == "example.com"
        assert not {"cookie", "authorization", "referer"} & {k.lower() for k in headers}
        calls.append("request")

    monkeypatch.setattr(socket, "getaddrinfo", addresses)
    monkeypatch.setattr(socket, "socket", lambda *a: MockSocket())
    monkeypatch.setattr(ssl, "create_default_context", MockSocket)
    monkeypatch.setattr(web.http.client, "HTTPConnection", lambda *a: SimpleNamespace(
        request=request, getresponse=Response, close=lambda: None))
    with pytest.raises(BizError):
        web.read_public_url("https://example.com/article")
    assert calls == ["dns", "connect", "request"]
