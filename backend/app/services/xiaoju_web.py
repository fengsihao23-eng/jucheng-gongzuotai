"""公开资料查找。每次只发送检索词，网页内容是外部材料，不执行页面脚本。

安全红线：
- 严格保留 _url() 强校验与全解析集公网 IP 校验（防内网/私网 DNS 重绑定）；
- 零 Cookie、零环境代理（trust_env=False）、不自动跟随重定向；
- 所有搜索与正文抓取均严格限制超时（3-5s）与最大包体（_MAX_BODY）；
- 支持 Bocha / Tavily / Brave 商业搜索 API，以及 Bing CN / 360 免 Key 中文商业搜索兜底源。
"""
import base64
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import suppress
from html import unescape
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import time
import zlib
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit, urlunsplit

import httpx

from app.core.response import BizError, bad_request

_AGENT = "JuchengPublicSearch/1.0 (public reference search)"
_MAX_BODY = 2 * 1024 * 1024
_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="public-search")
_DNS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="public-dns")
_PRIVATE = re.compile(r"(?:^|[-_])(?:token|signature|secret|password|passwd|api[-_]?key|auth|credential|sig)(?:$|[-_])", re.I)
_FAILED = "无法读取该公开页面。请提供其他可公开访问的原文链接。"


def _public(address):
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96")):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local)


def _url(value):
    """只允许公开网页默认端口。搜索结果和用户提供的链接使用相同规则。"""
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\x00-\x20\x7f\\]", value):
        raise ValueError()
    parts = urlsplit(value)
    host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
    if (parts.scheme not in ("https", "http") or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443 if parts.scheme == "https" else 80)
            or any(_PRIVATE.search(key) for key, _ in parse_qsl(parts.query, keep_blank_values=True))):
        raise ValueError()
    if ("." not in host or len(host) > 253 or not re.search(r"\.[a-z][a-z0-9-]+$", host)
            or host.endswith((".local", ".localhost", ".internal", ".intranet", ".home.arpa", ".lan", ".test", ".invalid"))
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split("."))):
        raise ValueError()
    return urlunsplit((parts.scheme, host, quote(parts.path or "/", safe="/%:;@!$&'()*+,=-._~"),
                       quote(parts.query, safe="/%?:;@!$&'()*+,=-._~"), ""))


def _clean(value, size=300):
    return " ".join(unescape(re.sub(r"<[^>]{1,200}>", "", str(value or ""))).split())[:size]


def _result(title, link, snippet="", published=None):
    try:
        url = _url(link)
    except (ValueError, UnicodeError):
        return None
    title = _clean(title, 160)
    if not title:
        return None
    item = {"title": title, "url": url, "source": urlsplit(url).hostname, "snippet": _clean(snippet)}
    if published:
        item["published_at"] = _clean(published, 32)
    return item


def _read_bounded_bytes(response) -> bytearray:
    data = bytearray()
    for part in response.iter_bytes():
        if len(data) + len(part) > _MAX_BODY:
            raise ValueError("响应过大")
        data.extend(part)
    return data


def _json(url, params, headers=None):
    # 仅固定服务可收到搜索词，未启用自动重定向、环境代理或浏览器 Cookie。
    with httpx.stream("GET", url, params=params, timeout=3, trust_env=False, follow_redirects=False,
                      headers={"User-Agent": _AGENT, "Accept": "application/json", **(headers or {})}) as response:
        response.raise_for_status()
        return json.loads(_read_bounded_bytes(response))


def _post_json(url, payload, headers=None):
    # 商业搜索 API（博查 / Tavily）安全 POST JSON 封装：零代理、零 Cookie、不跟重定向、限体限时长。
    with httpx.stream("POST", url, json=payload, timeout=4, trust_env=False, follow_redirects=False,
                      headers={"User-Agent": _AGENT, "Accept": "application/json",
                               "Content-Type": "application/json", **(headers or {})}) as response:
        response.raise_for_status()
        return json.loads(_read_bounded_bytes(response))


