"""商务级多版式 16:9 PPTX 生成引擎（纯原生 python-pptx，无外网依赖）。

支持高管封面页、自动目录页、KPI 指标卡片页、左右双栏对比页、斑马纹数据表页、
原生柱状/折线/饼图页、风险与行动项页、可点击参考出处页，并可自动将本轮会话的
可视化图表与结构化表格工件融入幻灯片。
"""
from __future__ import annotations

import io
import math
import re
import unicodedata
from datetime import date

from app.core.response import bad_request

# 16:9 画布尺寸（单位：pt，960 x 540 pt = 13.333 x 7.5 in）
SLIDE_W = 960
SLIDE_H = 540
MARGIN_X = 52
CONTENT_W = SLIDE_W - MARGIN_X * 2
FOOTER_Y = 506
BODY_BOTTOM = 492
MAX_SLIDES = 100

# 商务高管配色（深蓝 + 青绿）
NAVY = "0F2747"
NAVY_MID = "17376A"
NAVY_SOFT = "254E85"
TEAL = "087970"
TEAL_LIGHT = "48CBB8"
TEAL_PALE = "E8F7F4"
BLUE_PALE = "EDF3FA"
SLATE_BG = "F5F8FC"
BORDER = "D5E0EC"
INK = "1E2D40"
MUTED = "52667D"
WHITE = "FFFFFF"
COVER_SUB = "CBE3F4"
AMBER = "B8650A"
AMBER_PALE = "FEF6E7"
RED = "B42318"
RED_PALE = "FDEEEC"
GREEN = "0E7C5B"
GREEN_PALE = "E9F8F1"

CHART_PALETTE = ("17376A", "087970", "3B82F6", "D97706", "6366F1", "0EA5E9", "E11D48", "10B981")

FONT_PRIMARY = "Noto Sans CJK SC"
FONT_FALLBACK = "微软雅黑"

_RISK_HEADING_RE = re.compile(r"风险|行动|待办|待核实|后续|整改|排期|里程碑|下一步|预警|阻塞")
_RISK_ITEM_RE = re.compile(r"风险|逾期|超期|受阻|高危|缺口|延期|待核实|异常|隐患|警告|不足|违约")
_ALERT_HIGH_RE = re.compile(r"(?<!无)(?<!未)(?<!零)(?:逾期|超期|高风险|严重|受阻|已退回|已拒绝|失败|异常|违约|欠款)")
_ALERT_WARN_RE = re.compile(r"(?<!无)(?<!未)(?:预警|中风险|临期|待核实|待处理|延迟|滞后|未反馈|关注)")

VALID_LAYOUTS = frozenset({"default", "two_col", "kpi", "table", "chart", "risk"})


def _clean(value) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", str(value if value is not None else ""))
    return " ".join(text.split())


def _wrap(text: str, width: float) -> list[str]:
    """按东亚全角/拉丁半角宽度估算换行，留出跨平台字体替换余量。"""
    text = _clean(text)
    if not text:
        return [""]
    limit = max(4.0, float(width))
    lines: list[str] = []
    row = ""
    used = 0.0
    for ch in text:
        unit = 1.0 if unicodedata.east_asian_width(ch) in "WFA" or ch in "MWwm" else 0.65
        if row and used + unit > limit:
            lines.append(row)
            row = ""
            used = 0.0
        row += ch
        used += unit
    lines.append(row)
    return lines


