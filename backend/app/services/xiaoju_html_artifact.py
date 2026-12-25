"""安全交互式 HTML 简报 / 经营大屏工件生成器。

安全铁律：
1. 强制 CSP：default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;
2. 严禁任何外部网络请求（http://, https://, //, ws://, ftp:// 等），防止数据外泄与追踪；
3. 严禁 iframe/object/embed/form/meta/link/base 等危险标签；
4. 严禁跨帧、Cookie、本地存储、网络外传与动态执行脚本（仅允许纯本地 DOM 交互如 Tab 切换、表格排序/筛选）；
5. 严禁 data:image/svg+xml 与 data:text/html 等可携带脚本的 Data URI，仅允许 png/jpeg/gif/webp 内联位图。
"""
from __future__ import annotations

from html import escape, unescape
from html.parser import HTMLParser
import re
import secrets

CSP_POLICY = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;"
MAX_HTML_CHARS = 120_000

HTML_ARTIFACT_SPEC = {
    "name": "render_html_artifact",
    "description": (
        "在对话回复中生成安全沙箱化的交互式 HTML 简报或经营大屏（支持 KPI 卡片、Tab 切换、"
        "表格本地搜索/排序与企业印刷样式）。严禁外链资源与外传脚本，仅展示已核实的真实数据，禁止编造数字。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 120},
            "subtitle": {"type": "string", "maxLength": 160},
            "html": {
                "type": "string",
                "minLength": 1,
                "maxLength": MAX_HTML_CHARS,
                "description": "纯内联 HTML/CSS/本地交互 JS 内容（不含外部链接、iframe、表单或网络请求脚本）。",
            },
            "summary": {"type": "string", "maxLength": 400},
        },
        "required": ["title", "html"],
        "additionalProperties": False,
    },
}

# 彻底移除（含内部子节点）的危险标签
_DROP_WITH_CONTENT_TAGS = frozenset({
    "iframe", "frame", "frameset", "object", "embed", "applet", "form",
    "noscript", "portal", "audio", "video", "source", "track", "textarea", "math",
})
# 移除标签本身（通常为空元素或头部元标签）
_DROP_SELF_TAGS = frozenset({
    "base", "link", "meta", "title", "html", "head", "body",
})
# 空元素（无需闭合标签）
_VOID_TAGS = frozenset({"br", "hr", "img", "col", "wbr", "input"})

# 允许的纯展示与本地交互标签白名单（不含 form/iframe/object/embed 等）
_ALLOWED_TAGS = frozenset({
    "div", "span", "p", "br", "hr", "section", "article", "header", "footer", "main", "aside", "nav",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "dl", "dt", "dd",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption", "colgroup", "col",
    "strong", "b", "em", "i", "u", "s", "small", "mark", "code", "pre", "blockquote", "sub", "sup",
    "a", "img", "button", "input", "select", "option", "optgroup", "details", "summary",
    "figure", "figcaption", "progress", "meter", "time", "label",
    "svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "defs",
    "lineargradient", "stop", "style", "script",
})
_SAFE_INPUT_TYPES = frozenset({"text", "search", "checkbox", "radio", "range", "number"})

# 携带 URL / 外部资源的敏感属性
_URL_ATTRS = frozenset({
    "src", "href", "xlink:href", "action", "formaction", "poster", "background",
    "srcset", "data", "ping", "dynsrc", "lowsrc", "codebase", "cite", "longdesc",
    "manifest", "profile", "usemap",
})

# 仅允许非常有限的纯本地 UI 交互事件，且内容须通过严格 JS 审计
_SAFE_UI_EVENTS = frozenset({"onclick", "onchange", "oninput", "onkeyup", "onkeydown"})

# 允许内联的位图 Data URI（严禁 svg+xml / html）
_SAFE_DATA_IMAGE_RE = re.compile(
    r"^data:image/(?:png|jpeg|jpg|gif|webp);base64,[A-Za-z0-9+/=\s]+$",
    re.IGNORECASE,
)
_SAFE_HASH_HREF_RE = re.compile(r"^#[A-Za-z0-9_\-:.]{1,128}$")