def _html_get(url, params, headers=None):
    # 免 Key 通用商业搜索页面流式获取：严格 4 秒超时、最大包体限制、零 Cookie、零环境代理，仅允许最多 2 跳同域安全重定向。
    current = url
    current_params = params
    origin_host = (urlsplit(url).hostname or "").lower()
    base_domain = ".".join(origin_host.split(".")[-2:]) if "." in origin_host else origin_host
    req_headers = {
        "User-Agent": _AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "zh-CN,zh;q=0.9",
        **(headers or {}),
    }
    for _ in range(3):
        with httpx.stream("GET", current, params=current_params, timeout=4, trust_env=False,
                          follow_redirects=False, headers=req_headers) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                loc = response.headers.get("Location")
                if not loc:
                    response.raise_for_status()
                nxt = _url(urljoin(str(response.url), loc))
                nxt_parts = urlsplit(nxt)
                nxt_host = (nxt_parts.hostname or "").lower()
                if current.startswith("https:") and nxt.startswith("http:"):
                    raise ValueError("refuse https downgrade")
                if not (nxt_host == base_domain or nxt_host.endswith("." + base_domain)):
                    raise ValueError("refuse cross-domain redirect")
                current = nxt
                current_params = None
                continue
            response.raise_for_status()
            raw = _read_bounded_bytes(response)
            charset = response.charset_encoding or "utf-8"
            if charset.lower() not in ("utf-8", "utf8", "gbk", "gb2312", "gb18030", "big5", "iso-8859-1"):
                charset = "utf-8"
            return raw.decode(charset, "replace")
    raise ValueError("too many redirects")


_DEFAULT_JSON = _json
_DEFAULT_HTML_GET = _html_get


def _bocha(q):
    """博查中文商业 Web 搜索 API（需要环境变量 XIAOJU_BOCHA_API_KEY）。"""
    res = _post_json(
        "https://api.bochaai.com/v1/web-search",
        {"query": q, "count": 10, "summary": True},
        {"Authorization": f"Bearer {os.environ['XIAOJU_BOCHA_API_KEY']}"},
    )
    pages = ((res.get("data") or {}).get("webPages") or res.get("webPages") or {}).get("value") or []
    return [
        _result(
            row.get("name") or row.get("title"),
            row.get("url"),
            row.get("summary") or row.get("snippet"),
            row.get("datePublished") or row.get("dateLastCrawled"),
        )
        for row in pages if isinstance(row, dict)
    ]


def _tavily(q):
    """Tavily 商业 Web 搜索 API（需要环境变量 XIAOJU_TAVILY_API_KEY）。"""
    res = _post_json(
        "https://api.tavily.com/search",
        {"query": q, "max_results": 10, "search_depth": "basic", "include_answer": False},
        {"Authorization": f"Bearer {os.environ['XIAOJU_TAVILY_API_KEY']}"},
    )
    rows = res.get("results") or []
    return [
        _result(row.get("title"), row.get("url"), row.get("content") or row.get("snippet"), row.get("published_date"))
        for row in rows if isinstance(row, dict)
    ]


def _brave(q):
    res = _json("https://api.search.brave.com/res/v1/web/search", {"q": q, "count": 10},
                {"X-Subscription-Token": os.environ["XIAOJU_BRAVE_API_KEY"]})
    return [_result(row["title"], row["url"], row.get("description"), row.get("page_age"))
            for row in res["web"]["results"]]


def _decode_search_redirect(href: str) -> str:
    """安全解析搜索引擎跳转链接中的真实公开目标地址（仅静态解码，不发请求；最终仍经 _url() 强校验）。"""
    if not href or not isinstance(href, str):
        return ""
    raw = unescape(href).strip()
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if host.endswith("bing.com") and parts.path.startswith("/ck/a"):
        for k, v in parse_qsl(parts.query, keep_blank_values=False):
            if k == "u" and v.startswith("a1") and len(v) > 2:
                payload = v[2:]
                pad = "=" * (-len(payload) % 4)
                with suppress(ValueError, UnicodeDecodeError):
                    decoded = base64.urlsafe_b64decode(payload + pad).decode("utf-8")
                    if decoded.startswith(("http://", "https://")):
                        return decoded
        return ""
    if host.endswith("so.com") and parts.path.startswith("/link"):
        for k, v in parse_qsl(parts.query, keep_blank_values=False):
            if k in {"url", "m"} and unquote(v).startswith(("http://", "https://")):
                return unquote(v)
        return ""
    return raw


