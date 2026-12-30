#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
广东省政府采购网（广东政府采购智慧云平台）阳江地区公告采集与校验模块

功能：按 7 个区划码 × 3 类公告抓取 → 五级过滤（地区/类型/代理机构/附件下载/关键字）
      → 附件下载与正文解析（中标单位/金额） → 结构化 JSON 输出

【2026-10 接口事实（已实测固化，勿随意改动）】
  1. 列表接口 /gpcms/rest/web/v2/info/selectInfoForIndex —— 注意没有 /gateway 前缀；
     分页参数是 currPage，pageSize=100 正常翻页。
  2. 详情接口 /gpcms/rest/web/v2/info/getInfoById?id= —— 返回 JSON，正文在 data.content（HTML）。
     列表接口的 successfulMoney / bidCompany 恒为 null，中标信息只能从正文表格解析。
  3. 地区必须用 level-3 区划码逐个查询：441700（阳江市）返回 0 条，市本级是 441701。
  4. noticeType 支持前缀匹配：00101 会命中 001011。
  5. 详情走接口而非 HTML 页面，可绕开 WAF 对 HTML 页面的拦截。

用法：
  python gdgpo_spider.py                                       # 采集当日
  python gdgpo_spider.py --date 2026-10-15                     # 采集指定日期
  python gdgpo_spider.py --start 2026-09-14 --end 2026-10-14    # 采集区间（补采历史）
  python gdgpo_spider.py --discover                            # 核验：打印 区县×类型 当日条数