# 外部 URL 与危险协议检测
_EXTERNAL_URL_RE = re.compile(
    r"(?:https?:|ftp:|ws:|wss:|file:|blob:|filesystem:|javascript:|vbscript:|livescript:|data:text/|data:application/|data:image/svg|(?<![:\w])//[A-Za-z0-9_.\-])",
    re.IGNORECASE,
)

# 危险脚本模式（匹配即整块移除）
_DANGEROUS_JS_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("javascript/vbscript 协议", re.compile(r"(?:javascript|vbscript|livescript)\s*:", re.I)),
    ("外部链接或协议地址", re.compile(r"(?:https?|wss?|ftp|file)\s*://", re.I)),
    ("协议相对地址", re.compile(r"""['"`]\s*//[A-Za-z0-9_.\-]""", re.I)),
    ("Cookie 访问", re.compile(r"\bcookie\b", re.I)),
    ("跨帧访问 (parent/top/opener/frames)", re.compile(
        r"(?:\bwindow\s*\.\s*(?:parent|top|opener|frames|frameElement)\b|\b(?:parent|top|opener)\s*(?:\.|\[)|\bframeElement\b|\bpostMessage\b|\bdocument\s*\.\s*domain\b)",
        re.I,
    )),
    ("本地存储访问", re.compile(r"\b(?:localStorage|sessionStorage|indexedDB|caches|webkitStorageInfo)\b", re.I)),
    ("网络请求接口", re.compile(
        r"\b(?:fetch|XMLHttpRequest|ActiveXObject|sendBeacon|WebSocket|EventSource|RTCPeerConnection|Worker|SharedWorker|ServiceWorker|navigator\s*\.\s*(?:sendBeacon|clipboard|credentials|serviceWorker))\b",
        re.I,
    )),
    ("导航与弹窗跳转", re.compile(
        r"(?:\b(?:window|document)\s*\.\s*(?:location|open)\b|\blocation\s*(?:\.|=)|\bhistory\s*\.\s*(?:pushState|replaceState)\b)",
        re.I,
    )),
    ("动态代码执行", re.compile(
        r"(?:\beval\s*\(|\bimport\s*\(|\bimportScripts\b|\bsetTimeout\s*\(\s*['\"`]|\bsetInterval\s*\(\s*['\"`])",
        re.I,
    )),
    ("动态 Function 构造器", re.compile(r"\bFunction\s*\(")),
    ("DOM 写入与危险元素注入", re.compile(
        r"(?:\bdocument\s*\.\s*(?:write|writeln)\b|\bouterHTML\b|\binsertAdjacentHTML\b|\bsrcdoc\b|createElement\s*\(\s*['\"`](?:script|iframe|frame|object|embed|link|meta|form|base|img|style)['\"`])",
        re.I,
    )),
    ("全局逃逸或混淆编码", re.compile(
        r"(?:\bglobalThis\b|\bReflect\b|\bProxy\b|__proto__|\bconstructor\b|\batob\s*\(|\bfromCharCode\b|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|self\s*\[|window\s*\[|document\s*\[)",
        re.I,
    )),
)

# CSS 危险模式
_DANGEROUS_CSS_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"@import\b", re.I),
    re.compile(r"expression\s*\(", re.I),
    re.compile(r"behavior\s*:", re.I),
    re.compile(r"-moz-binding\s*:", re.I),
    re.compile(r"javascript\s*:", re.I),
    re.compile(r"vbscript\s*:", re.I),
)
_CSS_URL_RE = re.compile(r"url\s*\(\s*(['\"]?)(.*?)\1\s*\)", re.I | re.S)

