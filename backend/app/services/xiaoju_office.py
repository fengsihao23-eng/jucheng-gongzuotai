"""用本轮回复与已渲染的报表生成 Office 原件，保留数据类型，不执行输入中的公式。"""
import io
import math
import os
import re
from pathlib import Path

from app.core.response import bad_request

NAVY = "1B3275"


def _clean(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value if value is not None else ""))


def _chart_kind(art, rows):
    """非有效占比的系列与页面一致，改作柱状对比。"""
    if art.get("type") != "chart" or not rows:
        return None
    kind = art.get("chartType", "bar")
    values = [v for row in rows for v in row[1:]]
    if kind == "pie" and (len(art["series"]) != 1 or not all(
            isinstance(v, (int, float)) and v >= 0 for v in values) or not any(values)):
        return "bar"
    return kind


def _grids(artifacts):
    for art in artifacts:
        if art["type"] == "table":
            columns = art["columns"]
            rows = [[r.get(c["key"], "") for c in columns] for r in art["rows"]]
            yield art, [c["title"] for c in columns], rows
        elif art["type"] == "chart":
            series = art["series"]
            unit = "（" + art["unit"] + "）" if art.get("unit") else ""
            rows = [[name, *[s["data"][i] if i < len(s["data"]) else None for s in series]]
                    for i, name in enumerate(art["categories"])]
            yield art, ["类别", *[s["name"] + unit for s in series]], rows


def _excel_number(value):
    """Excel 仅保证 15 位有效数字。超过范围的原数按文本保存，避免编号或金额被改写。"""
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return abs(value) < 10**15
    if isinstance(value, float):
        if not math.isfinite(value):
            raise bad_request("报告含非有限数值，请修正后重新导出")
        return value == 0 or (1e-307 <= abs(value) < 1e308 and float(format(value, ".15g")) == value)
    return False


def _excel_chart(sheet, kind, headers, rows, title):
    from openpyxl.chart import BarChart, DoughnutChart, LineChart, Reference
    from openpyxl.utils import get_column_letter

    if kind == "pie":
        plot = DoughnutChart()
    elif kind == "line":
        plot = LineChart()
    else:
        plot = BarChart()
        plot.type = "bar" if kind == "horizontal_bar" else "col"
    plot.title = _clean(title)
    plot.legend.position = "b"
    plot.width, plot.height = 18, 10
    end = len(rows) + 1
    plot.add_data(Reference(sheet, min_row=1, max_row=end, min_col=2, max_col=len(headers)), titles_from_data=True)
    plot.set_categories(Reference(sheet, min_row=2, max_row=end, min_col=1))
    sheet.add_chart(plot, get_column_letter(len(headers) + 2) + "2")


def _xlsx(artifacts, out):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.remove(book.active)

    def add_sheet(name, header, rows):
        sheet = book.create_sheet(name)
        sheet.freeze_panes = "A2"
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = sheet.ORIENTATION_LANDSCAPE
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
        sheet.print_title_rows = "1:1"
        widths = [12] * len(header)
        for i, row in enumerate([header, *rows], 1):
            for j, value in enumerate(row, 1):
                text = _clean(value)
                cell = sheet.cell(i, j)
                if _excel_number(value):
                    cell.value = value
                elif text:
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
        return sheet

    notes = []
    for n, (art, header, rows) in enumerate(_grids(artifacts), 1):
        title = _clean(art["title"])
        name = re.sub(r"[:\\/?*\[\]]", " ", title).strip(" '")
        sheet = add_sheet(f"{n} {name}"[:31].rstrip(" '"), header, rows)
        for label, value in (("标题", title), ("说明", art.get("subtitle")), ("单位", art.get("unit"))):
            if value:
                notes.append([sheet.title, label, value])
        for k in art.get("kpis") or []:
            notes.append([sheet.title, k["label"], k["value"]])
        kind = _chart_kind(art, rows)
        if kind:
            # 不能把 Excel 会按文本存储的数字画成 0。
            if all(v in ("", None) or _excel_number(v) for row in rows for v in row[1:]):
                _excel_chart(sheet, kind, header, rows, title)
            else:
                notes.append([sheet.title, "精度提示", "包含超出 Excel 数值精度的数据，已保留原文并省略图形。"])
    if not book.worksheets:
        raise bad_request("请先生成结构化报表或图表，再导出 Excel")
    if notes:
        add_sheet("报表说明", ["工作表", "项目", "内容"], notes)
    book.save(out)