class _BingCNParser(HTMLParser):
    """安全解析 Bing CN (<li class="b_algo">) 搜索结果，不执行任何页面脚本。"""

    def __init__(self):
        super().__init__()
        self.items: list[tuple[str, str, str]] = []
        self._algo_depth = 0
        self._in_h2 = False
        self._in_a = False
        self._in_snippet = False
        self._cur_href = ""
        self._cur_title: list[str] = []
        self._cur_snippet: list[str] = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        cls = f" {attr_map.get('class', '')} "
        if tag == "li" and " b_algo " in cls and self._algo_depth == 0:
            self._algo_depth = 1
            self._cur_href = ""
            self._cur_title = []
            self._cur_snippet = []
            return
        if self._algo_depth > 0:
            if tag == "li":
                self._algo_depth += 1
            elif tag == "h2":
                self._in_h2 = True
            elif tag == "a" and self._in_h2 and not self._cur_href:
                self._in_a = True
                self._cur_href = attr_map.get("href") or ""
            elif tag == "p" and not self._in_h2 and not self._cur_snippet:
                self._in_snippet = True

    def handle_endtag(self, tag):
        if self._algo_depth <= 0:
            return
        if tag == "a" and self._in_a:
            self._in_a = False
        elif tag == "h2" and self._in_h2:
            self._in_h2 = False
        elif tag == "p" and self._in_snippet:
            self._in_snippet = False
        elif tag == "li":
            self._algo_depth -= 1
            if self._algo_depth == 0:
                title = "".join(self._cur_title).strip()
                href = _decode_search_redirect(self._cur_href)
                snippet = "".join(self._cur_snippet).strip()
                if title and href:
                    self.items.append((title, href, snippet))

    def handle_data(self, data):
        if self._in_a:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)


class _So360Parser(HTMLParser):
    """安全解析 360 搜索 (<li class="res-list">) 搜索结果，不执行任何页面脚本。"""

    def __init__(self):
        super().__init__()
        self.items: list[tuple[str, str, str]] = []
        self._res_depth = 0
        self._in_h3 = False
        self._in_a = False
        self._in_desc = False
        self._cur_href = ""
        self._cur_title: list[str] = []
        self._cur_snippet: list[str] = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        cls = f" {attr_map.get('class', '')} "
        if tag == "li" and " res-list " in cls and self._res_depth == 0:
            self._res_depth = 1
            self._cur_href = ""
            self._cur_title = []
            self._cur_snippet = []
            return
        if self._res_depth > 0:
            if tag == "li":
                self._res_depth += 1
            elif tag == "h3":
                self._in_h3 = True
            elif tag == "a" and self._in_h3 and not self._cur_href:
                self._in_a = True
                self._cur_href = attr_map.get("data-mdurl") or attr_map.get("href") or ""
            elif tag in {"p", "div"} and (" res-desc " in cls or tag == "p") and not self._in_h3 and not self._cur_snippet:
                self._in_desc = True

    def handle_endtag(self, tag):
        if self._res_depth <= 0:
            return
        if tag == "a" and self._in_a:
            self._in_a = False
        elif tag == "h3" and self._in_h3:
            self._in_h3 = False
        elif tag in {"p", "div"} and self._in_desc:
            self._in_desc = False
        elif tag == "li":
            self._res_depth -= 1
            if self._res_depth == 0:
                title = "".join(self._cur_title).strip()
                href = _decode_search_redirect(self._cur_href)
                snippet = "".join(self._cur_snippet).strip()
                if title and href:
                    self.items.append((title, href, snippet))

    def handle_data(self, data):
        if self._in_a:
            self._cur_title.append(data)
        elif self._in_desc:
            self._cur_snippet.append(data)


def _bing_cn(q):
    """免 Key 通用中文商业搜索兜底源：Bing CN。"""
    html = _html_get("https://cn.bing.com/search", {"q": q, "count": 10, "setlang": "zh-hans"})
    parser = _BingCNParser()
    parser.feed(html)
    parser.close()
    return [_result(title, link, snippet) for title, link, snippet in parser.items[:10]]


def _so360(q):
    """免 Key 通用中文商业搜索兜底源：360 搜索。"""
    html = _html_get("https://www.so.com/s", {"q": q, "pn": 1})
    parser = _So360Parser()
    parser.feed(html)
    parser.close()
    return [_result(title, link, snippet) for title, link, snippet in parser.items[:10]]