# 统一高颜值企业简报 / 经营大屏基础样式（含印刷适配）
_BASE_ENTERPRISE_CSS = """
:root {
  --jc-navy: #0F2747;
  --jc-navy-mid: #17376A;
  --jc-teal: #087970;
  --jc-teal-pale: #E8F7F4;
  --jc-blue-pale: #EDF3FA;
  --jc-slate: #F5F8FC;
  --jc-border: #D5E0EC;
  --jc-ink: #1E2D40;
  --jc-muted: #52667D;
  --jc-amber: #B8650A;
  --jc-amber-pale: #FEF6E7;
  --jc-red: #B42318;
  --jc-red-pale: #FDEEEC;
  --jc-green: #0E7C5B;
  --jc-green-pale: #E9F8F1;
}
* { box-sizing: border-box; }
html, body {
  margin: 0; padding: 0;
  background: #F4F7FB;
  color: var(--jc-ink);
  font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", -apple-system, BlinkMacSystemFont, sans-serif;
  font-size: 14px; line-height: 1.65;
  -webkit-font-smoothing: antialiased;
}
.jc-artifact-shell {
  max-width: 1120px; margin: 0 auto; padding: 20px 24px 32px;
}
.jc-artifact-header {
  background: linear-gradient(135deg, var(--jc-navy) 0%, var(--jc-navy-mid) 68%, var(--jc-teal) 100%);
  color: #FFFFFF; border-radius: 14px; padding: 22px 26px; margin-bottom: 18px;
  box-shadow: 0 6px 20px rgba(15, 39, 71, 0.14);
}
.jc-artifact-brand {
  font-size: 11px; letter-spacing: 0.08em; color: #AEEBE2; font-weight: 600; margin-bottom: 6px;
}
.jc-artifact-title {
  margin: 0; font-size: 22px; font-weight: 700; line-height: 1.3; color: #FFFFFF;
}
.jc-artifact-subtitle {
  margin: 6px 0 0; font-size: 13px; color: #D7E7F5;
}
.jc-artifact-summary {
  margin: 12px 0 0; padding: 10px 14px; border-radius: 8px;
  background: rgba(255, 255, 255, 0.12); font-size: 13px; color: #F0F7FF;
}
.jc-artifact-body {
  background: #FFFFFF; border: 1px solid var(--jc-border); border-radius: 14px;
  padding: 20px 22px; box-shadow: 0 2px 10px rgba(15, 39, 71, 0.04);
}
.jc-artifact-body h1, .jc-artifact-body h2, .jc-artifact-body h3 {
  color: var(--jc-navy); margin-top: 16px; margin-bottom: 10px;
}
.jc-artifact-body table {
  width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 13px;
}
.jc-artifact-body th {
  background: var(--jc-navy-mid); color: #FFFFFF; text-align: left;
  padding: 9px 12px; font-weight: 600; border: 1px solid var(--jc-navy-mid);
}
.jc-artifact-body td {
  padding: 8px 12px; border: 1px solid var(--jc-border); vertical-align: middle;
}
.jc-artifact-body tbody tr:nth-child(even) { background: var(--jc-slate); }
.jc-kpi-grid {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px; margin: 12px 0 18px;
}
.jc-kpi-card {
  background: var(--jc-slate); border: 1px solid var(--jc-border);
  border-top: 3px solid var(--jc-teal); border-radius: 10px; padding: 14px 16px;
}
.jc-badge {
  display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600;
}
.jc-badge-ok { background: var(--jc-green-pale); color: var(--jc-green); }
.jc-badge-warn { background: var(--jc-amber-pale); color: var(--jc-amber); }
.jc-badge-danger { background: var(--jc-red-pale); color: var(--jc-red); }
.jc-artifact-footer {
  margin-top: 16px; font-size: 11px; color: var(--jc-muted);
  display: flex; justify-content: space-between; border-top: 1px solid var(--jc-border); padding-top: 10px;
}
@media print {
  html, body { background: #FFFFFF; }
  .jc-artifact-shell { max-width: 100%; padding: 0; }
  .jc-artifact-header, .jc-artifact-body { box-shadow: none; break-inside: avoid; }
  .jc-artifact-header { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
}
""".strip()