def _clamp_box(x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
    """严格钳制任意元素边界，确保绝不超出 16:9 画布范围。"""
    cx = max(0.0, min(float(x), SLIDE_W - 2.0))
    cy = max(0.0, min(float(y), SLIDE_H - 2.0))
    cw = max(2.0, min(float(w), SLIDE_W - cx))
    ch = max(2.0, min(float(h), SLIDE_H - cy))
    return cx, cy, cw, ch


def _tone_colors(tone: str | None) -> tuple[str, str, str]:
    """返回 (强调色, 浅底色, 数值文字色)。"""
    t = (tone or "default").lower()
    if t in {"up", "success", "good"}:
        return GREEN, GREEN_PALE, GREEN
    if t in {"warn", "warning", "amber"}:
        return AMBER, AMBER_PALE, AMBER
    if t in {"down", "danger", "red"}:
        return RED, RED_PALE, RED
    return TEAL, TEAL_PALE, NAVY


def _is_valid_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _chart_kind(chart_spec: dict, rows: list[list]) -> str | None:
    if not rows:
        return None
    kind = str(chart_spec.get("chartType") or "bar").lower()
    if kind not in {"bar", "line", "pie", "horizontal_bar"}:
        kind = "bar"
    series = chart_spec.get("series") or []
    vals = [v for row in rows for v in row[1:]]
    if not any(_is_valid_number(v) for v in vals):
        return None
    if kind == "pie":
        if len(series) != 1 or not all(v is None or (_is_valid_number(v) and v >= 0) for v in vals) or not any(
                _is_valid_number(v) and v > 0 for v in vals):
            return "bar"
    return kind


def _normalize_sections(sections) -> list[dict]:
    """兼容旧版 [(heading, points)] 元组列表与新版结构化 dict 列表。"""
    normalized: list[dict] = []
    for item in sections or []:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            heading = _clean(item[0])
            points = [_clean(p) for p in (item[1] or []) if _clean(p)]
            normalized.append({"heading": heading, "points": points, "layout": "default"})
        elif isinstance(item, dict):
            heading = _clean(item.get("heading"))
            points = [_clean(p) for p in (item.get("points") or []) if _clean(p)]
            layout = str(item.get("layout") or "default").lower()
            if layout not in VALID_LAYOUTS:
                layout = "default"
            entry: dict = {"heading": heading, "points": points, "layout": layout}
            if item.get("kpis"):
                entry["kpis"] = [
                    {
                        "label": _clean(k.get("label")),
                        "value": _clean(k.get("value")),
                        "note": _clean(k.get("note", "")),
                        "tone": str(k.get("tone") or "default"),
                    }
                    for k in item["kpis"]
                    if isinstance(k, dict) and _clean(k.get("label")) and _clean(k.get("value"))
                ]
            if isinstance(item.get("table"), dict):
                tbl = item["table"]
                headers = [_clean(h) for h in (tbl.get("headers") or [])]
                rows = [[_clean(c) for c in row] for row in (tbl.get("rows") or []) if isinstance(row, (list, tuple))]
                if headers:
                    entry["table"] = {"headers": headers, "rows": rows}
            if isinstance(item.get("chart"), dict):
                entry["chart"] = item["chart"]
            if item.get("left_title"):
                entry["left_title"] = _clean(item["left_title"])
            if item.get("right_title"):
                entry["right_title"] = _clean(item["right_title"])
            if item.get("right_points"):
                entry["right_points"] = [_clean(p) for p in item["right_points"] if _clean(p)]
            normalized.append(entry)
    return normalized


class _DeckBuilder:
    def __init__(self, title: str, subtitle: str = ""):
        from pptx import Presentation
        from pptx.util import Pt

        self.title = _clean(title) or "工作汇报"
        self.subtitle = _clean(subtitle)
        self.deck = Presentation()
        self.deck.slide_width = Pt(SLIDE_W)
        self.deck.slide_height = Pt(SLIDE_H)
        self.deck.core_properties.title = self.title
        self.deck.core_properties.author = "聚成数智 / 小聚"
        self._apply_theme_fonts()

    def _apply_theme_fonts(self) -> None:
        """在主题 fontScheme 中绑定中文字体，兼顾 Linux Noto 与 Windows 微软雅黑。"""
        from lxml import etree

        try:
            master = self.deck.slide_masters[0]
            for rel in master.part.rels.values():
                if "theme" in rel.reltype:
                    root = etree.fromstring(rel.target_part.blob)
                    ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
                    for tag in ("majorFont", "minorFont"):
                        node = root.find(f".//{ns}{tag}")
                        if node is None:
                            continue
                        ea = node.find(f"{ns}ea")
                        if ea is not None:
                            ea.set("typeface", FONT_PRIMARY)
                        latin = node.find(f"{ns}latin")
                        if latin is not None:
                            latin.set("typeface", FONT_PRIMARY)
                        cs = node.find(f"{ns}cs")
                        if cs is not None:
                            cs.set("typeface", FONT_FALLBACK)
                        for font_el in node.findall(f"{ns}font"):
                            if font_el.get("script") in {"Hans", "Hant"}:
                                font_el.set("typeface", FONT_FALLBACK)
                    rel.target_part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
                    break
        except Exception:
            # 主题结构异常时不阻塞幻灯片正文生成
            pass

    def _set_run_font(self, run, size: float, color: str, *, bold: bool = False, url: str | None = None) -> None:
        from pptx.dml.color import RGBColor
        from pptx.oxml.xmlchemy import OxmlElement
        from pptx.util import Pt

        run.font.name = FONT_PRIMARY
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = RGBColor.from_string(color)
        rpr = run._r.get_or_add_rPr()
        for existing in list(rpr):
            if existing.tag.endswith(("}ea", "}cs")):
                rpr.remove(existing)
        ea = OxmlElement("a:ea")
        ea.set("typeface", FONT_PRIMARY)
        rpr.append(ea)
        cs = OxmlElement("a:cs")
        cs.set("typeface", FONT_FALLBACK)
        rpr.append(cs)
        if url:
            run.hyperlink.address = url

    def _new_slide(self, bg_color: str = WHITE):
        from pptx.dml.color import RGBColor

        if len(self.deck.slides) >= MAX_SLIDES:
            raise bad_request("演示内容超过 100 页，请精简或分批输出")
        slide = self.deck.slides.add_slide(self.deck.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor.from_string(bg_color)
        return slide

    def _rect(self, slide, x: float, y: float, w: float, h: float, fill_color: str, *,
              rounded: bool = False, line_color: str | None = None, line_pt: float = 0.75):
        from pptx.dml.color import RGBColor
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.util import Pt

        cx, cy, cw, ch = _clamp_box(x, y, w, h)
        kind = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
        shape = slide.shapes.add_shape(kind, Pt(cx), Pt(cy), Pt(cw), Pt(ch))
        if rounded:
            try:
                shape.adjustments[0] = 0.08
            except Exception:
                pass
        shape.fill.solid()
        shape.fill.fore_color.rgb = RGBColor.from_string(fill_color)
        if line_color:
            shape.line.color.rgb = RGBColor.from_string(line_color)
            shape.line.width = Pt(line_pt)
        else:
            shape.line.fill.background()
        return shape

    def _label(self, slide, x: float, y: float, w: float, text: str, size: float, color: str, *,
               bold: bool = False, url: str | None = None, align: str = "left", h: float | None = None):
        from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
        from pptx.util import Pt

        est_h = h if h is not None else max(size * 1.45, size + 6)
        cx, cy, cw, ch = _clamp_box(x, y, w, est_h)
        shape = slide.shapes.add_textbox(Pt(cx), Pt(cy), Pt(cw), Pt(ch))
        frame = shape.text_frame
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.vertical_anchor = MSO_ANCHOR.TOP
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        frame.word_wrap = False
        para = frame.paragraphs[0]
        para.alignment = {"center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}.get(align, PP_ALIGN.LEFT)
        run = para.add_run()
        run.text = text
        self._set_run_font(run, size, color, bold=bold, url=url)
        return shape

    def _add_chrome(self, slide, tag: str, heading: str, *, continuation: bool = False) -> float:
        """统一商务内容页顶栏、标题区、分隔线和底栏，返回正文起始 Y 坐标。"""
        # 顶部细装饰条
        self._rect(slide, 0, 0, SLIDE_W, 4, NAVY)
        self._rect(slide, 0, 0, 180, 4, TEAL)
        # 章节标签胶囊与页码
        tag_text = tag + ("   /   续" if continuation else "")
        self._rect(slide, MARGIN_X, 24, 6, 16, TEAL)
        self._label(slide, MARGIN_X + 14, 22, 520, tag_text, 12, TEAL, bold=True)
        # 右上页码徽章
        page_num = f"{len(self.deck.slides):02d}"
        self._rect(slide, SLIDE_W - MARGIN_X - 42, 20, 42, 22, BLUE_PALE, rounded=True)
        self._label(slide, SLIDE_W - MARGIN_X - 42, 23, 42, page_num, 11, NAVY_MID, bold=True, align="center", h=18)

        # 标题（自动防溢出换行）
        title_size = 24 if len(heading) <= 34 else 20
        lines = _wrap(heading, (CONTENT_W - 20) / title_size)[:2]
        y = 50.0
        for part in lines:
            self._label(slide, MARGIN_X, y, CONTENT_W, part, title_size, NAVY, bold=True)
            y += title_size * 1.38
        # 分隔线
        self._rect(slide, MARGIN_X, y + 6, CONTENT_W, 1.5, BORDER)
        self._rect(slide, MARGIN_X, y + 6, 84, 2.0, TEAL)
        # 底部统一页脚（确保 y + h <= 540）
        self._rect(slide, MARGIN_X, 500, CONTENT_W, 0.75, BORDER)
        self._label(slide, MARGIN_X, FOOTER_Y, 340, "聚成数智    /    小聚", 10, MUTED, h=18)
        self._label(slide, SLIDE_W - MARGIN_X - 300, FOOTER_Y, 300, self.title[:28], 10, MUTED, align="right", h=18)
        return y + 22.0

    # ------------------------------------------------------------------ 封面页
    def add_cover(self, section_count: int, data_slide_count: int = 0) -> None:
        slide = self._new_slide(NAVY)
        # 右侧商务几何层次装饰
        self._rect(slide, 700, 0, 260, SLIDE_H, NAVY_MID)
        self._rect(slide, 748, 0, 212, SLIDE_H, NAVY_SOFT)
        self._rect(slide, 700, 0, 8, SLIDE_H, TEAL_LIGHT)
        # 装饰几何条块
        self._rect(slide, 780, 72, 130, 8, TEAL_LIGHT)
        self._rect(slide, 780, 92, 86, 4, COVER_SUB)
        self._rect(slide, 780, 410, 130, 68, NAVY_MID, rounded=True)
        self._label(slide, 796, 422, 100, "汇报概览", 11, TEAL_LIGHT, bold=True)
        overview = f"{section_count:02d} 个核心章节" + (f" · {data_slide_count} 项图表" if data_slide_count else "")
        self._label(slide, 796, 444, 106, overview, 11, WHITE)

        # 左上品牌标
        self._rect(slide, MARGIN_X, 50, 32, 4, TEAL_LIGHT)
        self._label(slide, MARGIN_X, 64, 460, "聚成数智   /   小聚", 14, COVER_SUB, bold=True)

        # 主标题与副标题（垂直居中在主内容区）
        title_size = 38 if len(self.title) <= 22 else (32 if len(self.title) <= 38 else 26)
        max_chars = max(12, int(600 / title_size))
        title_lines = _wrap(self.title, max_chars)[:4]
        sub_lines = _wrap(self.subtitle, 34)[:3] if self.subtitle else []
        block_h = len(title_lines) * title_size * 1.42 + (len(sub_lines) * 26 + 14 if sub_lines else 0)
        top = max(130.0, 255.0 - block_h / 2)
        for part in title_lines:
            self._label(slide, MARGIN_X, top, 620, part, title_size, WHITE, bold=True)
            top += title_size * 1.42
        if sub_lines:
            top += 10
            for part in sub_lines:
                self._label(slide, MARGIN_X, top, 610, part, 16, COVER_SUB)
                top += 25

        # 底部元信息带
        self._rect(slide, MARGIN_X, 452, 600, 1.5, NAVY_SOFT)
        self._rect(slide, MARGIN_X, 452, 90, 2.0, TEAL_LIGHT)
        self._label(slide, MARGIN_X, 468, 220, f"{section_count:02d}   章节内容", 13, COVER_SUB)
        self._label(slide, MARGIN_X + 220, 468, 260, date.today().isoformat(), 13, COVER_SUB)

    # ------------------------------------------------------------------ 自动目录页
    def add_toc(self, headings: list[str]) -> None:
        if not headings:
            return
        per_page = 10
        for offset in range(0, len(headings), per_page):
            chunk = headings[offset:offset + per_page]
            slide = self._new_slide()
            y_start = self._add_chrome(slide, "目录导航", "汇报目录", continuation=offset > 0)
            two_cols = len(chunk) > 5
            col_w = (CONTENT_W - 28) / 2 if two_cols else CONTENT_W
            rows_per_col = math.ceil(len(chunk) / 2) if two_cols else len(chunk)
            card_h = min(64.0, (BODY_BOTTOM - y_start - (rows_per_col - 1) * 12) / max(1, rows_per_col))
            for idx, text in enumerate(chunk):
                global_no = offset + idx + 1
                col = idx // rows_per_col if two_cols else 0
                row = idx % rows_per_col if two_cols else idx
                cx = MARGIN_X + col * (col_w + 28)
                cy = y_start + row * (card_h + 12)
                self._rect(slide, cx, cy, col_w, card_h, SLATE_BG, rounded=True, line_color=BORDER)
                # 序号徽章
                self._rect(slide, cx + 14, cy + (card_h - 30) / 2, 34, 30, NAVY_MID, rounded=True)
                self._label(slide, cx + 14, cy + (card_h - 20) / 2, 34, f"{global_no:02d}", 13, WHITE,
                            bold=True, align="center", h=20)
                max_c = max(12, int((col_w - 70) / 16))
                wrapped = _wrap(text, max_c)[:2]
                ty = cy + (card_h - len(wrapped) * 20) / 2
                for line in wrapped:
                    self._label(slide, cx + 60, ty, col_w - 72, line, 15, INK, bold=True, h=22)
                    ty += 20

    # ------------------------------------------------------------------ KPI 指标卡片页
    def _draw_kpi_cards(self, slide, kpis: list[dict], y_start: float, card_h: float = 118.0) -> float:
        """在指定 Y 坐标绘制一行或多行圆角 KPI 卡片，返回下方可用 Y 坐标。"""
        if not kpis:
            return y_start
        per_row = min(4, len(kpis)) if len(kpis) <= 4 else 3
        gap = 16.0
        y = y_start
        for row_idx in range(0, len(kpis), per_row):
            batch = kpis[row_idx:row_idx + per_row]
            cols = len(batch)
            card_w = (CONTENT_W - gap * (cols - 1)) / cols
            for i, item in enumerate(batch):
                accent, pale, val_color = _tone_colors(item.get("tone"))
                cx = MARGIN_X + i * (card_w + gap)
                self._rect(slide, cx, y, card_w, card_h, WHITE, rounded=True, line_color=BORDER, line_pt=1.0)
                self._rect(slide, cx + 1, y + 1, card_w - 2, 6, accent)
                # 指标名称
                label_lines = _wrap(item["label"], max(8, int((card_w - 28) / 13)))[:2]
                self._label(slide, cx + 16, y + 18, card_w - 32, label_lines[0], 13, MUTED, bold=True, h=20)
                # 指标大数值
                val_text = item["value"]
                val_size = 28 if len(val_text) <= 9 else (22 if len(val_text) <= 15 else 17)
                self._label(slide, cx + 16, y + 46, card_w - 32, val_text[:28], val_size, val_color, bold=True,
                            h=val_size * 1.4)
                # 可选备注
                note = item.get("note") or ""
                if note and card_h >= 102:
                    self._rect(slide, cx + 14, y + card_h - 30, card_w - 28, 20, pale, rounded=True)
                    note_line = _wrap(note, max(10, int((card_w - 40) / 11)))[0]
                    self._label(slide, cx + 20, y + card_h - 27, card_w - 40, note_line, 10.5, accent, h=16)
            y += card_h + 16
        return y

    def add_kpi_slide(self, tag: str, heading: str, kpis: list[dict], points: list[str] | None = None) -> None:
        if not kpis:
            self.add_default_section(tag, heading, points or [])
            return
        # 超过 6 个 KPI 分页展示
        for idx in range(0, len(kpis), 6):
            batch = kpis[idx:idx + 6]
            slide = self._new_slide()
            y = self._add_chrome(slide, tag, heading, continuation=idx > 0)
            has_points = bool(points) and idx + 6 >= len(kpis)
            card_h = 114.0 if (has_points or len(batch) > 3) else 156.0
            y = self._draw_kpi_cards(slide, batch, y + 4, card_h=card_h)
            if has_points:
                self._flow_points(slide, tag, heading, points or [], y + 4)

    # ------------------------------------------------------------------ 标准要点页（支持续页）
    def _flow_points(self, slide, tag: str, heading: str, points: list[str], y: float, *,
                     risk_style: bool = False) -> None:
        """流式绘制要点，自动防溢出分页。"""
        line_h = 24.0
        max_chars = 41 if not risk_style else 39
        for number, point in enumerate(points, 1):
            lines = _wrap(point, max_chars)
            need = min(len(lines), 5) * line_h + (22 if risk_style else 14)
            if y + need > BODY_BOTTOM:
                slide = self._new_slide()
                y = self._add_chrome(slide, tag, heading, continuation=True)
            if risk_style:
                is_risk = bool(_RISK_ITEM_RE.search(point))
                accent = AMBER if is_risk else TEAL
                bg = AMBER_PALE if is_risk else SLATE_BG
                badge = "风险" if is_risk else f"行动 {number:02d}"
                # 计算本页能放多少行，超长要点分块续页
                pos = 0
                while pos < len(lines):
                    avail_lines = max(1, int((BODY_BOTTOM - y - 20) // line_h))
                    chunk = lines[pos:pos + avail_lines]
                    box_h = len(chunk) * line_h + 16
                    self._rect(slide, MARGIN_X, y, CONTENT_W, box_h, bg, rounded=True, line_color=BORDER)
                    self._rect(slide, MARGIN_X, y, 6, box_h, accent)
                    if pos == 0:
                        self._rect(slide, MARGIN_X + 16, y + 8, 62, 22, accent, rounded=True)
                        self._label(slide, MARGIN_X + 16, y + 11, 62, badge, 10.5, WHITE, bold=True, align="center", h=18)
                    ty = y + 8
                    for part in chunk:
                        self._label(slide, MARGIN_X + 90, ty, CONTENT_W - 104, part, 15.5, INK, h=22)
                        ty += line_h
                    y += box_h + 10
                    pos += len(chunk)
                    if pos < len(lines):
                        slide = self._new_slide()
                        y = self._add_chrome(slide, tag, heading, continuation=True)
            else:
                # 序号小徽章
                self._rect(slide, MARGIN_X, y + 1, 34, 24, TEAL_PALE, rounded=True)
                self._label(slide, MARGIN_X, y + 4, 34, f"{number:02d}", 12, TEAL, bold=True, align="center", h=18)
                for part in lines:
                    if y + line_h > BODY_BOTTOM:
                        slide = self._new_slide()
                        y = self._add_chrome(slide, tag, heading, continuation=True)
                    self._label(slide, MARGIN_X + 48, y, CONTENT_W - 52, part, 16.5, INK, h=24)
                    y += line_h
                y += 12

    def add_default_section(self, tag: str, heading: str, points: list[str], *, risk_style: bool = False) -> None:
        slide = self._new_slide()
        y = self._add_chrome(slide, tag, heading, continuation=False)
        if not points:
            self._label(slide, MARGIN_X, y + 10, CONTENT_W, "本节暂无补充文字要点。", 15, MUTED)
            return
        self._flow_points(slide, tag, heading, points, y, risk_style=risk_style)

    # ------------------------------------------------------------------ 左右双栏对比页
    def add_two_col_section(self, tag: str, heading: str, left_points: list[str], right_points: list[str], *,
                            left_title: str = "核心要点（一）", right_title: str = "核心要点（二）") -> None:
        col_gap = 24.0
        col_w = (CONTENT_W - col_gap) / 2
        line_h = 22.0
        max_chars = max(14, int((col_w - 48) / 14.5))

        def paginate(items: list[str], max_h: float) -> list[list[tuple[int, list[str]]]]:
            pages: list[list[tuple[int, list[str]]]] = []
            cur: list[tuple[int, list[str]]] = []
            used = 0.0
            for idx, text in enumerate(items, 1):
                wrapped = _wrap(text, max_chars)
                # 极长单条按可用行切分
                pos = 0
                while pos < len(wrapped):
                    avail = max(1, int((max_h - used - 10) // line_h))
                    if used > 0 and avail < 2:
                        pages.append(cur)
                        cur = []
                        used = 0.0
                        avail = max(1, int((max_h - 10) // line_h))
                    chunk = wrapped[pos:pos + avail]
                    cur.append((idx if pos == 0 else 0, chunk))
                    used += len(chunk) * line_h + 10
                    pos += len(chunk)
                    if pos < len(wrapped):
                        pages.append(cur)
                        cur = []
                        used = 0.0
            if cur or not pages:
                pages.append(cur)
            return pages

        max_body_h = BODY_BOTTOM - 156.0
        l_pages = paginate(left_points, max_body_h)
        r_pages = paginate(right_points, max_body_h)
        total_pages = max(len(l_pages), len(r_pages))

        for page_i in range(total_pages):
            slide = self._new_slide()
            y = self._add_chrome(slide, tag, heading, continuation=page_i > 0)
            card_h = BODY_BOTTOM - y
            for col_i, (col_title, accent, items) in enumerate((
                (left_title, NAVY_MID, l_pages[page_i] if page_i < len(l_pages) else []),
                (right_title, TEAL, r_pages[page_i] if page_i < len(r_pages) else []),
            )):
                cx = MARGIN_X + col_i * (col_w + col_gap)
                self._rect(slide, cx, y, col_w, card_h, SLATE_BG, rounded=True, line_color=BORDER)
                self._rect(slide, cx, y, col_w, 36, accent)
                self._label(slide, cx + 16, y + 8, col_w - 32, col_title, 14, WHITE, bold=True, h=22)
                ty = y + 48
                for num, lines in items:
                    if num:
                        self._rect(slide, cx + 14, ty + 2, 22, 20, WHITE, rounded=True, line_color=accent)
                        self._label(slide, cx + 14, ty + 4, 22, str(num), 10.5, accent, bold=True, align="center", h=16)
                    for part in lines:
                        if ty + line_h > BODY_BOTTOM - 6:
                            break
                        self._label(slide, cx + 44, ty, col_w - 56, part, 14, INK, h=20)
                        ty += line_h
                    ty += 8

    # ------------------------------------------------------------------ 斑马纹数据表页
    def add_table_slide(self, tag: str, heading: str, headers: list[str], rows: list[list], *,
                        kpis: list[dict] | None = None, subtitle: str = "") -> None:
        from pptx.dml.color import RGBColor
        from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
        from pptx.util import Pt

        if not headers:
            return
        max_cols = min(len(headers), 10)
        vis_headers = [_clean(h)[:28] for h in headers[:max_cols]]
        vis_rows = [[_clean(row[c])[:80] if c < len(row) else "" for c in range(max_cols)] for row in (rows or [])]

        # 依据是否携带顶部 KPI 条决定每页行数，保证表格严格不越界
        compact_kpis = (kpis or [])[:4]
        rows_per_page = 7 if compact_kpis else 9
        total_chunks = max(1, math.ceil(len(vis_rows) / rows_per_page)) if vis_rows else 1

        for page_i in range(total_chunks):
            chunk = vis_rows[page_i * rows_per_page:(page_i + 1) * rows_per_page]
            slide = self._new_slide()
            y = self._add_chrome(slide, tag, heading, continuation=page_i > 0)
            if subtitle and page_i == 0:
                self._label(slide, MARGIN_X, y - 6, CONTENT_W, subtitle[:90], 11.5, MUTED, h=18)
                y += 16
            if compact_kpis and page_i == 0:
                y = self._draw_kpi_cards(slide, compact_kpis, y, card_h=78.0) - 4

            row_count = 1 + len(chunk)
            avail_h = max(80.0, BODY_BOTTOM - y - 4)
            row_h = min(36.0, avail_h / max(1, row_count))
            tbl_h = row_h * row_count
            cx, cy, cw, ch = _clamp_box(MARGIN_X, y, CONTENT_W, tbl_h)
            table_shape = slide.shapes.add_table(row_count, max_cols, Pt(cx), Pt(cy), Pt(cw), Pt(ch))
            table = table_shape.table

            # 按内容长度动态分配列宽
            col_weights = []
            for c in range(max_cols):
                sample_lens = [len(vis_headers[c])] + [len(r[c]) for r in chunk[:8]]
                col_weights.append(max(6, min(28, max(sample_lens))))
            total_w = sum(col_weights)
            for c, weight in enumerate(col_weights):
                table.columns[c].width = Pt(cw * weight / total_w)

            # 写入表头与斑马纹数据行
            for r_idx, row_vals in enumerate([vis_headers, *chunk]):
                table.rows[r_idx].height = Pt(row_h)
                is_header = r_idx == 0
                for c_idx, val in enumerate(row_vals):
                    cell = table.cell(r_idx, c_idx)
                    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                    cell.margin_left = Pt(6)
                    cell.margin_right = Pt(6)
                    cell.margin_top = Pt(3)
                    cell.margin_bottom = Pt(3)
                    cell.fill.solid()

                    text_color = WHITE if is_header else INK
                    bold_cell = is_header
                    if is_header:
                        cell.fill.fore_color.rgb = RGBColor.from_string(NAVY_MID)
                    else:
                        if _ALERT_HIGH_RE.search(val):
                            cell.fill.fore_color.rgb = RGBColor.from_string(RED_PALE)
                            text_color = RED
                            bold_cell = True
                        elif _ALERT_WARN_RE.search(val):
                            cell.fill.fore_color.rgb = RGBColor.from_string(AMBER_PALE)
                            text_color = AMBER
                            bold_cell = True
                        else:
                            cell.fill.fore_color.rgb = RGBColor.from_string(BLUE_PALE if r_idx % 2 == 0 else WHITE)

                    para = cell.text_frame.paragraphs[0]
                    is_num_text = bool(re.fullmatch(r"[+-]?[\d,]+(?:\.\d+)?%?", val))
                    para.alignment = PP_ALIGN.CENTER if is_header else (PP_ALIGN.RIGHT if is_num_text else PP_ALIGN.LEFT)
                    run = para.add_run()
                    run.text = val
                    font_size = 11.5 if is_header else (11.0 if max_cols <= 6 else 9.5)
                    self._set_run_font(run, font_size, text_color, bold=bold_cell)

    # ------------------------------------------------------------------ 原生 python-pptx 图表页
    def add_chart_slide(self, tag: str, heading: str, chart_spec: dict, *,
                        points: list[str] | None = None, subtitle: str = "") -> None:
        from pptx.chart.data import CategoryChartData
        from pptx.dml.color import RGBColor
        from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
        from pptx.util import Pt

        categories = [_clean(c)[:36] for c in (chart_spec.get("categories") or [])][:30]
        raw_series = [s for s in (chart_spec.get("series") or []) if isinstance(s, dict)][:8]
        unit = _clean(chart_spec.get("unit") or "")
        rows = [
            [cat, *[
                (s.get("data")[i] if i < len(s.get("data") or []) and _is_valid_number(s.get("data")[i]) else None)
                for s in raw_series
            ]]
            for i, cat in enumerate(categories)
        ]
        kind = _chart_kind(chart_spec, rows)
        if not kind or not categories or not raw_series:
            # 无有效数值图表时安全降级为要点页或表格页
            headers = ["类别", *[_clean(s.get("name") or "数值") for s in raw_series]]
            if raw_series and categories:
                self.add_table_slide(tag, heading, headers, rows, subtitle=subtitle)
            elif points:
                self.add_default_section(tag, heading, points)
            return

        slide = self._new_slide()
        y = self._add_chrome(slide, tag, heading, continuation=False)
        meta_parts = [p for p in (subtitle, f"单位：{unit}" if unit else "") if p]
        if meta_parts:
            self._label(slide, MARGIN_X, y - 6, CONTENT_W, "  ·  ".join(meta_parts)[:100], 11.5, MUTED, h=18)
            y += 16

        has_insights = bool(points)
        chart_w = CONTENT_W * 0.60 if has_insights else CONTENT_W
        chart_h = BODY_BOTTOM - y - 4
        cx, cy, cw, ch = _clamp_box(MARGIN_X, y, chart_w, chart_h)

        # 图表外层浅框背景
        self._rect(slide, cx, cy, cw, ch, WHITE, rounded=True, line_color=BORDER)

        data = CategoryChartData()
        data.categories = categories
        for s in raw_series:
            sname = _clean(s.get("name") or "系列") + (f"（{unit}）" if unit else "")
            vals = [
                (float(s["data"][i]) if i < len(s.get("data") or []) and _is_valid_number(s["data"][i]) else None)
                for i in range(len(categories))
            ]
            data.add_series(sname, vals)

        chart_type_map = {
            "bar": XL_CHART_TYPE.COLUMN_CLUSTERED,
            "horizontal_bar": XL_CHART_TYPE.BAR_CLUSTERED,
            "line": XL_CHART_TYPE.LINE_MARKERS,
            "pie": XL_CHART_TYPE.PIE,
        }
        graphic_frame = slide.shapes.add_chart(
            chart_type_map.get(kind, XL_CHART_TYPE.COLUMN_CLUSTERED),
            Pt(cx + 8), Pt(cy + 8), Pt(cw - 16), Pt(ch - 16), data,
        )
        chart = graphic_frame.chart
        chart.has_title = False
        chart.has_legend = True
        chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
        try:
            chart.legend.font.name = FONT_PRIMARY
            chart.legend.font.size = Pt(10)
            chart.legend.font.color.rgb = RGBColor.from_string(MUTED)
        except Exception:
            pass

        # 套用统一商务配色
        try:
            plot = chart.plots[0]
            if kind == "pie":
                plot.has_data_labels = True
                for idx, point in enumerate(plot.series[0].points):
                    point.format.fill.solid()
                    point.format.fill.fore_color.rgb = RGBColor.from_string(CHART_PALETTE[idx % len(CHART_PALETTE)])
            else:
                for idx, s_obj in enumerate(plot.series):
                    hex_color = CHART_PALETTE[idx % len(CHART_PALETTE)]
                    if kind == "line":
                        s_obj.format.line.color.rgb = RGBColor.from_string(hex_color)
                        s_obj.format.line.width = Pt(2.25)
                    else:
                        s_obj.format.fill.solid()
                        s_obj.format.fill.fore_color.rgb = RGBColor.from_string(hex_color)
            if hasattr(chart, "category_axis"):
                chart.category_axis.tick_labels.font.name = FONT_PRIMARY
                chart.category_axis.tick_labels.font.size = Pt(9.5)
                chart.category_axis.tick_labels.font.color.rgb = RGBColor.from_string(MUTED)
            if hasattr(chart, "value_axis"):
                chart.value_axis.tick_labels.font.name = FONT_PRIMARY
                chart.value_axis.tick_labels.font.size = Pt(9.5)
                chart.value_axis.tick_labels.font.color.rgb = RGBColor.from_string(MUTED)
        except Exception:
            pass

        # 右侧洞察卡片
        if has_insights:
            rx = MARGIN_X + chart_w + 18
            rw = CONTENT_W - chart_w - 18
            self._rect(slide, rx, cy, rw, ch, SLATE_BG, rounded=True, line_color=BORDER)
            self._rect(slide, rx, cy, rw, 34, NAVY_MID)
            self._label(slide, rx + 14, cy + 7, rw - 28, "核心洞察", 13, WHITE, bold=True, h=20)
            ty = cy + 44
            overflow: list[str] = []
            max_c = max(10, int((rw - 36) / 13.5))
            for idx, pt_text in enumerate(points or [], 1):
                wrapped = _wrap(pt_text, max_c)
                if ty + len(wrapped) * 20 + 10 > cy + ch - 10:
                    overflow.extend((points or [])[idx - 1:])
                    break
                self._rect(slide, rx + 12, ty + 4, 6, 12, TEAL)
                for line in wrapped:
                    self._label(slide, rx + 24, ty, rw - 34, line, 12.5, INK, h=19)
                    ty += 20
                ty += 8
            if overflow:
                self.add_default_section(tag, f"{heading}（要点续）", overflow)

    # ------------------------------------------------------------------ 可点击参考出处页
    def add_references(self, refs: list[tuple[str, str]]) -> None:
        if not refs:
            return
        slide = self._new_slide()
        y = self._add_chrome(slide, "资料来源", "参考资料", continuation=False)
        line_h = 24.0
        for label_text, url in refs:
            lines = _wrap(label_text, 42)
            if y + len(lines) * line_h + 14 > BODY_BOTTOM:
                slide = self._new_slide()
                y = self._add_chrome(slide, "资料来源", "参考资料", continuation=True)
            self._rect(slide, MARGIN_X, y + 1, 28, 22, TEAL_PALE, rounded=True)
            self._label(slide, MARGIN_X, y + 3, 28, "↗", 13, TEAL, bold=True, align="center", h=18)
            for part in lines:
                if y + line_h > BODY_BOTTOM:
                    slide = self._new_slide()
                    y = self._add_chrome(slide, "资料来源", "参考资料", continuation=True)
                self._label(slide, MARGIN_X + 40, y, CONTENT_W - 44, part, 14.5, TEAL, url=url, h=22)
                y += line_h
            y += 10

    def to_bytes(self) -> bytes:
        out = io.BytesIO()
        self.deck.save(out)
        return out.getvalue()


def _artifact_to_table(art: dict) -> tuple[list[str], list[list], list[dict]]:
    cols = art.get("columns") or []
    headers = [_clean(c.get("title") or c.get("key")) for c in cols]
    keys = [c.get("key") for c in cols]
    rows = [[row.get(k, "") for k in keys] for row in (art.get("rows") or [])]
    kpis = [
        {"label": _clean(k.get("label")), "value": _clean(k.get("value")), "tone": str(k.get("tone") or "default")}
        for k in (art.get("kpis") or [])
        if isinstance(k, dict) and _clean(k.get("label")) and _clean(k.get("value"))
    ]
    return headers, rows, kpis


def build_presentation(
    title: str,
    subtitle: str = "",
    sections=None,
    refs: list[tuple[str, str]] | None = None,
    *,
    kpis: list[dict] | None = None,
    artifacts: list[dict] | None = None,
) -> bytes:
    """生成商务级 16:9 PPTX 字节流。

    参数完全向后兼容原有 `_slides(title, subtitle, sections, refs)` 调用方式，
    同时支持扩展版式、KPI 卡片、内嵌图表/表格，以及自动融入会话 `artifacts`。
    """
    norm_sections = _normalize_sections(sections)
    clean_kpis = [
        {
            "label": _clean(k.get("label")),
            "value": _clean(k.get("value")),
            "note": _clean(k.get("note", "")),
            "tone": str(k.get("tone") or "default"),
        }
        for k in (kpis or [])
        if isinstance(k, dict) and _clean(k.get("label")) and _clean(k.get("value"))
    ]
    data_artifacts = [a for a in (artifacts or []) if isinstance(a, dict) and a.get("type") in {"chart", "table"}]

    # 去重：若某 section 已经带了同名 chart 或 table，避免从 artifacts 重复生成一页
    existing_chart_titles = {s["heading"] for s in norm_sections if s.get("chart")}
    existing_table_titles = {s["heading"] for s in norm_sections if s.get("table")}
    extra_artifacts = []
    for art in data_artifacts:
        art_title = _clean(art.get("title") or "数据视图")
        if art["type"] == "chart" and art_title in existing_chart_titles:
            continue
        if art["type"] == "table" and art_title in existing_table_titles:
            continue
        extra_artifacts.append(art)

    builder = _DeckBuilder(title, subtitle)
    builder.add_cover(len(norm_sections), data_slide_count=len(extra_artifacts))

    # 章节超过 3 节时自动生成目录页
    if len(norm_sections) > 3:
        builder.add_toc([s["heading"] for s in norm_sections])

    # 顶层 KPI 卡片总览页
    if clean_kpis:
        builder.add_kpi_slide("核心指标", "关键业绩指标总览", clean_kpis)

    # 按章节路由渲染
    for idx, sec in enumerate(norm_sections, 1):
        tag = f"第 {idx:02d} 节"
        heading = sec["heading"]
        points = sec["points"]
        layout = sec["layout"]

        if sec.get("chart") and layout in {"chart", "default"}:
            builder.add_chart_slide(tag, heading, sec["chart"], points=points)
        elif sec.get("table") and layout in {"table", "default"}:
            tbl = sec["table"]
            builder.add_table_slide(tag, heading, tbl["headers"], tbl["rows"], kpis=sec.get("kpis"))
            if points:
                builder.add_default_section(tag, f"{heading}（说明）", points)
        elif layout == "kpi" or (sec.get("kpis") and layout == "default"):
            builder.add_kpi_slide(tag, heading, sec.get("kpis") or [], points)
        elif layout == "two_col":
            if sec.get("right_points"):
                left_pts, right_pts = points, sec["right_points"]
            else:
                mid = max(1, math.ceil(len(points) / 2))
                left_pts, right_pts = points[:mid], points[mid:]
            builder.add_two_col_section(
                tag, heading, left_pts, right_pts,
                left_title=sec.get("left_title") or "核心要点（一）",
                right_title=sec.get("right_title") or "核心要点（二）",
            )
        elif layout == "risk" or (layout == "default" and _RISK_HEADING_RE.search(heading)):
            builder.add_default_section(tag, heading, points, risk_style=True)
        else:
            builder.add_default_section(tag, heading, points, risk_style=False)

    # 自动融入本轮会话的真实图表与表格工件
    for idx, art in enumerate(extra_artifacts, 1):
        art_title = _clean(art.get("title") or f"数据视图 {idx}")
        art_sub = _clean(art.get("subtitle") or "")
        if art["type"] == "chart":
            builder.add_chart_slide(f"数据图表 {idx:02d}", art_title, art, subtitle=art_sub)
        elif art["type"] == "table":
            headers, rows, art_kpis = _artifact_to_table(art)
            if headers:
                builder.add_table_slide(f"数据报表 {idx:02d}", art_title, headers, rows, kpis=art_kpis, subtitle=art_sub)

    # 参考出处页（可点击原生超链接）
    if refs:
        builder.add_references(refs)

    return builder.to_bytes()
