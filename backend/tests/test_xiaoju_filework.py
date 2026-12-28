"""小聚独立办公。原件归属、跨表核对、导出与原生链接回读。"""
import io
from zipfile import ZipFile

import pytest
from docx import Document
from openpyxl import load_workbook, Workbook
from pptx import Presentation
from sqlalchemy import select

from app.core.config import settings
from app.core.response import BizError
from app.models import SysUser
from app.services import xiaoju_business_state as uploads, xiaoju_filework as work
from app.services import xiaoju_sessions as sessions, xiaoju_workspace as workspace
from app.services import xiaoju_office_render as render
from app.services.xiaoju_preview import preview
from app.services.xiaoju_tools import XiaoJuTools


@pytest.fixture
def tools(tmp_path, db, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(settings, "assistant_workspace_root", tmp_path / "workspaces")
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing"))
    t = XiaoJuTools(uid, session_id=sessions.create(uid)["id"])
    t.attachment_ids = []
    t.web_sources = [{"url": "https://www.gov.cn/zhengce/", "title": "政策资料"}]
    return t


def attach(tools, name, raw):
    ident = uploads.upload(tools.user_id, name, raw)["id"]
    tools.attachment_ids.append(ident)
    return ident


def read(tools, filename):
    return workspace.read_file(tools.user_id, tools.session_id, filename)[0]


def test_workspace_protocol_replaces_malformed_utf8_without_crashing():
    raw = b'{"content":[{"type":"text","text":"ok' + bytes([0xE6]) + b'"}]}'
    decoded = workspace._decode_workspace_output(raw)
    assert decoded["content"][0]["text"].startswith("ok")


def test_only_current_attachments(tools):
    other = uploads.upload(tools.user_id + 1, "其他账号.csv", b"x\n2")
    own = uploads.upload(tools.user_id, "上个对话.csv", b"x\n1")
    tools.attachment_ids.append(other["id"])
    for entry in (other, own):
        with pytest.raises(BizError) as caught:
            work.execute(tools, "read_document_text", {"file_id": entry["id"]})
        assert caught.value.http_status == 403
        with pytest.raises(BizError):
            work.execute(tools, "analyze_spreadsheets", {"inputs": [{"file_id": entry["id"]}]})
    attached = attach(tools, "说明.txt", b"original")
    uploads.attachment(attached, tools.user_id)[1].write_bytes(b"updated")
    with pytest.raises(BizError, match="变化"):
        work.execute(tools, "read_document_text", {"file_id": attached})


def test_text_including_final_page(tools):
    text = "分段记录" * 4000 + "结论"
    source = attach(tools, "说明.md", text.encode())
    first = work.execute(tools, "read_document_text", {"file_id": source})
    last = work.execute(tools, "read_document_text", {"file_id": source, "page": first["next_page"]})
    assert first["text"] + last["text"] == text and not last["more"]
    with pytest.raises(BizError):
        work.execute(tools, "read_document_text", {"file_id": source, "page": 4})


def test_word_fallback_handles_full_tables_and_long_paragraphs(tools, monkeypatch):
    def down(*_):
        raise render.RenderUnavailable()

    monkeypatch.setattr(render, "office_pdf", down)
    doc = Document()
    text = "核对" * 6800
    doc.add_paragraph(text)
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "合计行"
    out = io.BytesIO()
    doc.save(out)
    ident = attach(tools, "附件.docx", out.getvalue())
    page = work.execute(tools, "read_document_text", {"file_id": ident})
    assert "非原始页码" in page["numbering"] and page["more"]
    rest = work.execute(tools, "read_document_text", {"file_id": ident, "page": page["next_page"]})
    assert text in page["text"] + rest["text"] and "合计行" in rest["text"]


def test_table_full_rows_duplicates_missing_columns_and_formulas(tools):
    first = attach(tools, "A.csv", ('编号,区域,金额,备注\n'
                                    '001, 南区 ,0.10,=HYPERLINK("x")\n'
                                    '002,南区,"3,000.20",首条\n'
                                    ' ,北区,0,无键\n\n').encode())
    x = Workbook()
    tab = x.create_sheet("B")
    tab.append(["附录"])
    tab.append(["金额", "编号", "区域"])
    tab.append([800, "002", "南区"])
    tab.append(["=2+2", "003", "北区"])
    tab.append(["无记录", "004", "北区"])
    tab.append([None, "005", "南区"])
    tab.append([0.3, "006", "南区"])
    buf = io.BytesIO()
    x.save(buf)
    second = attach(tools, "第二份.xlsx", buf.getvalue())
    inputs = [{"file_id": first}, {"file_id": second, "sheet": 1, "header_row": 2}]
    result = work.execute(tools, "analyze_spreadsheets", {"inputs": inputs, "sum_columns": ["金额"],
                           "group_by": ["区域"], "deduplicate_by": ["编号"], "export_name": "清洗汇总"})
    assert (result["row_count"], result["kept_count"], result["duplicate_count"], result["missing_keys"]) == (8, 7, 1, 1)
    assert result["summary"]["columns"]["金额"] == {"sum": "3000.60", "numeric": 4, "empty": 1, "invalid": 2}
    assert result["groups"][0]["group"]["区域"] == "南区"
    assert result["groups"][1]["columns"]["金额"]["sum"] == "0"
    book = load_workbook(io.BytesIO(read(tools, result["filename"])))
    assert book["清洗明细"].max_row == 8 and book["清洗明细"]["D2"].value == "001"
    assert book["清洗明细"]["G2"].data_type == "s"
    assert book["重复记录"]["C2"].value == 3 and book["重复记录"]["A2"].value == "第二份.xlsx"
    assert book["待核对"].max_row == 5
    assert read(tools, result["filename"])[:2] == b"PK"
    assert uploads.attachment(second, tools.user_id)[1].read_bytes() == buf.getvalue()
    with pytest.raises(BizError, match="找不到指定列"):
        work.execute(tools, "analyze_spreadsheets", {"inputs": inputs, "sum_columns": ["税额"]})
    with pytest.raises(BizError, match="重复计入"):
        work.execute(tools, "analyze_spreadsheets", {"inputs": inputs * 2})


def test_full_groups_and_late_rows(tools):
    text = "地区\t产量\n" + "\n".join(f"组{i}\t{i}" for i in range(201))
    fid = attach(tools, "地区.tsv", text.encode())
    page = work.execute(tools, "read_document_text", {"file_id": fid, "page": 6})
    assert '"202": ["组200", "200"]' in page["text"] and not page["more"]
    args = {"inputs": [{"file_id": fid}], "group_by": ["地区"], "sum_columns": ["产量"], "group_page": 9}
    totals = work.execute(tools, "analyze_spreadsheets", args)
    assert not totals["more"] and totals["group_count"] == 201 and totals["summary"]["columns"]["产量"]["sum"] == "20100"
    assert totals["groups"][-1]["group"] == {"地区": "组200"} and not tools.documents


@pytest.mark.parametrize("fmt", ["pptx", "docx", "pdf"])
def test_proposal_real_files_and_source_links(tools, fmt):
    source = tools.web_sources[0]["url"]
    args = {"title": "交付方案", "format": fmt, "subtitle": "内部核对稿",
            "sections": [{"heading": "计划", "points": ["进度核对" * 180, "核对依据" * 175, "分阶段核对进展"]},
                         {"heading": "验收", "points": ["现场验证"]}], "source_numbers": [1]}
    result = work.execute(tools, "create_proposal", args)
    assert result["reference_count"] == 1
    path = result["filename"]
    b = read(tools, path)
    assert result["filename"] in tools.documents
    view = preview(path, b, page=1, agent=True, layout=False)
    if fmt == "pdf":
        import pymupdf
        with pymupdf.open(stream=b, filetype="pdf") as doc:
            assert source in {link["uri"] for pg in doc for link in pg.get_links()}
            assert "现场验证" in "".join(pg.get_text() for pg in doc)
        assert view["pages"] > 1
    else:
        with ZipFile(io.BytesIO(b)) as z:
            assert any(source.encode() in z.read(name) for name in z.namelist() if name.endswith(".rels"))
        if fmt == "docx":
            assert "现场验证" in [p.text for p in Document(io.BytesIO(b)).paragraphs]
        else:
            deck = Presentation(io.BytesIO(b))
            assert len(deck.slides) == view["pages"] >= 5
            combined = "".join(s.text for page in deck.slides for s in page.shapes if s.has_text_frame)
            assert "现场验证" in combined and combined.count("进度核对") == 180 and "政策资料" in combined
            assert all(s.top + s.height <= deck.slide_height for page in deck.slides for s in page.shapes)
    assert work.execute(tools, "create_proposal", args)["filename"] != path


def test_citation_must_exist(tools):
    args = {"title": "方案", "format": "pptx", "sections": [{"heading": "步骤", "points": ["要点"]}],
            "source_numbers": [2]}
    with pytest.raises(BizError, match="来源编号"):
        work.execute(tools, "create_proposal", args)
    assert not tools.documents


def test_dispatch_round_trip_without_enterprise_actions(tools):
    tools.independent = True
    source = attach(tools, "合计.csv", "月份,数量\n一月,12\n二月,35".encode())
    text = tools.execute("read_document_text", {"file_id": source})
    assert text["ok"] and "月份" in text["text"]
    result = tools.execute("analyze_spreadsheets", {"inputs": [{"file_id": source}], "sum_columns": ["数量"]})
    assert result["ok"] and result["summary"]["columns"]["数量"]["sum"] == "47"
    report = tools.execute("create_proposal", {"title": "月报", "format": "pdf",
                                                "sections": [{"heading": "合计", "points": ["数量合计 47。"]}]})
    assert report["ok"]
    pdf_id = attach(tools, report["filename"], read(tools, report["filename"]))
    opened = tools.execute("read_document_text", {"file_id": pdf_id})
    assert opened["ok"] and "47" in opened["text"] and not opened["more"]
    assert not tools.execute("prepare_task_feedback", {})["ok"]
    assert not tools._business


def test_numeric_columns_keep_small_values_and_valid_excel_types(tools):
    wb = Workbook()
    wb.active.append(["编号", "实测值"])
    wb.active.append(["00001", 1.23e-7])
    wb.active.append(["00002", 0])
    buf = io.BytesIO()
    wb.save(buf)
    fid = attach(tools, "少量.xlsx", buf.getvalue())
    args = {"inputs": [{"file_id": fid}], "sum_columns": ["实测值"], "export_name": "数据"}
    out = tools.execute("analyze_spreadsheets", args)
    assert out["summary"]["columns"]["实测值"]["sum"] == "0.000000123"
    sheet = load_workbook(io.BytesIO(read(tools, out["filename"])))["清洗明细"]
    assert sheet["D2"].value == "00001" and sheet["E2"].value == 1.23e-7
    assert sheet["E3"].value == 0


def test_scanned_page_requires_real_recognition_and_preserves_pagination(tools, monkeypatch):
    import pymupdf
    from app.integration import llm
    from app.services import xiaoju_business as business

    with pymupdf.open() as book:
        book.new_page().draw_rect(pymupdf.Rect(40, 40, 160, 90), fill=(0, 0, 0))
        book.new_page().insert_text((40, 40), "Text page")
        data = book.tobytes()
    ident = attach(tools, "扫描回执.pdf", data)
    args = {"file_id": ident}
    monkeypatch.setattr(llm, "vision_enabled", lambda: False)
    with pytest.raises(BizError, match="尚未配置图像识别"):
        work.execute(tools, "read_document_text", args)
    meta = business.preview_file(ident, tools.user_id)
    assert meta["recognition"] == "unavailable" and not meta["text"] and meta["pages"] == 2
    monkeypatch.setattr(llm, "vision_enabled", lambda: True)
    def transcribe(system, prompt, image, **kwargs):
        assert "第 1 页（共 2 页）" in prompt and image.startswith(b"\xff\xd8")
        return "扫描页核对编号 A001"
    monkeypatch.setattr(llm, "vision", transcribe)
    page = work.execute(tools, "read_document_text", args)
    assert page["ok"] and page["method"] == "vision" and "A001" in page["text"]
    assert page["next_page"] == 2
    assert "Text page" in work.execute(tools, "read_document_text", {**args, "page": 2})["text"]
    assert "A001" in business.preview_file(ident, tools.user_id)["text"]