def _redact_text(value: str) -> str:
    try:
        from app.services.xiaoju_tools import redact
        return redact(value)
    except Exception:
        return value


def _normalize_for_check(value: str) -> str:
    """解码 HTML 实体并去除不可见控制字符，防止空白/实体拆分绕过协议检测。"""
    decoded = unescape(str(value or ""))
    return re.sub(r"[\x00-\x1f\x7f]+", "", decoded)


def _sanitize_css(css_text: str, warnings: list[str]) -> str:
    """清洗内联 CSS 或 <style> 块：禁止 @import、expression、behavior 与外部 URL。"""
    cleaned = _normalize_for_check(css_text)
    # 剔除 CSS 注释防止注释插桩绕过（如 j/*x*/avascript:）
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.S)
    for pat in _DANGEROUS_CSS_PATTERNS:
        if pat.search(cleaned):
            warnings.append("已移除 CSS 中的危险表达式或外部导入指令")
            cleaned = pat.sub("/* blocked */", cleaned)

    def _check_url(match: re.Match) -> str:
        target = match.group(2).strip()
        if _SAFE_DATA_IMAGE_RE.match(target):
            return f"url('{target}')"
        warnings.append("已拦截 CSS 中的外部或非安全资源链接")
        return "none"

    cleaned = _CSS_URL_RE.sub(_check_url, cleaned)
    # 兜底清除任何残留的 http:// https://
    if re.search(r"https?://", cleaned, re.I):
        warnings.append("已清除 CSS 中的外链 URL")
        cleaned = re.sub(r"https?://[^\s;'\")]+", "", cleaned, flags=re.I)
    return cleaned


def _strip_js_comments(code: str) -> str:
    """去除 JS 块注释与行注释（保留字符串内容），便于准确检测协议相对 URL 与危险调用。"""
    no_block = re.sub(r"/\*.*?\*/", " ", code, flags=re.S)
    # 仅去除行首或空白后的 // 注释，不误删引号内内容
    return re.sub(r"(?m)(?:^|(?<=\s))//[^\n]*$", "", no_block)


def _is_safe_js(code: str, warnings: list[str]) -> bool:
    """严格审计内联脚本或事件处理代码，仅放行纯本地安全 DOM 交互。"""
    raw = _normalize_for_check(code)
    if not raw.strip():
        return True
    if "</script" in raw.lower():
        warnings.append("已拦截包含闭合标签注入的脚本")
        return False
    stripped = _strip_js_comments(raw)
    # 同时检查原始规范文本和去注释文本
    for label, pattern in _DANGEROUS_JS_PATTERNS:
        if pattern.search(raw) or pattern.search(stripped):
            warnings.append(f"已拦截危险脚本：{label}")
            return False
    # 禁止字符串拼接规避（如 'fe' + 'tch'、'coo' + 'kie'、'par' + 'ent'）
    deconcat = re.sub(r"""['"`]\s*\+\s*['"`]""", "", stripped)
    for label, pattern in _DANGEROUS_JS_PATTERNS:
        if pattern.search(deconcat):
            warnings.append(f"已拦截拼接混淆脚本：{label}")
            return False
    # 禁止 innerHTML 赋入危险标签或协议
    if re.search(r"innerHTML", stripped, re.I) and re.search(r"<\s*(?:script|iframe|object|embed|img|svg|form|link|meta)|on[a-z]+\s*=", deconcat, re.I):
        warnings.append("已拦截通过 innerHTML 注入危险元素的脚本")
        return False
    return True