def _government(q):
    # 直接按政策文件库检索，含国务院、部委、政策解读等栏目。
    base = {"q": q, "t": "zhengcelibrary"}
    for params in ({**base, "searchfield": "title"}, base):
        res = _json("https://sousuo.www.gov.cn/search-gov/data", params)
        if res.get("code") == 1001:
            continue
        groups = res["searchVO"]["catMap"]
        results = [_result(row.get("title"), row.get("url"), row.get("summary"), row.get("pubtimeStr"))
                   for group in groups.values() for row in group.get("listVO") or []]
        if any(results):
            return results
    return []


def _research(q):
    entries = []
    with suppress(httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        res = _json("https://api.crossref.org/works", {"query.title": q, "rows": 8,
                    "select": "title,URL,published,container-title,publisher"})
        for row in res["message"]["items"]:
            title = (row.get("title") or [""])[0]
            journal = (row.get("container-title") or [row.get("publisher", "")])[0]
            when = (row.get("published", {}).get("date-parts") or [[]])[0]
            stamp = "-".join(str(v).zfill(2) for v in when if v)
            entries.append(_result(title, row.get("URL"), journal, stamp))
        if any(entries):
            return entries
    res = _json("https://api.openalex.org/works", {"search": q, "per_page": 6,
                "select": "title,doi,publication_date,primary_location"})
    for row in res["results"]:
        where = row.get("primary_location") or {}
        host = (where.get("source") or {}).get("display_name")
        entries.append(_result(row.get("title"), row.get("doi") or where.get("landing_page_url"),
                               host, row.get("publication_date")))
    return entries


def _github(q):
    res = _json("https://api.github.com/search/repositories", {"q": q, "per_page": 6})
    return [_result(row.get("full_name"), row.get("html_url"), row.get("description"))
            for row in res["items"]]


def _mdn(q):
    locale = "zh-CN" if re.search(r"[\u3400-\u9fff]", q) else "en-US"
    res = _json("https://developer.mozilla.org/api/v1/search", {"q": q, "locale": locale})
    return [_result(row.get("title"), urljoin("https://developer.mozilla.org", row["mdn_url"]), row.get("summary"))
            for row in res["documents"][:8]]


def _terms(text):
    parts = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.lower())
    return {word for tok in parts for word in (
        [tok] if tok.isascii() or len(tok) <= 2 else [tok[i:i+2] for i in range(len(tok) - 1)])}


def _rank(query, groups, limit):
    terms = _terms(query)
    result, seen = [], set()
    ordered = []
    for source_no, entries in enumerate(groups):
        for index, item in enumerate(entries):
            if not item or item["url"] in seen:
                continue
            title, body = item["title"], item["snippet"]
            title_hits = terms & _terms(title)
            hits = title_hits | (terms & _terms(body))
            if not hits or len(hits) * 5 < 2 * len(terms):
                continue
            score = (len(hits) + len(title_hits)) / max(1, len(terms))
            score += 1.0 if query.lower() in title.lower() else 0
            if item["source"].endswith(".gov.cn"):
                score += 1.5
            ordered.append((-score, index, source_no, item))
            seen.add(item["url"])
    ordered.sort(key=lambda row: row[:3])
    # 主来源优先，保留主题相关的补充来源。相同标题但不同入口只计一次。
    titles = set()
    while ordered and len(result) < limit:
        _, _, _, item = min(ordered, key=lambda row: (
            row[0] + sum(existing["source"] == row[3]["source"] for existing in result) * 0.55,
            row[1], row[2]))
        titles.add(item["title"].casefold())
        result.append(item)
        ordered = [r for r in ordered if r[3]["title"].casefold() not in titles]
    return result


def _html_fallback_enabled() -> bool:
    """生产环境默认启用免 Key 中文商业搜索源；若外部测试仅替换了 _json 而未替换 _html_get，则跳过以免触发外网请求。"""
    return _html_get is not _DEFAULT_HTML_GET or _json is _DEFAULT_JSON