依赖：PyYAML（必需）；python-docx / pypdf（仅解析 docx/pdf 附件时需要，缺失不影响主流程）
HTTP 层用标准库 urllib 实现，无需 httpx。
"""
import argparse
import json
import os
import random
import re
import ssl
import sys
import time
import zipfile
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse, quote
from urllib.request import (
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
    urlopen,
)

import yaml

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "scripts", "config.yaml")

# F6 资质判定模块（脚本目录内部模块，直接运行时也能 import）
_SCRIPTS_DIR = os.path.join(BASE_DIR, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
try:
    import qualification  # noqa: E402
except Exception:  # noqa: BLE001  —— 模块缺失时降级为不判定，不影响采集
    qualification = None

UA_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
]

ATTACH_EXTS = (
    ".doc", ".docx", ".pdf", ".zip", ".rar", ".xls", ".xlsx", ".wps", ".txt", ".csv",
)

PURCHASE_NATURE = {"1": "货物", "2": "工程", "3": "服务"}
PURCHASE_MANNER = {
    "1": "公开招标", "2": "邀请招标", "3": "竞争性谈判", "4": "询价",
    "5": "单一来源", "6": "竞争性磋商", "9": "其他",
}


def load_config(path=CONFIG_PATH):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# ------------------------------------------------------------------ HTTP 层

class HttpTransport:
    """标准库 HTTP 层（零第三方依赖）。可被测试替身替换。"""

    def __init__(self, verify=True, timeout=30, bypass_env_proxy=True):
        self.timeout = timeout
        self.context = None
        if not verify:
            self.context = ssl._create_unverified_context()  # noqa: SLF001
        # 默认绕开环境变量里的 HTTP_PROXY/HTTPS_PROXY。
        # 原因：WorkBuddy 从 shell 启动时会继承 ~/.zshrc 中的代理设置，
        #       代理一旦不可用，列表/详情/附件下载会集体 ECONNREFUSED；
        #       政采站点本身可直连，故显式构造 no-proxy opener。
        self.bypass_env_proxy = bypass_env_proxy
        self.opener = self._build_opener()

    def _build_opener(self):
        handlers = []
        if self.context is not None:
            handlers.append(HTTPSHandler(context=self.context))
        if self.bypass_env_proxy:
            handlers.append(ProxyHandler({}))  # 空字典 = 不走任何代理
        return build_opener(*handlers) if handlers else None

    @staticmethod
    def _headers():
        return {
            "User-Agent": random.choice(UA_POOL),
            "Referer": "https://gdgpo.czt.gd.gov.cn/maincms-web/noticeInformationGd",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }

    def get_bytes(self, url, retry=3, retry_wait=1.5):
        # 真实附件 URL 常含中文路径/文件名（如 /标书/copy/xx.pdf），必须先做 URL 编码
        url = quote(url, safe=":/?#[]@!$&'()*+,;=%~")
        last_err = None
        for attempt in range(retry):
            try:
                req = Request(url, headers=self._headers())
                if self.opener is not None:
                    with self.opener.open(req, timeout=self.timeout) as resp:
                        return resp.read()
                with urlopen(req, timeout=self.timeout, context=self.context) as resp:
                    return resp.read()
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if attempt < retry - 1:
                    time.sleep(retry_wait * (attempt + 1))
        raise RuntimeError(f"请求失败: {url} -> {last_err}")

    def get_json(self, url, params=None, retry=3, retry_wait=1.5):
        full = url + ("?" + urlencode(params) if params else "")
        raw = self.get_bytes(full, retry=retry, retry_wait=retry_wait)
        try:
            return json.loads(raw.decode("utf-8", "ignore"))
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"响应不是合法 JSON（可能被 WAF 拦截）: {exc}")


# ------------------------------------------------------------------ 采集客户端

class GdgpoClient:
    def __init__(self, cfg, transport=None):
        site = cfg["site"]
        self.cfg = site
        self.base = site["base_url"].rstrip("/")
        self.list_api = self.base + site["list_api"]
        self.detail_api = self.base + site["detail_api"]
        self.human_url = site.get("human_url", "/maincms-web/articleGd?type=article&id={id}")
        self.regions = dict(site.get("regions") or {})
        self.interval = site.get("request_interval") or [0.4, 1.0]
        self.page_size = int(site.get("page_size", 100))
        self.max_pages = int(site.get("max_pages", 50))
        self.transport = transport if transport is not None else HttpTransport(
            verify=bool(site.get("tls_verify", True)),
            bypass_env_proxy=bool(site.get("bypass_env_proxy", True)))
        self.stats = {"list_requests": 0, "detail_requests": 0, "attachment_requests": 0}

    # ---- 基础
    def _sleep(self, lo=None, hi=None):
        lo = self.interval[0] if lo is None else lo
        hi = self.interval[1] if hi is None else hi
        if hi > 0:
            time.sleep(random.uniform(lo, hi))

    def _json(self, url, params=None):
        try:
            return self.transport.get_json(url, params)
        except Exception as exc:  # noqa: BLE001
            if self._is_ssl_error(exc):
                self._degrade_tls(exc)
                return self.transport.get_json(url, params)
            raise

    # ---- 列表
    def query(self, region_code, notice_type, start_time, end_time):
        """抓取某 区划×类型×时间窗 的全部记录（自动翻页）。返回 (rows, total)。"""
        rows, page, total = [], 1, 0
        while page <= self.max_pages:
            params = {
                "title": "", "region": "", "siteId": self.cfg["site_id"],
                "channel": self.cfg.get("channel", ""), "currPage": page,
                "pageSize": self.page_size, "noticeType": notice_type,
                "regionCode": region_code, "cityOrArea": "", "openTenderCode": "",
                "purchaser": "", "agency": "", "purchaseNature": "",
                "purchaseManner": self.cfg.get("purchase_manner", ""),
                "operationStartTime": start_time, "operationEndTime": end_time,
                "verifyCode": "", "subChannel": "false",
            }
            payload = self._json(self.list_api, params)
            self.stats["list_requests"] += 1
            code = str(payload.get("code", ""))
            if code not in ("200", "0"):
                raise RuntimeError(f"接口异常 code={code} msg={payload.get('msg')}")
            data = payload.get("data") or {}
            batch = data.get("rows") or []
            try:
                total = int(data.get("total") or 0)
            except (TypeError, ValueError):
                total = 0
            rows.extend(batch)
            if not batch or len(rows) >= total:
                break
            page += 1
            self._sleep()
        return rows, max(total, len(rows))

    # ---- 详情
    def fetch_detail(self, notice_id):
        """取公告详情，返回 dict（含 content/title）；失败返回 {}。"""
        if not notice_id:
            return {}
        try:
            payload = self._json(self.detail_api, {"id": notice_id})
            self.stats["detail_requests"] += 1
            data = payload.get("data") or {}
            if isinstance(data, list):
                data = data[0] if data else {}
            return data if isinstance(data, dict) else {}
        except Exception as exc:  # noqa: BLE001
            print(f"  [warn] 详情获取失败 {notice_id}: {exc}", file=sys.stderr)
            return {}

    # ---- TLS 降级
    @staticmethod
    def _is_ssl_error(exc):
        msg = str(exc).upper()
        return "SSL" in msg or "CERTIFICATE" in msg

    def _degrade_tls(self, exc):
        if getattr(self, "_tls_degraded", False):
            return
        print(f"  [warn] SSL 校验异常，降级为不校验重试: {exc}", file=sys.stderr)
        self.transport = HttpTransport(verify=False)
        self._tls_degraded = True

    # ---- 附件
    def download(self, url, dest):
        """下载附件；返回 (ok, err_msg)。遇到证书问题会降级重试一次。
        下载后做内容体检：服务器对失效文件常返回 HTTP 200 + 错误JSON/HTML 页，
        直接落盘会把垃圾当附件（静默污染数据），必须识别为失败。"""
        for attempt in (1, 2):
            try:
                raw = self.transport.get_bytes(url, retry=2)
                self.stats["attachment_requests"] += 1
                bad = payload_error(os.path.basename(urlparse(url).path), raw)
                if bad:
                    return False, bad
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(raw)
                return True, ""
            except Exception as exc:  # noqa: BLE001
                if attempt == 1 and self._is_ssl_error(exc):
                    self._degrade_tls(exc)
                    continue
                return False, str(exc)
        return False, "未知错误"

    def human_link(self, notice_id):
        return self.base + self.human_url.format(id=notice_id)


# ------------------------------------------------------------------ HTML 解析

class _LinkCollector(HTMLParser):
    """收集 <a href> 及其锚文本"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        d = dict(attrs)
        self._href = d.get("href") or d.get("data-href") or d.get("href2") or ""
        self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, "".join(self._text).strip()))
            self._href = None
            self._text = []


