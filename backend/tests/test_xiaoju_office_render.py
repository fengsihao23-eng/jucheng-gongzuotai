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
        return b"%PDF-render-test"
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
        colors = img.convert("RGB").resize((300, 300)).get_flattened_data()
        assert sum(b > 190 and r < 100 and g < 150 for r, g, b in colors) > 100
        assert sum(110 < g < 200 and r < 65 and 80 < b < 170 for r, g, b in colors) > 200
        second = view.excerpt(name, data, page=2, sheet=0, layout=True)
        assert ("复核建议" if word else "隐藏页") in second["excerpt"]
        article = view.preview(name, data, page=2, agent=True)
        assert "image" not in article and "thumbnails" not in article
        with pytest.raises(BizError, match="页码"):
            view.preview(name, data, page=first["pages"] + 1)