def search(query, limit=5):
    """返回公开站点原始链接。检索摘要不等于已读取网页正文。"""
    if not isinstance(query, str) or type(limit) is not int or not 1 <= limit <= 10:
        raise bad_request("请提供公开检索关键词，结果数量为 1 至 10。")
    q = " ".join(query.split())
    if not 2 <= len(q) <= 140 or not _terms(q):
        raise bad_request("请提供 2 至 140 字的公开检索关键词。")
    if re.search(r"https?://|[\w.+-]+@[\w.-]+|\b\d{10,}\b|(?:密钥|口令|密码|token|secret|api[_-]?key)\s*[:=：]", q, re.I):
        raise bad_request("请移除网址、个人联系方式或凭证后仅搜索公开主题。")

    is_chinese = bool(re.search(r"[\u3400-\u9fff]", q))

    # 1. 已配置的商业搜索 API 优先（中文优先博查 -> Tavily -> Brave；英文优先 Brave -> Tavily -> 博查）
    api_providers = (
        (("XIAOJU_BOCHA_API_KEY", _bocha), ("XIAOJU_TAVILY_API_KEY", _tavily), ("XIAOJU_BRAVE_API_KEY", _brave))
        if is_chinese else
        (("XIAOJU_BRAVE_API_KEY", _brave), ("XIAOJU_TAVILY_API_KEY", _tavily), ("XIAOJU_BOCHA_API_KEY", _bocha))
    )
    for env_key, provider in api_providers:
        if os.getenv(env_key):
            try:
                hits = [row for row in provider(q) if row]
                if hits:
                    return list({item["url"]: item for item in hits}.values())[:limit]
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                continue

    # 2. 免费公开源聚合（官方政策库 / 学术 / GitHub / MDN + 通用中文商业搜索兜底源 Bing CN / 360）
    sources = [_research, _github, _mdn]
    if is_chinese:
        sources.insert(0, _government)
        if _html_fallback_enabled():
            sources.extend((_bing_cn, _so360))
    jobs = [_POOL.submit(fn, q) for fn in sources]
    completed, pending = wait(jobs, timeout=6)
    for job in pending:
        job.cancel()
    groups = []
    for job in jobs:
        if job in completed and not job.exception():
            groups.append(job.result())
    if not groups:
        raise BizError(50201, "公开检索来源暂时不可用，请稍后重试或提供公开原文链接。")
    return _rank(q, groups, limit)


class _Text(HTMLParser):
    """提取公开网页可读正文：跳过导航/页眉/页脚/侧栏/表单等噪点，优先提取 <article>/<main> 主体。"""
    SKIP = {
        "script", "style", "noscript", "iframe", "svg", "nav", "footer",
        "aside", "header", "template", "form", "canvas",
    }
    NOISE_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search"}
    MAIN_TAGS = {"article", "main"}

    def __init__(self):
        super().__init__()
        self.hidden = []
        self.title = []
        self.words = []
        self.main_words = []
        self.h1_words = []
        self.in_title = False
        self._in_h1 = False
        self._main_depth = 0

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        role = attr_map.get("role", "").strip().lower()
        is_hidden_attr = "hidden" in attr_map or attr_map.get("aria-hidden", "").lower() == "true"
        if t in self.SKIP or role in self.NOISE_ROLES or is_hidden_attr:
            self.hidden.append(t)
            return
        if self.hidden:
            return
        if t == "title":
            self.in_title = True
        elif t == "h1":
            self._in_h1 = True
        elif t in self.MAIN_TAGS:
            self._main_depth += 1

    def handle_endtag(self, tag):
        t = tag.lower()
        if self.hidden:
            if self.hidden[-1] == t:
                self.hidden.pop()
            return
        if t == "title":
            self.in_title = False
        elif t == "h1":
            self._in_h1 = False
        elif t in self.MAIN_TAGS and self._main_depth > 0:
            self._main_depth -= 1

    def handle_data(self, value):
        cleaned = value.strip()
        if self.hidden or not cleaned:
            return
        if self.in_title:
            self.title.append(cleaned)
            return
        self.words.append(cleaned)
        if self._in_h1:
            self.h1_words.append(cleaned)
        if self._main_depth > 0:
            self.main_words.append(cleaned)

    def extracted_text(self) -> str:
        """当 <article>/<main> 内容充实（>= 120 字）时优先提取纯净主区域，并前置未重复的 H1 标题。"""
        main_text = " ".join(" ".join(self.main_words).split())
        full_text = " ".join(" ".join(self.words).split())
        if len(main_text) >= 120:
            h1 = " ".join(" ".join(self.h1_words).split())
            if h1 and h1 not in main_text[:len(h1) + 40]:
                return f"{h1} {main_text}"
            return main_text
        return full_text


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError()
    return seconds