def _sanitize_attr(tag: str, name: str, value: str | None, warnings: list[str]) -> tuple[str, str] | None:
    attr = (name or "").strip().lower()
    if not attr or not re.fullmatch(r"[a-z][a-z0-9_:\-]*", attr):
        return None
    val = "" if value is None else str(value)
    norm = _normalize_for_check(val).strip()

    # 1. 事件属性严格过滤
    if attr.startswith("on"):
        if attr not in _SAFE_UI_EVENTS:
            warnings.append(f"已移除潜在 XSS 事件属性 {attr}")
            return None
        if not _is_safe_js(norm, warnings):
            warnings.append(f"已移除不安全的内联事件 {attr}")
            return None
        return attr, norm

    # 2. URL 类属性严格封堵外链和危险协议
    if attr in _URL_ATTRS:
        compact = re.sub(r"\s+", "", norm)
        if tag == "img" and attr == "src":
            if _SAFE_DATA_IMAGE_RE.match(compact):
                return attr, compact
            warnings.append("已移除图片外链或非位图 Data URI")
            return None
        if tag == "a" and attr == "href":
            if _SAFE_HASH_HREF_RE.match(compact):
                return attr, compact
            warnings.append("已移除外部或非法超链接")
            return None
        # 其他标签一律禁止 URL 类属性
        warnings.append(f"已移除属性 {tag}.{attr}")
        return None

    # 3. 限制 input/button 的 type，禁止密码钓鱼、文件选择与表单提交
    if tag == "input" and attr == "type":
        if norm.lower() not in _SAFE_INPUT_TYPES:
            warnings.append(f"已降级不安全的输入框类型 input[type={norm}]")
            return "type", "text"
        return "type", norm.lower()
    if tag == "button" and attr == "type":
        if norm.lower() not in {"button", "reset"}:
            return "type", "button"
        return "type", norm.lower()
    if attr in {"form", "formmethod", "formtarget", "formenctype", "formnovalidate", "autocomplete"}:
        return None

    # 4. style 内联属性清洗
    if attr == "style":
        safe_css = _sanitize_css(norm, warnings).strip()
        return (attr, safe_css) if safe_css else None

    # 5. 其它普通属性也禁止出现危险协议或外链
    if _EXTERNAL_URL_RE.search(re.sub(r"\s+", "", norm)):
        warnings.append(f"已移除包含外链或危险协议的属性 {attr}")
        return None
    return attr, val