def _word_chart(doc, kind, header, rows, index):
    """用 OOXML 原生图表保存静态系列，不创建外部工作簿链接。"""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT, CONTENT_TYPE as CT
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    from docx.oxml import parse_xml
    from lxml import etree
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE

    data = CategoryChartData()
    data.categories = [_clean(row[0]) for row in rows]
    for j, name in enumerate(header[1:], 1):
        data.add_series(_clean(name), [row[j] for row in rows])
    typ = {"line": XL_CHART_TYPE.LINE_MARKERS, "horizontal_bar": XL_CHART_TYPE.BAR_CLUSTERED,
           "pie": XL_CHART_TYPE.DOUGHNUT}.get(kind, XL_CHART_TYPE.COLUMN_CLUSTERED)
    chart = etree.fromstring(data.xml_bytes(typ))
    ns = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
    diagram = chart.find(ns + "chart")
    if diagram.find(ns + "legend") is None:
        legend = etree.Element(ns + "legend")
        etree.SubElement(legend, ns + "legendPos", val="b")
        diagram.find(ns + "plotArea").addnext(legend)
    for node in chart.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}defRPr"):
        node.set("sz", "1050")
    part = Part(PackURI(f"/word/charts/chart{index}.xml"), CT.DML_CHART, etree.tostring(chart, encoding="utf-8"), doc.part.package)
    rid = doc.part.relate_to(part, RT.CHART)
    drawing = parse_xml(f"""<w:drawing xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
        xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"
        xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
        <wp:inline><wp:extent cx="5400000" cy="2900000"/><wp:docPr id="{index}" name="图表 {index}"/>
        <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">
        <c:chart r:id="{rid}"/></a:graphicData></a:graphic></wp:inline></w:drawing>""")
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.keep_with_next = True
    paragraph.add_run()._r.append(drawing)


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
    title_p = doc.add_heading(_clean(title), 0)
    if len(title) > 16:
        title_p.runs[0].font.size = Pt(20 if len(title) <= 23 else 17)

    def table(rows, *, markdown=False):
        count = max(map(len, rows), default=0)
        if not count:
            return
        grid = doc.add_table(rows=0, cols=count)
        grid.style = "Light Shading Accent 1"
        from docx.oxml import OxmlElement
        for i, values in enumerate(rows):
            row = grid.add_row()
            if i == 0:
                row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            cells = row.cells
            for cell, value in zip(cells, values):
                cell.text = _clean(value).replace("**", "") if markdown else _clean(value)

    lines = _clean(text).splitlines()

    def split_row(line):
        return [v.strip().replace(r"\|", "|") for v in re.split(r"(?<!\\)\|", line.strip().strip("|"))]

    in_code = False
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            code = doc.add_paragraph().add_run(lines[i - 1])
            code.font.name, code.font.size = "Consolas", Pt(9)
            continue
        if "|" in line and i < len(lines) and "|" in lines[i] and all(
                re.fullmatch(r":?-+:?", part) for part in split_row(lines[i])):
            rows = [split_row(line)]
            i += 1
            while i < len(lines) and "|" in lines[i]:
                rows.append(split_row(lines[i]))
                i += 1
            if max(map(len, rows)) > 24:
                raise bad_request("表格列数过多，请拆分后再导出 Word")
            table(rows, markdown=True)
            continue
        if not line or line == "---":
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)", line)
        if heading:
            if heading[2] != title:
                doc.add_heading(heading[2].replace("**", ""), min(3, len(heading[1])))
            continue
        quoted = line == ">" or line.startswith("> ")
        if quoted:
            line = line[1:].strip()
            if not line:
                continue
        bullet = line.startswith(("- ", "* "))
        paragraph = doc.add_paragraph(style="List Bullet" if bullet else None)
        if quoted:
            paragraph.paragraph_format.left_indent = Pt(14)
            paragraph.paragraph_format.space_after = Pt(4)
        content = line[2:] if bullet else line
        for index, chunk in enumerate(content.split("**")):
            run = paragraph.add_run(re.sub(r"`([^`]+)`", lambda match: match[1], chunk))
            run.bold = bool(index % 2)
            if quoted:
                run.font.color.rgb = RGBColor.from_string("455A76")
    for index, (art, header, rows) in enumerate(_grids(artifacts), 1):
        doc.add_heading(_clean(art["title"]), 1)
        if art.get("subtitle"):
            doc.add_paragraph(_clean(art["subtitle"])).paragraph_format.keep_with_next = True
        if art.get("kpis"):
            doc.add_paragraph("　 · 　".join(f"{_clean(k['label'])}  {_clean(k['value'])}" for k in art["kpis"])).paragraph_format.keep_with_next = True
        kind = _chart_kind(art, rows)
        if kind and all(v is None or isinstance(v, (int, float)) and math.isfinite(v)
                        for row in rows for v in row[1:]):
            _word_chart(doc, kind, header, rows, index)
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


def publish(user_id, session_id, title, fmt, text, artifacts, *, blank=False):
    from app.services import xiaoju_sessions as sessions, xiaoju_workspace as workspace
    sessions.load(user_id, session_id)
    root = workspace.prepare(user_id, session_id)
    if blank and fmt == "docx" and not text and not artifacts:
        from docx import Document
        stream = io.BytesIO()
        Document().save(stream)
        filename, content = "空白文档.docx", stream.getvalue()
    else:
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
