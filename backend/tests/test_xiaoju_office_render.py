"""Office 预览按实页展示、引用、隔离与退化行为。"""
import base64
import io
import shutil
from zipfile import ZipFile

import pytest
from PIL import Image

from app.core.config import settings
from app.core.response import BizError
from app.services import xiaoju_office_render as render, xiaoju_preview as view
from tests.office_layout_samples import samples


def test_cache_is_scoped_and_invalidated_by_content(tmp_path, monkeypatch):
    monkeypatch.setattr(render.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(settings, "assistant_sandbox_enabled", True)
    calls = []
    def run(ext, data):
        calls.append(ext)
        return b"%PDF-render-test\n%%EOF"
    monkeypatch.setattr(render, "_docker_pdf", run)
    data = samples()["report.docx"]
    render.office_pdf("docx", data, 10)
    render.office_pdf("docx", data, 10)
    render.office_pdf("docx", data, 11)
    render.office_pdf("docx", data + b" ", 11)
    assert len(calls) == 3
    monkeypatch.setattr(render, "TTL", 0)
    render.office_pdf("docx", data, 10)
    assert len(calls) == 4
    with pytest.raises(BizError):
        render.office_pdf("pptx", data, 11)
    with pytest.raises(BizError):
        render.office_pdf("doc", b"plaintext", 11)


def test_office_zip_limits_and_no_incorrect_quote(monkeypatch):
    bad = io.BytesIO()
    with ZipFile(bad, "w") as z:
        z.writestr("unrelated", "not a Word document")
    with pytest.raises(BizError):
        view.preview("report.docx", bad.getvalue())

    def unavailable(*_):
        raise render.RenderUnavailable()
    monkeypatch.setattr(render, "office_pdf", unavailable)
    data = samples()["report.docx"]
    assert view.preview("report.docx", data)["layout"] is False
    with pytest.raises(BizError, match="原版式"):
        view.excerpt("report.docx", data, page=1, sheet=0, layout=True)


@pytest.mark.skipif(not shutil.which("soffice"), reason="需在有 LibreOffice 的隔离测试环境运行")
def test_real_word_ppt_pages_and_graphics():
    for name, data in samples().items():
        word = name.endswith(".docx")
        first = view.preview(name, data, thumbnails=True)
        assert first["layout"] and first["size"] == len(data)
        assert first["pages"] == len(first["thumbnails"]) == (2 if word else 3)
        img = Image.open(io.BytesIO(base64.b64decode(first["image"])))
        assert max(img.size) >= 2400 and (img.height > img.width) == word
        # 图片为亮蓝色，原生图表的“实际”系列为青绿色。检查实际像素而非文件名。
        reduced = img.convert("RGB").resize((300, 300))
        colors = reduced.get_flattened_data()
        # 中文标题须真正显示，无字形时 PDF 仍可能返回正确的文字层。
        title = reduced.crop((26, 24, 140, 41) if word else (104, 17, 235, 49))
        assert sum(r < 140 and g < 160 and b > r + 30 for r, g, b in title.get_flattened_data()) > 40
        assert sum(b > 190 and r < 100 and g < 150 for r, g, b in colors) > 100
        assert sum(110 < g < 200 and r < 65 and 80 < b < 170 for r, g, b in colors) > 200
        second = view.excerpt(name, data, page=2, sheet=0, layout=True)
        assert ("复核建议" if word else "隐藏页") in second["excerpt"]
        article = view.preview(name, data, page=2, agent=True)
        assert "image" not in article and "thumbnails" not in article
        with pytest.raises(BizError, match="页码"):
            view.preview(name, data, page=first["pages"] + 1)


def test_simple_word_quotes_keep_same_segment_with_recovered_renderer(monkeypatch):
    """排版服务恢复时，也不能把界面第 2 段映射到 PDF 第 2 页或模型第 2 批。"""
    import json
    from docx import Document
    document = Document()
    for n in range(1, 82):
        document.add_paragraph(f"第 {n} 个内容块")
    buf = io.BytesIO()
    document.save(buf)
    content = buf.getvalue()

    def unavailable(*_):
        raise render.RenderUnavailable()

    monkeypatch.setattr(render, "office_pdf", unavailable)
    first = view.preview("长文档.docx", content)
    assert first["layout"] is False and first["more"]
    monkeypatch.setattr(render, "office_pdf", lambda *_: pytest.fail("简版翻页和引用不应再排版"))
    second = view.preview("长文档.docx", content, page=2, layout=False)
    ref = view.excerpt("长文档.docx", content, page=2, sheet=0, layout=False, file_revision=second["file_revision"])
    assert ref["segment"] == 2 and "page" not in ref and ref["partial"]
    assert json.loads(ref["excerpt"]) == second["blocks"]
    assert second["blocks"][0]["text"] == "第 66 个内容块"


def test_incomplete_render_never_poison_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(render.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(settings, "assistant_sandbox_enabled", True)
    data = samples()["report.docx"]
    monkeypatch.setattr(render, "_docker_pdf", lambda *_: b"%PDF-truncated")
    assert view.preview("测试.docx", data)["layout"] is False
    assert not list(tmp_path.rglob("*.pdf"))
    with pytest.raises(BizError, match="原版式"):
        view.preview("测试.docx", data, page=2, layout=True)
    monkeypatch.setattr(render, "_docker_pdf", lambda *_: b"%PDF-test\n%%EOF")
    assert render.office_pdf("docx", data, 1) == b"%PDF-test\n%%EOF"
    cached, = tmp_path.rglob("*.pdf")
    cached.write_bytes(b"interrupted")
    assert render.office_pdf("docx", data, 1) == b"%PDF-test\n%%EOF"


def test_long_deck_thumbnail_groups_and_agent_text(monkeypatch):
    import pymupdf
    with pymupdf.open() as pdf:
        for i in range(8):
            pdf.new_page(width=960, height=540).insert_text((44, 70), f"Slide {i+1}")
        content = pdf.tobytes()
    monkeypatch.setattr(render, "office_pdf", lambda *_: content)
    data = samples()["slides.pptx"]
    for index, expected in ((1, [1, 2, 3, 4, 5, 6]), (7, [7, 8])):
        result = view.preview("长稿.pptx", data, page=index, thumbnails=True)
        assert [thumb["page"] for thumb in result["thumbnails"]] == expected
        assert result["more"]
    last = view.preview("长稿.pptx", data, page=8)
    assert "thumbnails" not in last and not last["more"]
    quote = view.excerpt("长稿.pptx", data, page=8, sheet=0, layout=True, file_revision=last["file_revision"])
    assert quote["page"] == 8 and "Slide 8" in quote["excerpt"] and quote["partial"]