class _SafeHTMLSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.warnings: list[str] = []
        self._drop_depth = 0
        self._in_style = False
        self._in_script = False
        self._script_dropped = False
        self._buf_style: list[str] = []
        self._buf_script: list[str] = []
        self.styles: list[str] = []
        self.scripts: list[str] = []
        self.body_parts: list[str] = []
        self._open_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._drop_depth > 0:
            if t not in _VOID_TAGS and t not in _DROP_SELF_TAGS:
                self._drop_depth += 1
            return

        if t in _DROP_WITH_CONTENT_TAGS:
            self.warnings.append(f"已移除禁止标签 <{t}>")
            self._drop_depth = 1
            return

        if t in _DROP_SELF_TAGS:
            if t in {"meta", "link", "base"}:
                self.warnings.append(f"已移除头部外链或元标签 <{t}>")
            return

        if t not in _ALLOWED_TAGS:
            self.warnings.append(f"已忽略未在白名单中的标签 <{t}>")
            return

        if t == "style":
            self._in_style = True
            self._buf_style = []
            return

        if t == "script":
            attr_names = {(k or "").lower() for k, _ in attrs}
            self._in_script = True
            self._buf_script = []
            # 凡带 src/href 等外链属性的一律整块丢弃
            if attr_names & _URL_ATTRS:
                self.warnings.append("已拦截外链 <script src=...>")
                self._script_dropped = True
            else:
                self._script_dropped = False
            return

        safe_attrs: list[str] = []
        for k, v in attrs:
            cleaned = _sanitize_attr(t, k, v, self.warnings)
            if cleaned is not None:
                ak, av = cleaned
                safe_attrs.append(f'{ak}="{escape(av, quote=True)}"')
        attr_str = (" " + " ".join(safe_attrs)) if safe_attrs else ""
        self.body_parts.append(f"<{t}{attr_str}>")
        if t not in _VOID_TAGS:
            self._open_stack.append(t)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._drop_depth > 0:
            return
        if t in _DROP_WITH_CONTENT_TAGS or t in _DROP_SELF_TAGS:
            if t in _DROP_WITH_CONTENT_TAGS or t in {"meta", "link", "base"}:
                self.warnings.append(f"已移除禁止标签 <{t}/>")
            return
        if t not in _ALLOWED_TAGS or t in {"style", "script"}:
            return
        safe_attrs: list[str] = []
        for k, v in attrs:
            cleaned = _sanitize_attr(t, k, v, self.warnings)
            if cleaned is not None:
                ak, av = cleaned
                safe_attrs.append(f'{ak}="{escape(av, quote=True)}"')
        attr_str = (" " + " ".join(safe_attrs)) if safe_attrs else ""
        self.body_parts.append(f"<{t}{attr_str} />")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._drop_depth > 0:
            if t not in _VOID_TAGS and t not in _DROP_SELF_TAGS:
                self._drop_depth = max(0, self._drop_depth - 1)
            return
        if t == "style" and self._in_style:
            self._in_style = False
            css = _sanitize_css("".join(self._buf_style), self.warnings).strip()
            if css:
                self.styles.append(css)
            self._buf_style = []
            return
        if t == "script" and self._in_script:
            self._in_script = False
            code = "".join(self._buf_script)
            if not self._script_dropped and _is_safe_js(code, self.warnings):
                stripped = code.strip()
                if stripped:
                    self.scripts.append(stripped)
            self._buf_script = []
            self._script_dropped = False
            return
        if t in _DROP_SELF_TAGS or t in _VOID_TAGS or t not in _ALLOWED_TAGS:
            return
        if t in self._open_stack:
            while self._open_stack:
                top = self._open_stack.pop()
                self.body_parts.append(f"</{top}>")
                if top == t:
                    break

    def handle_data(self, data: str) -> None:
        if self._drop_depth > 0:
            return
        if self._in_style:
            self._buf_style.append(data)
            return
        if self._in_script:
            self._buf_script.append(data)
            return
        self.body_parts.append(escape(data, quote=False))

    def handle_entityref(self, name: str) -> None:
        if self._drop_depth > 0:
            return
        token = f"&{name};"
        if self._in_style:
            self._buf_style.append(token)
        elif self._in_script:
            self._buf_script.append(token)
        else:
            self.body_parts.append(token)

    def handle_charref(self, name: str) -> None:
        if self._drop_depth > 0:
            return
        token = f"&#{name};"
        if self._in_style:
            self._buf_style.append(token)
        elif self._in_script:
            self._buf_script.append(token)
        else:
            self.body_parts.append(token)

    def close_remaining(self) -> None:
        while self._open_stack:
            self.body_parts.append(f"</{self._open_stack.pop()}>")


