"""小聚报表导出回归。仅使用合成数据，在内存中读回 Office 原件。"""
from io import BytesIO
from unittest import TestCase
from zipfile import ZipFile

from docx import Document
from openpyxl import load_workbook

from app.core.response import BizError
from app.services.xiaoju_office import build


def chart(kind="bar"):
    return dict(type="chart", title="季度对比", subtitle="合成演练数据", unit="万元", chartType=kind,
                categories=["第一组", "第二组", "第三组"],
                series=[dict(name="预算", data=[0.004, 220.031, 150.0001]), dict(name="实际", data=[100, 250.003, None])])


def grid():
    return dict(type="table", title="明细表", subtitle="合成数据",
                columns=[{"key": "code", "title": "编号"}, {"key": "value", "title": "原值"}],
                rows=[{"code": 1234567890123456789, "value": "=1+1"}, {"code": "0001", "value": "A**B"}],
                kpis=[{"label": "执行率", "value": "101.6%"}])


class ReportTests(TestCase):
    def test_xlsx_preserves_long_ids_and_series_values(self):
        _, data = build("季度", "xlsx", "", [chart("pie"), grid()])
        book = load_workbook(BytesIO(data))
        amounts, ids, notes = book.worksheets
        self.assertEqual(amounts["B2"].value, 0.004)
        self.assertIsNone(amounts["C4"].value)
        self.assertEqual(amounts["B1"].value, "预算（万元）")
        self.assertEqual(len(amounts._charts[0].series), 2)
        self.assertEqual(amounts.page_setup.fitToWidth, 1)
        self.assertEqual(ids["A2"].value, "1234567890123456789")
        self.assertEqual(ids["A3"].value, "0001")
        self.assertEqual(ids["B2"].value, "=1+1")
        self.assertEqual(ids["B2"].data_type, "s")
        self.assertIn("合成演练数据", str(list(notes.values)))
        self.assertIn("101.6%", str(list(notes.values)))

    def test_docx_native_chart_and_markdown_table(self):
        text = "部门 | 类别\n--- | ---\n甲\\|乙 | **进度**"
        _, data = build("报告", "docx", text, [chart(), grid()])
        doc = Document(BytesIO(data))
        self.assertEqual(doc.tables[0].cell(1, 0).text, "甲|乙")
        self.assertEqual(doc.tables[0].cell(1, 1).text, "进度")
        self.assertEqual(doc.tables[-1].cell(2, 1).text, "A**B")
        paragraphs = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("合成演练数据", paragraphs)
        self.assertIn("101.6%", paragraphs)
        with ZipFile(BytesIO(data)) as archive:
            xml = archive.read("word/charts/chart1.xml").decode()
            self.assertIn("0.004", xml)
            self.assertIn("预算（万元）", xml)
            self.assertNotIn("externalData", xml)

    def test_pie_uses_only_valid_shares(self):
        negative, share = chart("pie"), chart("pie")
        negative["series"] = [dict(name="盈亏", data=[-1, 2, 3])]
        share["series"] = share["series"][:1]
        _, data = build("报告", "docx", "", [negative, share])
        with ZipFile(BytesIO(data)) as archive:
            self.assertIn(b"<c:barChart>", archive.read("word/charts/chart1.xml"))
            self.assertIn(b"<c:doughnutChart>", archive.read("word/charts/chart2.xml"))

    def test_nonfinite_excel_amount_fails_explicitly(self):
        invalid = chart()
        invalid["series"][0]["data"][0] = float("nan")
        with self.assertRaises(BizError):
            build("报告", "xlsx", "", [invalid])

    def test_quote_and_code_are_formatted_without_markup(self):
        _, data = build("工作纪要", "docx", "> **原文**\n>\n> 反馈编号 `A88`", [])
        doc = Document(BytesIO(data))
        self.assertEqual([p.text for p in doc.paragraphs], ["工作纪要", "原文", "反馈编号 A88"])
        self.assertTrue(doc.paragraphs[-1].paragraph_format.left_indent)