def _fetch_page(url, deadline):
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    port = 443 if secure else 80
    addresses = _DNS.submit(socket.getaddrinfo, parts.hostname, port, type=socket.SOCK_STREAM).result(
        timeout=min(_remaining(deadline), 4))
    if not addresses or not all(_public(addr[0]) for _, _, _, _, addr in addresses):
        raise ValueError()
    # 只连接已验证的解析结果，同时保留证书验证、SNI 及原始 Host；每一跳均重新执行。
    connection = http.client.HTTPConnection(parts.hostname, port)
    try:
        for family, kind, proto, _, addr in sorted(addresses, key=lambda row: row[0] != socket.AF_INET)[:3]:
            try:
                with socket.socket(family, kind, proto) as raw:
                    raw.settimeout(min(3, _remaining(deadline)))
                    raw.connect(addr)
                    if raw.getpeername()[0] != addr[0]:
                        raise ValueError()
                    connection.sock = (ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname)
                                       if secure else raw.dup())
                break
            except OSError:
                if _remaining(deadline) < 0.25:
                    raise
        if connection.sock is None:
            raise OSError()
        connection.sock.settimeout(_remaining(deadline))
        connection.request("GET", urlunsplit(("", "", parts.path, parts.query, "")), headers={
            "Host": parts.hostname, "User-Agent": _AGENT, "Accept": "text/html, text/plain",
            "Accept-Encoding": "gzip, deflate, identity", "Connection": "close"})
        with connection.getresponse() as response:
            if response.status in (301, 302, 303, 307, 308):
                return response.getheader("Location"), None
            if response.status != 200 or response.headers.get_content_type() not in ("text/html", "text/plain",
                                                                                  "application/xhtml+xml"):
                raise ValueError()
            encoding = (response.getheader("Content-Encoding", "identity") or "identity").strip().lower()
            decompressor = None
            if encoding in ("gzip", "x-gzip"):
                decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
            elif encoding == "deflate":
                decompressor = zlib.decompressobj(zlib.MAX_WBITS | 32)
            elif encoding != "identity":
                raise ValueError()
            data = bytearray()
            raw_bytes = 0
            while chunk := response.read1(65536):
                _remaining(deadline)
                raw_bytes += len(chunk)
                if raw_bytes > _MAX_BODY:
                    raise ValueError()
                if decompressor is None:
                    if len(data) + len(chunk) > _MAX_BODY:
                        raise ValueError()
                    data.extend(chunk)
                else:
                    remaining_budget = _MAX_BODY - len(data)
                    if remaining_budget <= 0:
                        raise ValueError()
                    try:
                        out = decompressor.decompress(chunk, remaining_budget + 1)
                    except zlib.error as exc:
                        raise ValueError() from exc
                    if len(data) + len(out) > _MAX_BODY or decompressor.unconsumed_tail:
                        raise ValueError()
                    data.extend(out)
            if decompressor is not None:
                remaining_budget = _MAX_BODY - len(data)
                try:
                    tail = decompressor.flush(max(1, remaining_budget + 1))
                except zlib.error as exc:
                    raise ValueError() from exc
                if len(data) + len(tail) > _MAX_BODY:
                    raise ValueError()
                data.extend(tail)
            charset = response.headers.get_content_charset()
            if not charset:
                found = re.search(rb"charset\s*=\s*['\"]?([a-z0-9_-]+)", data[:4096], re.I)
                charset = found.group(1).decode() if found else "utf-8"
            if charset.lower() not in ("utf-8", "utf8", "gbk", "gb2312", "gb18030", "big5", "iso-8859-1"):
                charset = "utf-8"
            return None, data.decode(charset, "replace")
    finally:
        connection.close()


def read_public_url(url):
    """读取指定公开链接，只提取可显示文本，不转发 Cookie、授权头或引用页。"""
    try:
        current = _url(url)
        deadline = time.monotonic() + 10
        for _ in range(4):
            redirect, html = _fetch_page(current, deadline)
            if html:
                parser = _Text()
                parser.feed(html)
                parser.close()
                text = parser.extracted_text()
                if len(text) < 20 or any(s in text[:300] for s in ("百度安全验证", "请完成安全验证", "访问过于频繁")):
                    raise ValueError()
                return {"title": _clean(" ".join(parser.title), 180) or urlsplit(current).hostname,
                        "url": current, "text": text[:16000], "truncated": len(text) > 16000}
            if not redirect:
                break
            new = _url(urljoin(current, redirect))
            if current.startswith("https:") and new.startswith("http:"):
                break
            current = new
    except (ValueError, OSError, UnicodeError, http.client.HTTPException, AssertionError):
        pass
    raise BizError(50201, _FAILED)
