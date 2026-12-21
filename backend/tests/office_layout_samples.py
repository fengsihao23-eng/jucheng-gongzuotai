"""生成带图片、原生图表、隐藏页和混合布局的合成验收文档。"""
import io
import sys
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT, CONTENT_TYPE as CT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.shared import Inches, Pt, RGBColor
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor as PptColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_SHAPE

LOGO = str(Path(__file__).resolve().parents[2] / "docs/assets/jucheng-workbench-icon.png")


def samples():
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)

    def text(slide, x, y, w, h, value, size, color, bold=False):
        label = slide.shapes.add_textbox(*map(Inches, (x, y, w, h)))
        p = label.text_frame.paragraphs[0]
        p.text = value
        p.font.name, p.font.size, p.font.bold = "Microsoft YaHei", Pt(size), bold
        p.font.color.rgb = PptColor.from_string(color)

    slide = deck.slides.add_slide(deck.slide_layouts[6])
    band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(4.3), deck.slide_height)
    band.fill.solid()
    band.fill.fore_color.rgb = PptColor.from_string("1B3275")
    band.line.fill.background()
    slide.shapes.add_picture(LOGO, Inches(.44), Inches(.54), width=Inches(.88))
    text(slide, .42, 1.85, 3.8, .5, "季度经营分析", 28, "FFFFFF", True)
    text(slide, .42, 2.6, 3.7, .6, "三个区域  /  演练数据", 15, "B7CDFC")
    text(slide, .42, 4.22, 3.7, .8, "101.6%", 42, "FFFFFF", True)
    text(slide, .42, 5.2, 3.7, .6, "预算执行率", 16, "B7CDFC")
    text(slide, 4.78, .5, 7.8, .7, "二区实际支出高于预算", 28, "1B3275", True)
    text(slide, 4.78, 1.34, 7.8, .7, "预算合计 450，实际合计 457，差额 +7", 15, "526580")
    series = CategoryChartData()
    series.categories = ["一区", "二区", "三区"]
    series.add_series("预算", [100, 200, 150])
    series.add_series("实际", [85, 230, 142])
    chart = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(4.8), Inches(2.24),
                                   Inches(7.9), Inches(4.7), series).chart
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    for s, color in zip(chart.series, ["245BA7", "18A180"]):
        s.format.fill.solid()
        s.format.fill.fore_color.rgb = PptColor.from_string(color)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide._element.set("show", "0")
    text(slide, .62, .72, 11, .6, "隐藏页 · 数据核对", 32, "1B3275", True)
    grid = slide.shapes.add_table(3, 3, Inches(.8), Inches(2), Inches(11.7), Inches(3)).table
    for i, row in enumerate([("区域", "预算", "实际"), ("二区", "200", "230"), ("合计", "450", "457")]):
        for j, value in enumerate(row):
            grid.cell(i, j).text = value
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    text(slide, .62, .72, 10, 1, "附录 · 品牌图形", 32, "1B3275", True)
    slide.shapes.add_picture(LOGO, Inches(4.55), Inches(1.85), Inches(4.2))
    ppt = io.BytesIO()
    deck.save(ppt)

    doc = Document()
    for key in ("Normal", "Heading 1", "Title"):
        style = doc.styles[key]
        style.font.name = "Calibri"
        style.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        style.font.color.rgb = RGBColor.from_string("1B3275")
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.27), Inches(11.69)
    section.left_margin = section.right_margin = Inches(.8)
    section.header.paragraphs[0].text = "聚成数智     /     经营分析                                      2026    Q4"
    section.footer.paragraphs[0].text = "内部演练     ·     仅用于版式验证"
    doc.add_heading("季度预算执行报告", 0)
    doc.add_paragraph("三个区域的实际支出合计为 457，比预算高 7。二区支出超预算 30。")
    row = doc.add_table(1, 2).rows[0]
    row.cells[0].paragraphs[0].add_run().add_picture(LOGO, width=Inches(1.2))
    row.cells[1].text = "合计预算     450\n合计实际     457\n执行率         101.6%"
    doc.add_heading("各区域支出对比", 1)
    with ZipFile(ppt) as zf:
        xml = parse_xml(zf.read("ppt/charts/chart1.xml"))
        for child in xml.xpath("//*[local-name()='externalData']"):
            xml.remove(child)
        from lxml.etree import tostring
        chart_part = Part(PackURI("/word/charts/chart1.xml"), CT.DML_CHART, tostring(xml), doc.part.package)
    rid = doc.part.relate_to(chart_part, RT.CHART)
    drawing = parse_xml(f"""<w:drawing xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
      xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
      xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
      xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"
      xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <wp:inline><wp:extent cx="5530000" cy="2920000"/><wp:docPr id="8" name="预算图表"/>
      <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">
      <c:chart r:id="{rid}"/></a:graphicData></a:graphic></wp:inline></w:drawing>""")
    doc.add_paragraph().add_run()._r.append(drawing)
    t = doc.add_table(rows=2, cols=3)
    t.style = "Light Shading Accent 1"
    t.cell(0, 0).merge(t.cell(0, 1)).text = "本季汇总"
    t.cell(0, 2).text = "差额"
    for i, value in enumerate(["预算 450", "实际 457", "+7"]):
        t.cell(1, i).text = value
    section = doc.add_section(WD_SECTION.NEW_PAGE)
    section._sectPr.find(qn("w:cols")).set(qn("w:num"), "2")
    doc.add_heading("第二页 · 复核建议", 1)
    doc.add_paragraph("对照附件核实二区费用明细，确认是否存在跨周期结算。")
    from docx.enum.text import WD_BREAK
    doc.add_paragraph().add_run().add_break(WD_BREAK.COLUMN)
    doc.add_heading("责任与进度", 1)
    doc.add_paragraph("由区域负责人汇总本月计划，并在月末反馈。")
    doc.add_picture(LOGO, width=Inches(1.55))
    word = io.BytesIO()
    doc.save(word)
    return {"report.docx": word.getvalue(), "slides.pptx": ppt.getvalue()}


if __name__ == "__main__":
    for name, content in samples().items():
        (Path(sys.argv[1]) / name).write_bytes(content)
