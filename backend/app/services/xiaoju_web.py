"""公开资料查找。每次只发送检索词，网页内容是外部材料，不执行页面脚本。"""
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
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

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


def _json(url, params, headers=None):
    # 仅固定服务可收到搜索词，未启用自动重定向、环境代理或浏览器 Cookie。
    with httpx.stream("GET", url, params=params, timeout=3, trust_env=False, follow_redirects=False,
                      headers={"User-Agent": _AGENT, "Accept": "application/json", **(headers or {})}) as response:
        response.raise_for_status()
        data = bytearray()
        for part in response.iter_bytes():
            if len(data) + len(part) > _MAX_BODY:
                raise ValueError("响应过大")
            data.extend(part)
        return json.loads(data)


def _brave(q):
    res = _json("https://api.search.brave.com/res/v1/web/search", {"q": q, "count": 10},
                {"X-Subscription-Token": os.environ["XIAOJU_BRAVE_API_KEY"]})
    return [_result(row["title"], row["url"], row.get("description"), row.get("page_age"))
            for row in res["web"]["results"]]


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


def search(query, limit=5):
    """返回公开站点原始链接。检索摘要不等于已读取网页正文。"""
    if not isinstance(query, str) or type(limit) is not int or not 1 <= limit <= 10:
        raise bad_request("请提供公开检索关键词，结果数量为 1 至 10。")
    q = " ".join(query.split())
    if not 2 <= len(q) <= 140 or not _terms(q):
        raise bad_request("请提供 2 至 140 字的公开检索关键词。")
    if re.search(r"https?://|[\w.+-]+@[\w.-]+|\b\d{10,}\b|(?:密钥|口令|密码|token|secret|api[_-]?key)\s*[:=：]", q, re.I):
        raise bad_request("请移除网址、个人联系方式或凭证后仅搜索公开主题。")
    if os.getenv("XIAOJU_BRAVE_API_KEY"):
        try:
            hits = [row for row in _brave(q) if row]
            if hits:
                return list({item["url"]: item for item in hits}.values())[:limit]
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            pass
    sources = [_research, _github, _mdn]
    if re.search(r"[\u3400-\u9fff]", q):
        sources.insert(0, _government)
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
    SKIP = {"script", "style", "noscript", "iframe", "svg", "nav", "footer", "template", "form", "canvas"}

    def __init__(self):
        super().__init__()
        self.hidden, self.title, self.words = [], [], []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.hidden.append(tag)
        if tag == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if tag == "title":
            self.in_title = False

    def handle_data(self, value):
        if not self.hidden and value.strip():
            (self.title if self.in_title else self.words).append(value.strip())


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
            "Host": parts.hostname, "User-Agent": _AGENT, "Accept": "text/html, text/plain", "Connection": "close"})
        with connection.getresponse() as response:
            if response.status in (301, 302, 303, 307, 308):
                return response.getheader("Location"), None
            if response.status != 200 or response.headers.get_content_type() not in ("text/html", "text/plain",
                                                                                  "application/xhtml+xml"):
                raise ValueError()
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ValueError()
            data = bytearray()
            while chunk := response.read1(65536):
                _remaining(deadline)
                if len(data) + len(chunk) > _MAX_BODY:
                    raise ValueError()
                data.extend(chunk)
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
                text = " ".join(" ".join(parser.words).split())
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