def sanitize_html_with_report(
    raw_html: str,
    *,
    title: str = "",
    subtitle: str = "",
    summary: str = "",
) -> tuple[str, list[str]]:
    """清洗任意 HTML 并封装为带强制 CSP 与企业排版 CSS 的独立安全 HTML 文档。"""
    source = _redact_text(str(raw_html or ""))
    source = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", source)

    parser = _SafeHTMLSanitizer()
    parser.feed(source)
    parser.close()
    parser.close_remaining()

    body_html = "".join(parser.body_parts).strip()
    custom_css = "\n\n".join(parser.styles)
    safe_scripts = "\n".join(f"<script>\n{code}\n</script>" for code in parser.scripts)

    clean_title = _redact_text(str(title or "")).strip()[:120]
    clean_subtitle = _redact_text(str(subtitle or "")).strip()[:160]
    clean_summary = _redact_text(str(summary or "")).strip()[:400]

    header_block = ""
    if clean_title:
        sub_html = f'<p class="jc-artifact-subtitle">{escape(clean_subtitle)}</p>' if clean_subtitle else ""
        sum_html = f'<div class="jc-artifact-summary">{escape(clean_summary)}</div>' if clean_summary else ""
        header_block = (
            '<header class="jc-artifact-header">'
            '<div class="jc-artifact-brand">聚成数智 · 小聚安全交互简报</div>'
            f'<h1 class="jc-artifact-title">{escape(clean_title)}</h1>'
            f"{sub_html}{sum_html}"
            "</header>"
        )

    doc_title = escape(clean_title or "小聚交互简报")
    style_blocks = f"<style>\n{_BASE_ENTERPRISE_CSS}\n</style>"
    if custom_css:
        style_blocks += f"\n<style>\n{custom_css}\n</style>"

    document = (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP_POLICY}">\n'
        f"<title>{doc_title}</title>\n"
        f"{style_blocks}\n"
        "</head>\n"
        "<body>\n"
        '<div class="jc-artifact-shell">\n'
        f"{header_block}\n"
        f'<main class="jc-artifact-body">\n{body_html}\n</main>\n'
        '<footer class="jc-artifact-footer">'
        "<span>聚成数智 / 小聚 · 离线沙箱简报（禁止外传脚本与外部请求）</span>"
        "<span>仅展示当前授权范围数据</span>"
        "</footer>\n"
        "</div>\n"
        f"{safe_scripts}\n"
        "</body>\n"
        "</html>"
    )
    # 去重警告但保留出现顺序
    dedup_warnings = list(dict.fromkeys(parser.warnings))
    return document, dedup_warnings


def sanitize_html(raw_html: str) -> str:
    """对输入 HTML 执行严格安全清洗并注入企业排版 CSS 与强制 CSP 策略头。"""
    doc, _ = sanitize_html_with_report(raw_html)
    return doc


def build_html_artifact(
    title: str,
    html: str,
    subtitle: str = "",
    summary: str = "",
    unverified_currency_check=None,
) -> dict:
    """构建可供小聚前端沙箱渲染的安全交互式 HTML 简报工件。"""
    clean_title = _redact_text(str(title or "")).strip()[:120]
    clean_subtitle = _redact_text(str(subtitle or "")).strip()[:160]
    clean_summary = _redact_text(str(summary or "")).strip()[:400]
    raw_html = str(html or "")

    if not clean_title:
        return {"ok": False, "message": "请提供简报标题"}
    if not raw_html.strip():
        return {"ok": False, "message": "请提供简报 HTML 内容"}
    if len(raw_html) > MAX_HTML_CHARS:
        return {"ok": False, "message": f"HTML 内容超过 {MAX_HTML_CHARS} 字上限，请精简后再生成"}

    if callable(unverified_currency_check):
        payload_for_check = {"title": clean_title, "subtitle": clean_subtitle, "summary": clean_summary, "html": raw_html}
        if unverified_currency_check(payload_for_check):
            return {"ok": False, "message": "附件未注明金额单位。请删除自加的币种、元或万元等单位，保留原始数值，重新生成。"}

    safe_html, warnings = sanitize_html_with_report(
        raw_html,
        title=clean_title,
        subtitle=clean_subtitle,
        summary=clean_summary,
    )
    artifact = {
        "id": f"art_{secrets.token_hex(6)}",
        "type": "html",
        "title": clean_title,
        "subtitle": clean_subtitle,
        "summary": clean_summary,
        "html": safe_html,
        "csp": CSP_POLICY,
        "sanitized_warnings": warnings,
    }
    return {
        "ok": True,
        "rendered": True,
        "artifact_id": artifact["id"],
        "artifact": artifact,
        "warnings": warnings,
        "message": f"已生成安全交互式简报《{clean_title}》",
    }
