"""会话内的只读 PDF 报告。按文字实际宽度分行，跨页保留标题和表头。"""
import os
import re
import threading

import pymupdf as pdf

from app.core.response import bad_request
from app.services import xiaoju_sessions as sessions, xiaoju_workspace as workspace
from app.services.xiaoju_tools import redact

_INK = (0.10, 0.17, 0.29)
_NAVY = (0.09, 0.20, 0.45)
_MUTED = (0.31, 0.39, 0.51)
_PALE = (0.95, 0.97, 0.99)
_WIDTH = 511
_BOTTOM = 778
_RENDER = threading.RLock()


def _text(value):
    return re.sub(r"[\x00-\x20]+", " ", redact(str(value))).strip()


def _split(font, value, width, size):
    lines = []
    current, used = "", 0
    # 人名、日期和金额尽量整段换行，超长编号仍可在单元格内拆分。
    for token in re.findall(r"[0-9A-Za-z.,%-]+|[一-龥]+|.", _text(value)):
        if current and used + font.text_length(token, size) > width:
            lines.append(current.rstrip())
            current, used = "", 0
        for char in token:
            length = font.glyph_advance(ord(char)) * size
            if current and length + used > width:
                lines.append(current)
                current, used = "", 0
            current += char
            used += length
    return lines + [current]


class _Pages:
    def __init__(self, document, title, period):
        self.doc = document
        self.title = _text(title)
        self.period = period
        self.font = pdf.Font(fontname="cjk")
        self.new_page()

    def label(self, x, y, line, size=10, color=_INK):
        if not line:
            return
        writer = pdf.TextWriter(self.page.rect)
        writer.append((x, y), _text(line), font=self.font, fontsize=size)
        writer.write_text(self.page, color=color)

    def new_page(self):
        if len(self.doc) >= 500:
            raise bad_request("报告超过 500 页，请缩小期间后重新生成")
        self.page = self.doc.new_page(width=595, height=842)
        self.page.draw_rect((42, 34, 49, 49), fill=_NAVY, color=None)
        self.label(56, 46, "聚成数智    /    小聚", 10, _NAVY)
        self.label(390, 46, self.period, 9, _MUTED)
        self.page.draw_line((42, 792), (553, 792), color=(0.81, 0.84, 0.88))
        self.label(42, 810, "内部核对资料    ·    按当前账号可见范围生成    ·    金额单位为元", 9, _MUTED)
        self.label(494, 810, f"第 {self.page.number + 1} 页", 9, _MUTED)
        self.y = 80
        for line in _split(self.font, self.title, _WIDTH, 17):
            self.label(42, self.y, line, 17, _NAVY)
            self.y += 22
        self.y += 6

    def paragraph(self, line, heading=False):
        size = 12 if heading else 10
        lines = _split(self.font, line, _WIDTH, size)
        if heading and self.y + 88 > _BOTTOM:
            self.new_page()
        for part in lines:
            if self.y + 18 > _BOTTOM:
                self.new_page()
            self.label(42, self.y + size, part, size, _NAVY if heading else _INK)
            self.y += 18 if heading else 15
        self.y += 7

    def table(self, headers, rows, widths):
        widths = [w * _WIDTH / sum(widths) for w in widths]

        def band(columns, height, bg, fg):
            if bg:
                self.page.draw_rect((42, self.y, 553, self.y + height), color=None, fill=bg)
            left = 42
            for col, width in zip(columns, widths):
                for i, label in enumerate(col):
                    self.label(left + 6, self.y + 15 + 13 * i, label, 9, fg)
                left += width
            self.y += height

        def start_table():
            band([[h] for h in headers], 23, _NAVY, (1, 1, 1))

        if self.y + 55 > _BOTTOM:
            self.new_page()
        start_table()
        for number, row in enumerate(rows):
            columns = [_split(self.font, val, w - 12, 9) for w, val in zip(widths, row)]
            height = max(map(len, columns))
            if self.y + height * 13 + 10 > _BOTTOM and height < 45:
                self.new_page()
                start_table()
            at = 0
            while at < height:
                fitting = (_BOTTOM - self.y - 10) // 13
                if fitting <= 0:
                    self.new_page()
                    start_table()
                    continue
                count = min(height - at, fitting)
                band([col[at:at+count] for col in columns], count * 13 + 10, _PALE if number % 2 == 0 else None, _INK)
                at += count
        self.y += 17


def render(title, period, sections):
    """每节由标题、说明文字和可选的表格构成。所有内容为纯文字，不执行原表中的链接或脚本。"""
    with _RENDER, pdf.open() as document:
        pages = _Pages(document, title, period)
        for heading, paragraphs, grid in sections:
            pages.paragraph(heading, heading=True)
            for line in paragraphs:
                pages.paragraph(line)
            if grid:
                pages.table(*grid)
        return document.tobytes(garbage=4, deflate=True)


def publish(tools, title, content):
    sessions.load(tools.user_id, tools.session_id)
    path = workspace.prepare(tools.user_id, tools.session_id)
    name = re.sub(r'[\\/:*?"<>|]+', "-", _text(title)).strip(". ")[:64]
    if not name:
        raise bad_request("请提供有效的文件名")
    if len(content) > workspace.MAX_FILE or workspace.over_limit(path) or (
            sum(f["size"] for f in workspace.list_files(tools.user_id, tools.session_id)) + len(content) > workspace.MAX_WORKSPACE):
        raise bad_request("文件过大或工作空间不足，请缩小范围后重新生成")
    for n in range(1, 101):
        filename = name + ("" if n == 1 else f" ({n})") + ".pdf"
        try:
            with (path / filename).open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                if os.geteuid() == 0:
                    os.fchown(stream.fileno(), 10001, 10001)
                stream.write(content)
        except FileExistsError:
            continue
        tools.documents.append(filename)
        return filename
    raise bad_request("本会话同名文件过多，请更换文件名")
