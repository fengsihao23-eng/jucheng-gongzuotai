"""用本轮回复与已渲染的报表生成 Office 原件，保留数据类型，不执行输入中的公式。"""
import io
import os
import re
from pathlib import Path

from app.core.response import bad_request

NAVY = "1B3275"


def _clean(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value if value is not None else ""))


def _grids(artifacts):
    for art in artifacts:
        title = art["title"]
        if art["type"] == "table":
            columns = art["columns"]
            rows = [[r.get(c["key"], "") for c in columns] for r in art["rows"]]
            yield title, [c["title"] for c in columns], rows
        elif art["type"] == "chart":
            series = art["series"]
            unit = "（" + art["unit"] + "）" if art.get("unit") else ""
            rows = [[name, *[s["data"][i] if i < len(s["data"]) else None for s in series]]
                    for i, name in enumerate(art["categories"])]
            yield title, ["类别", *[s["name"] + unit for s in series]], rows


def _xlsx(artifacts, out):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    book.remove(book.active)
    for n, (title, header, rows) in enumerate(_grids(artifacts), 1):
        name = re.sub(r"[:\\/?*\[\]]", " ", _clean(title)).strip(" '")
        sheet = book.create_sheet(f"{n} {name}"[:31])
        sheet.freeze_panes = "A2"
        sheet.sheet_view.showGridLines = False
        widths = [12] * len(header)
        for i, row in enumerate([header, *rows], 1):
            for j, value in enumerate(row, 1):
                text = _clean(value)
                cell = sheet.cell(i, j)
                if isinstance(value, (float, int)):
                    cell.value = value
                else:
                    cell.value = text
                    cell.data_type = "s"
                cell.fill = PatternFill("solid", fgColor=NAVY if i == 1 else "EFF3FA" if i % 2 else "FFFFFF")
                cell.font = Font(name="微软雅黑", size=11, bold=i == 1, color="FFFFFF" if i == 1 else "243047")
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                widths[j - 1] = min(52, max(widths[j - 1], len(text) * 1.85 + 4))
        for j, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(j)].width = width
        sheet.row_dimensions[1].height = 27
        sheet.auto_filter.ref = sheet.dimensions
    if not book.worksheets:
        raise bad_request("请先生成结构化报表或图表，再导出 Excel")
    book.save(out)


def _docx(title, text, artifacts, out):
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.oxml.ns import qn
    doc = Document()
    for style in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3"):
        fmt = doc.styles[style]
        fmt.font.name = "微软雅黑"
        fmt.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        fmt.font.color.rgb = RGBColor.from_string("243047" if style == "Normal" else NAVY)
    doc.styles["Normal"].font.size = Pt(11)
    doc.sections[0].footer.paragraphs[0].text = "聚成数智    /    小聚"
    doc.add_heading(_clean(title), 0)

    def table(rows):
        count = max(map(len, rows), default=0)
        if not count:
            return
        grid = doc.add_table(rows=0, cols=count)
        grid.style = "Light Shading Accent 1"
        for values in rows:
            cells = grid.add_row().cells
            for cell, value in zip(cells, values):
                cell.text = _clean(value).replace("**", "")

    pending = []
    for raw in [*_clean(text).splitlines(), ""]:
        line = raw.strip()
        if line.startswith("|") and line.endswith("|") and len(line.split("|")) <= 23:
            if not re.fullmatch(r"[-: |]+", line):
                pending.append([v.strip() for v in line[1:-1].split("|")])
            continue
        if pending:
            table(pending)
            pending = []
        if not line or line == "---":
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)", line)
        if heading:
            if heading[2] != title:
                doc.add_heading(heading[2].replace("**", ""), min(3, len(heading[1])))
            continue
        bullet = line.startswith(("- ", "* "))
        paragraph = doc.add_paragraph(style="List Bullet" if bullet else None)
        for index, chunk in enumerate((line[2:] if bullet else line).split("**")):
            paragraph.add_run(chunk).bold = bool(index % 2)
    for label, header, rows in _grids(artifacts):
        doc.add_heading(_clean(label), 1)
        table([header, *rows])
    doc.save(out)


def build(title, fmt, text, artifacts):
    if fmt not in {"docx", "xlsx"}:
        raise bad_request("请选择 Word 或 Excel")
    title = re.sub(r'[\\/:*?"<>|]+', "-", _clean(title)).strip(" .")[:60] or "小聚报告"
    if fmt == "docx" and (len(text) > 64000 or text.count("\n") > 1800 or text.count("|") > 3200
                          or sum(len(a.get("rows", [])) * len(a.get("columns", [])) for a in artifacts) > 3000):
        raise bad_request("内容过长，请分段导出 Word 或改用 Excel")
    out = io.BytesIO()
    if fmt == "docx":
        _docx(title, text, artifacts, out)
    else:
        _xlsx(artifacts, out)
    return title + "." + fmt, out.getvalue()


def publish(user_id, session_id, title, fmt, text, artifacts):
    from app.services import xiaoju_sessions as sessions, xiaoju_workspace as workspace
    sessions.load(user_id, session_id)
    root = workspace.prepare(user_id, session_id)
    filename, content = build(title, fmt, text, artifacts)
    if workspace.over_limit(root) or sum(f["size"] for f in workspace.list_files(user_id, session_id)) + len(content) > workspace.MAX_WORKSPACE:
        raise bad_request("工作文件空间已满，请新建对话")
    # 只在对话根目录独占创建新文件，不覆盖已有原件。
    for n in range(1, 101):
        name = filename if n == 1 else f"{Path(filename).stem} ({n}).{fmt}"
        try:
            with (root / name).open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content)
                if os.geteuid() == 0:
                    os.fchown(stream.fileno(), 10001, 10001)
            return name
        except FileExistsError:
            continue
    raise bad_request("同名文件过多，请换一个文件名")