class _TableCollector(HTMLParser):
    """收集正文里所有表格：[ [[cell,...],...], ... ]"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._table = None
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None


def collect_tables(html):
    p = _TableCollector()
    try:
        p.feed(html or "")
    except Exception:  # noqa: BLE001
        pass
    return p.tables


def _find_column(header_row, *keywords):
    for idx, cell in enumerate(header_row):
        for kw in keywords:
            if kw in cell:
                return idx
    return None


def parse_bid_info(content_html):
    """从正文表格解析（中标单位, 中标金额）。解析不到返回 ("", "")。"""
    if not content_html:
        return "", ""
    suppliers, amounts = [], []
    for table in collect_tables(content_html):
        if not table:
            continue
        header = table[0]
        name_idx = _find_column(header, "供应商名称", "中标供应商", "成交供应商", "供应商")
        money_idx = _find_column(header, "中标（成交）金额", "中标(成交)金额", "中标金额",
                                 "成交金额", "中标价")
        if name_idx is None or money_idx is None:
            continue
        for row in table[1:]:
            if len(row) <= max(name_idx, money_idx):
                continue
            name = row[name_idx].strip()
            money = row[money_idx].strip()
            if not name or "供应商名称" in name:
                continue
            if name not in suppliers:
                suppliers.append(name)
            if money and money not in amounts:
                amounts.append(money)
    return "、".join(suppliers), "、".join(amounts)


def strip_html(text):
    if not text:
        return ""
    t = re.sub(r"<script.*?</script>", " ", text, flags=re.S | re.I)
    t = re.sub(r"<style.*?</style>", " ", t, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = (t.replace("&nbsp;", " ").replace("&amp;", "&")
          .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"'))
    return re.sub(r"\s+", " ", t).strip()


_BARE_URL_RE = re.compile(
    r'(?:https?://[^\s"\'<>()\\]+|/[A-Za-z0-9_\-./%]+\.(?:' +
    "|".join(e.lstrip(".") for e in ATTACH_EXTS) + r'))', re.I)


def _path_is_attachment(path):
    """判断 URL 路径最终是否指向一个附件文件（防止正文句子被误判）"""
    p = (path or "").split("?")[0].split("#")[0].lower()
    if not p:
        return False
    if p.endswith(ATTACH_EXTS):
        return True
    # 下载网关类：路径含 /download 或 /attach，且文件名带合法后缀
    if ("/download" in p or "/attach" in p or "/gpx-bid-file" in p or "/file" in p):
        return bool(re.search(r"\.[a-z0-9]{2,6}$", p))
    return False


def looks_like_attachment(url, text=""):
    """url: 原始 href；text: 锚文本。基于 URL 路径的最终后缀判定，避免把
    正文里的普通链接/句子（如 .../download.html。投标供应商…）当作附件。"""
    if not url:
        return False
    path = urlparse(urljoin("http://x/", url)).path
    if _path_is_attachment(path):
        return True
    # 无后缀但锚文本本身是"xx.pdf"形式的下载链接
    if text and text.strip().lower().endswith(ATTACH_EXTS):
        return True
    return False


def extract_attchlist_links(detail):
    """详情 JSON 的 `attchList` 字段里的附件：[{"fileName","fileUrl"}...]。

    重要：采购需求（001059）这类公告**没有正文 HTML**（content 为空），附件只存在于
    attchList。只从正文找链接会漏掉它们全部附件（2026-10-16 实测发现）。
    """
    out = []
    for a in (detail or {}).get("attchList") or []:
        if not isinstance(a, dict):
            continue
        url = str(a.get("fileUrl") or "").strip()
        if not url.startswith("http"):
            continue
        name = str(a.get("fileName") or "").strip()
        if not name:
            name = os.path.basename(urlparse(url).path) or "attachment.bin"
        out.append((url, name))
    return out


def merge_attachment_links(*groups):
    """合并多来源附件链接并去重。

    同一份文件常同时出现在正文 HTML（/gpx-bid-file/...）与 attchList
    （/freecms/download/gpx-bid-file/...），路径不同但**文件名相同**，
    故按「去参路径」与「文件名」双键去重。
    """
    out, by_url, by_name = [], set(), set()
    for g in groups:
        for url, name in g or []:
            key = url.split("?")[0]
            nm = re.sub(r"\s+", "", os.path.basename(name or ""))[:80]
            if key in by_url or (nm and nm in by_name):
                continue
            by_url.add(key)
            if nm:
                by_name.add(nm)
            out.append((url, name))
    return out


def extract_attachment_links(content_html, base_url):
    """从详情正文中提取附件链接，返回 [ (url, name), ... ]（已去重、转绝对地址）。"""
    if not content_html:
        return []

    p = _LinkCollector()
    try:
        p.feed(content_html)
    except Exception:  # noqa: BLE001
        pass

    cands = []
    for href, text in p.links:
        if href and looks_like_attachment(href, text):
            cands.append((href, text))
    # 兜底：href/onclick 里裸写的附件地址
    for m in _BARE_URL_RE.finditer(content_html):
        cands.append((m.group(0), ""))

    out, seen = [], set()
    for href, text in cands:
        if href.startswith(("javascript:", "#", "mailto:")):
            continue
        url = urljoin(base_url, href.strip())
        if not url.startswith("http"):
            continue
        # 裸写链接兜底候选同样校验最终后缀，防止正文句子混入
        if not _path_is_attachment(urlparse(url).path) and \
           not (text and text.strip().lower().endswith(ATTACH_EXTS)):
            continue
        # 同一文件带不同 accessCode 时按去参路径去重
        key = url.split("?")[0]
        if key in seen:
            continue
        seen.add(key)
        name = os.path.basename(urlparse(url).path) or "attachment.bin"
        name = re.sub(r"[?#].*$", "", name) or "attachment.bin"
        if text and len(text) < 120 and text.strip().lower().endswith(ATTACH_EXTS):
            name = text.strip()
        out.append((url, name))
    return out


# ------------------------------------------------------------------ 附件文本

def extract_text(path):
    """抽取附件纯文本用于关键字扫描；失败返回空串并告警。"""
    low = path.lower()
    try:
        if low.endswith(".docx"):
            import docx
            d = docx.Document(path)
            parts = [p.text for p in d.paragraphs]
            for t in d.tables:
                for row in t.rows:
                    parts.extend(c.text for c in row.cells)
            return "\n".join(parts)
        if low.endswith(".pdf"):
            from pypdf import PdfReader
            return "\n".join((pg.extract_text() or "") for pg in PdfReader(path).pages)
        if low.endswith(".zip"):
            texts = []
            with zipfile.ZipFile(path) as z:
                for name in z.namelist():
                    if name.lower().endswith((".docx", ".pdf")):
                        tmp = os.path.join(os.path.dirname(path),
                                           "_z_" + os.path.basename(name))
                        with open(tmp, "wb") as f:
                            f.write(z.read(name))
                        try:
                            texts.append(extract_text(tmp))
                        finally:
                            if os.path.exists(tmp):
                                os.remove(tmp)
            return "\n".join(texts)
        if low.endswith((".txt", ".csv", ".md")):
            with open(path, "rb") as f:
                raw = f.read()
            return raw.decode("utf-8", errors="ignore") or raw.decode("gbk", errors="ignore")
        # .doc/.xls 等二进制老格式：尽力解码，命中即算命中
        with open(path, "rb") as f:
            raw = f.read()
        return raw.decode("utf-8", errors="ignore") + raw.decode("gbk", errors="ignore")
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] 附件解析失败 {path}: {exc}", file=sys.stderr)
        return ""


def payload_error(name, raw):
    """下载内容体检：识别 HTTP 200 状态下的伪成功响应（错误JSON/HTML页/空文件/
    魔数不符），返回错误描述；内容正常返回空串。"""
    if not raw:
        return "空响应"
    stripped = raw[:1024].lstrip()
    low = stripped.lower()
    if low.startswith(b"{"):
        compact = raw[:4096].replace(b" ", b"")
        if b'"success":false' in compact or (b'"code":' in compact and b'"message":' in compact):
            return "服务端返回错误JSON（文件不存在或被拒绝）"
    if low.startswith(b"<!doctype") or low.startswith(b"<html"):
        return "服务端返回HTML页面（链接失效或被拦截）"
    ext = os.path.splitext((name or "").lower())[1]
    if ext == ".pdf" and not raw[:5].startswith(b"%PDF"):
        return "内容不是有效PDF"
    if ext in (".docx", ".xlsx", ".pptx", ".zip") and not raw[:4].startswith(b"PK\x03\x04"):
        return f"内容不是有效{ext}文件"
    return ""


def scan_keywords(text, keywords):
    return [k for k in keywords if k and k in text]


# ------------------------------------------------------------------ 字段归一

def norm_notice(raw, region_name_fallback="", type_name=""):
    def g(*keys, default=""):
        for k in keys:
            v = raw.get(k)
            if v not in (None, ""):
                return v
        return default

    nature = str(g("purchaseNature"))
    notice_id = str(g("noticeId", "id"))
    budget = g("budget", "budgetMoney", "totalMoney")
    try:
        budget = f"{float(budget):.2f}" if budget not in ("", None) else ""
    except (TypeError, ValueError):
        budget = str(budget or "")

    return {
        "id": notice_id,
        "title": str(g("title", "noticeTitle")).strip(),
        "notice_type": type_name or str(g("noticeTypeName")),
        "notice_type_code": str(g("noticeType")),
        "agency": str(g("agency", "agencyName")),
        "purchaser": str(g("purchaser", "purchaseName")),
        "budget": str(budget),
        "publish_time": str(g("noticeTime", "operationTime")),
        "region": str(g("regionName", "districtName") or region_name_fallback),
        "category": PURCHASE_NATURE.get(nature, str(g("catalogueNameList"))),
        "purchase_manner": PURCHASE_MANNER.get(str(g("purchaseManner")), ""),
        "project_code": str(g("openTenderCode")),
        "win_amount": "",
        "win_org": "",
        "url": "",
    }


# ------------------------------------------------------------------ 主流程

def run_collect(label, cfg, client=None, start_dt=None, end_dt=None,
                download_attachments=True, verbose=True):
    """采集 + 校验。label 用于输出文件名与附件目录名（日期或区间字符串）。"""
    if isinstance(start_dt, str):
        start_dt = datetime.strptime(start_dt, "%Y-%m-%d")
    if start_dt is None:
        start_dt = datetime.strptime(label.split("_")[0], "%Y-%m-%d")
    if end_dt is None:
        end_dt = start_dt + timedelta(days=1) - timedelta(seconds=1)
    start_time = start_dt.strftime("%Y-%m-%d %H:%M:%S")
    end_time = end_dt.strftime("%Y-%m-%d %H:%M:%S")

    client = client or GdgpoClient(cfg)
    flt = cfg.get("filter") or {}
    kscan = cfg.get("keyword_scan") or {}
    keywords = [k for k in (cfg.get("keywords") or []) if k]
    scan_content = bool(kscan.get("content", True))
    scan_attachment = bool(kscan.get("attachment", True))
    exempt = set(kscan.get("content_exempt_types") or [])
    result_type = flt.get("result_type_name", "采购中标（成交）结果公告")
    attach_root = os.path.join(BASE_DIR, cfg["output"]["attachment_dir"], label)

    # F6 资质判定配置
    qcfg = cfg.get("qualification") or {}
    qual_on = bool(qcfg.get("enabled", False)) and qualification is not None
    qual_on_unknown = str(qcfg.get("on_unknown", "keep")).lower()
    qual_rules = qualification.load_rules() if qual_on else None

    out = {"date": label, "window": [start_time, end_time],
           "projects": [], "rejected": [], "errors": [], "stats": {}}

    # ---------- 1) 抓取（区划 × 类型），按公告 id 全局去重
    sink, seen_ids = {}, set()
    types = cfg["site"].get("notice_types") or {}
    for type_name, codes in types.items():
        if isinstance(codes, (str, int)):
            codes = [codes]
        for region_code, region_name in (cfg["site"].get("regions") or {}).items():
            for code in codes:
                try:
                    rows, total = client.query(str(region_code), str(code),
                                               start_time, end_time)
                except Exception as exc:  # noqa: BLE001
                    msg = f"{region_name}/{type_name}({code}): {exc}"
                    out["errors"].append(msg)
                    print(f"  [error] 抓取失败 {msg}", file=sys.stderr)
                    continue
                if verbose:
                    print(f"  {region_name:<16} {type_name:<14} {len(rows):>4} 条",
                          file=sys.stderr)
                for raw in rows:
                    n = norm_notice(raw, region_name, type_name)
                    if not n["id"]:
                        continue
                    if n["id"] in seen_ids:
                        continue
                    seen_ids.add(n["id"])
                    n["_region_code"] = str(region_code)
                    sink[n["id"]] = n

    # ---------- 2) F1 地区 / F3 代理机构 过滤（先过滤，减少详情请求）
    region_kw = (flt.get("region_keyword") or "").strip()
    agency_kw = (flt.get("agency_keyword") or "").strip()
    agency_on = bool(flt.get("agency_required", True))
    agency_on_result = bool(flt.get("agency_required_for_result", False))
    candidates = []
    for n in sink.values():
        if region_kw and region_kw not in (n["region"] + n["title"]):
            out["rejected"].append({"id": n["id"], "title": n["title"],
                                    "reject_reason": f"F1: 非目标地区[{region_kw}]"})
            continue
        if n["region"] == "":
            out["rejected"].append({"id": n["id"], "title": n["title"],
                                    "reject_reason": "F1: 区划为空且无回退名"})
            continue
        if agency_kw:
            need = (n["notice_type"] == result_type and agency_on_result) or \
                   (n["notice_type"] != result_type and agency_on)
            if need and agency_kw not in n["agency"]:
                out["rejected"].append({
                    "id": n["id"], "title": n["title"],
                    "reject_reason": f"F3: 代理机构[{n['agency'] or '未知'}]不含[{agency_kw}]"})
                continue
        candidates.append(n)

    # ---------- 3) F4 附件 / F5 关键字 + 详情解析
    for n in candidates:
        n["url"] = client.human_link(n["id"]) if hasattr(client, "human_link") else ""
        detail = client.fetch_detail(n["id"])
        content = str(detail.get("content") or detail.get("contentHtml")
                      or detail.get("articleContent") or "")
        if detail.get("title") and not n["title"]:
            n["title"] = str(detail["title"])
        n["detail_ok"] = bool(content)
        body_text = strip_html(content)
        n["win_org"], n["win_amount"] = parse_bid_info(content)
        # 附件有两个来源：正文 HTML 里的链接 + 详情 JSON 的 attchList（采购需求类没有正文）
        links_all = merge_attachment_links(extract_attachment_links(content, client.base),
                                           extract_attchlist_links(detail))
        n["has_att_list"] = bool(detail.get("attchList"))

        warnings = []
        if not n["detail_ok"]:
            warnings.append("无正文 HTML，仅按附件校验" if links_all
                            else "详情获取失败，未做正文/附件关键字校验")

        # 附件
        n["attachments"] = []
        att_status = "none"
        if links_all:
            links = links_all
            if download_attachments:
                att_status = "ok"
                for idx, (url, name) in enumerate(links, 1):
                    safe = re.sub(r"[^\w.\-]", "_", name)[:80] or f"file{idx}"
                    dest = os.path.join(attach_root, f"{n['id']}_{idx}_{safe}")
                    ok, err = client.download(url, dest)
                    if ok:
                        n["attachments"].append({
                            "name": name, "url": url,
                            "path": os.path.relpath(dest, BASE_DIR)})
                    else:
                        att_status = "partial"
                        warnings.append(f"附件下载失败[{name}]: {err}")
                    client._sleep()
            else:
                att_status = "skipped"
                n["attachments"] = [{"name": nm, "url": u, "path": ""} for u, nm in links]
                warnings.append("已跳过附件下载（--no-attachments），未做附件关键字校验")

        # F4 淘汰策略
        if att_status == "none" and flt.get("no_attachment") == "reject":
            out["rejected"].append({"id": n["id"], "title": n["title"],
                                    "reject_reason": "F4: 未发现附件"})
            continue
        if att_status == "partial" and flt.get("download_failure") == "reject":
            out["rejected"].append({"id": n["id"], "title": n["title"],
                                    "reject_reason": f"F4: {warnings[-1]}"})
            continue

        # F5 关键字：附件命中 -> 硬淘汰；正文命中 -> 非豁免类型淘汰
        hits_att, hits_body = [], []
        if scan_attachment:
            for att in n["attachments"]:
                if not att["path"]:
                    continue
                hits_att += scan_keywords(
                    extract_text(os.path.join(BASE_DIR, att["path"])), keywords)
        if scan_content:
            hits_body = scan_keywords(body_text, keywords)

        if hits_att:
            out["rejected"].append({
                "id": n["id"], "title": n["title"],
                "reject_reason": f"F5: 附件含黑名单关键字{sorted(set(hits_att))}"})
            continue
        if hits_body:
            if n["notice_type"] in exempt:
                warnings.append(f"正文出现关键字{sorted(set(hits_body))}（结果公告，仅告警）")
            else:
                out["rejected"].append({
                    "id": n["id"], "title": n["title"],
                    "reject_reason": f"F5: 正文含黑名单关键字{sorted(set(hits_body))}"})
                continue

        # F6 资质判定：打开招标文件 Word 版，比对《社会招标资质汇总》的品目资质。
        # 口径（宽松）：资格要求章节里出现我方清单外的硬性证书 -> 淘汰，不扒回来。
        if qual_on:
            att_paths = [os.path.join(BASE_DIR, a["path"])
                         for a in n["attachments"] if a.get("path")]
            try:
                qres = qualification.judge_attachments(att_paths, qual_rules)
            except Exception as exc:  # noqa: BLE001
                qres = {"checked": False, "verdict": "unknown",
                        "note": f"资质判定异常: {exc}", "required": [], "covered": [],
                        "missing": [], "score_found": [], "score_covered": []}
            n["qualification"] = qres
            if qres.get("verdict") == "reject":
                out["rejected"].append({
                    "id": n["id"], "title": n["title"],
                    "reject_reason": f"F6: 资质不达标 —— {qres.get('note', '')}"})
                continue
            if qres.get("verdict") == "unknown":
                warnings.append(f"资质未判定（{qres.get('note', '')}）")
                if qual_on_unknown == "reject":
                    out["rejected"].append({
                        "id": n["id"], "title": n["title"],
                        "reject_reason": f"F6: 资质无法判定 —— {qres.get('note', '')}"})
                    continue

        n["attachment_status"] = att_status
        n["attachment_count"] = len(n["attachments"])
        n["keyword_checked"] = att_status in ("ok", "none") and \
            (n["detail_ok"] or n.get("has_att_list"))
        n["keyword_hit"] = False
        n["warnings"] = warnings
        n["focus"] = True
        n["reason"] = ""
        out["projects"].append(n)
        if verbose:
            print(f"  [ok] {n['title'][:50]}")

    out["projects"].sort(key=lambda p: p.get("publish_time", ""))
    for i, p in enumerate(out["projects"], 1):
        p["seq"] = i
    out["stats"] = {"fetched": len(sink), "passed": len(out["projects"]),
                    "rejected": len(out["rejected"]), "errors": len(out["errors"]),
                    "requests": dict(client.stats)}
    return out


def discover(cfg, label, start_dt=None, end_dt=None, client=None):
    """字典核验：打印 区划 × 类型 的条数，用于确认配置是否仍然有效。"""
    client = client or GdgpoClient(cfg)
    if start_dt is None:
        start_dt = datetime.strptime(label.split("_")[0], "%Y-%m-%d")
    if end_dt is None:
        end_dt = start_dt + timedelta(days=1) - timedelta(seconds=1)
    st, et = start_dt.strftime("%Y-%m-%d %H:%M:%S"), end_dt.strftime("%Y-%m-%d %H:%M:%S")
    print(f"核验窗口: {st} ~ {et}")
    grand = 0
    for type_name, codes in (cfg["site"].get("notice_types") or {}).items():
        if isinstance(codes, (str, int)):
            codes = [codes]
        for code in codes:
            for region_code, region_name in (cfg["site"].get("regions") or {}).items():
                try:
                    rows, total = client.query(str(region_code), str(code), st, et)
                    grand += len(rows)
                    print(f"  {region_name:<16} {type_name:<14} ({code}): {len(rows):>4} 条"
                          + ("" if len(rows) == total else f"   [注意 total={total}]"))
                except Exception as exc:  # noqa: BLE001
                    print(f"  {region_name:<16} {type_name:<14} ({code}): 查询失败 {exc}")
                client._sleep()  # noqa: SLF001
    print(f"合计 {grand} 条")


def resolve_window(args):
    """把 CLI 参数解析成 (label, start_dt, end_dt)"""
    if args.start or args.end:
        start = args.start or args.end
        end = args.end or args.start
        s = datetime.strptime(start, "%Y-%m-%d")
        e = datetime.strptime(end, "%Y-%m-%d") + timedelta(days=1) - timedelta(seconds=1)
        if e < s:
            raise SystemExit("--end 不能早于 --start")
        label = start if start == end else f"{start}_{end}"
        return label, s, e
    d = datetime.strptime(args.date, "%Y-%m-%d")
    return args.date, d, d + timedelta(days=1) - timedelta(seconds=1)


def main():
    ap = argparse.ArgumentParser(description="广东政府采购网（阳江）公告采集与校验")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--start", help="区间开始 YYYY-MM-DD（补采用）")
    ap.add_argument("--end", help="区间结束 YYYY-MM-DD（补采用）")
    ap.add_argument("--discover", action="store_true", help="只打印各区划×类型条数")
    ap.add_argument("--no-attachments", action="store_true", help="跳过附件下载")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--config", default=CONFIG_PATH)
    ap.add_argument("--out", help="输出 JSON 路径（默认 data/output/<label>.json）")
    args = ap.parse_args()

    cfg = load_config(args.config)
    label, s_dt, e_dt = resolve_window(args)

    if args.discover:
        discover(cfg, label, s_dt, e_dt)
        return

    print(f"[spider] 采集窗口: {s_dt:%Y-%m-%d %H:%M} ~ {e_dt:%Y-%m-%d %H:%M}")
    result = run_collect(label, cfg, start_dt=s_dt, end_dt=e_dt,
                         download_attachments=not args.no_attachments,
                         verbose=not args.quiet)
    out_path = args.out or os.path.join(BASE_DIR, cfg["output"]["json_dir"], f"{label}.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    st = result["stats"]
    print(f"[spider] 命中 {st['fetched']} 条 → 有效 {st['passed']}，淘汰 {st['rejected']}，"
          f"错误 {st['errors']} -> {out_path}")
    for e in result["errors"]:
        print(f"  [error] {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
