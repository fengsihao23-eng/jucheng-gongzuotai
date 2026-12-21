"""预览、文件交付、多轮附件与业务权限。"""
from io import BytesIO

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.response import BizError
from app.models import SysUser
from app.services import xiaoju_business as business, xiaoju_business_state as state, xiaoju_business_catalog as catalog
from app.services import xiaoju_office as office, xiaoju_sessions as sessions, xiaoju_service as service
from app.services import xiaoju_workspace as workspace, xiaoju_tools
from app.services.xiaoju_preview import preview
from tests.conftest import data

API = "/api/v1/assistant"
PREVIEW = API + "/files/preview"


@pytest.fixture
def account(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "assistant_workspace_root", tmp_path / "ws")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)
    return db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "admin"))


def test_upload_preview_and_scope(client, login, account):
    upload = data(client.post(API + "/business/files", files={"file": ("说明.md", "# 摘要\n内容".encode())}, headers=login("admin")))
    query = {"source": "upload", "id": upload["id"]}
    r = client.post(PREVIEW, json=query, headers=login("admin"))
    assert "no-store" in r.headers["cache-control"] and data(r)["text"] == "# 摘要\n内容"
    url = API + "/business/files/" + upload["id"]
    assert client.get(url, headers=login("admin")).content.decode().startswith("# 摘要")
    assert client.get(url, headers=login("zengli")).status_code == 403
    assert client.post(PREVIEW, json=query, headers=login("zengli")).status_code == 403
    assert client.post(PREVIEW, json=query).status_code == 401
    task = data(client.post(API + "/tasks", json={"message": "整理资料", "attachment_ids": [upload["id"]]}, headers=login("admin")))
    restored = data(client.get(API + "/sessions/" + task["session_id"], headers=login("admin")))
    assert restored["messages"][-1]["attachments"] == [upload]


def test_sheet_pagination_and_agent_access(account):
    from openpyxl import Workbook
    stream = BytesIO()
    book = Workbook()
    book.active.append(["简介"])
    ws = book.create_sheet("数据")
    for n in range(85):
        ws.append(["项目", n])
    book.save(stream)
    content = stream.getvalue()
    result = preview("明细.xlsx", content, sheet=1)
    assert result["more"] and result["sheets"] == ["Sheet", "数据"] and result["total"] == 85
    result = preview("明细.xlsx", content, sheet=1, page=2)
    assert not result["more"] and result["rows"][0] == ["项目", "80"]
    file = state.upload(account, "工作簿.xlsx", content)
    receipt = business.BusinessExecutor(account).execute("attachments.preview", {"body": {"file_id": file["id"], "page": 2, "sheet": 1}})
    assert receipt["data"]["next_page"] == 3
    row = receipt["data"]["sheets"][0]["rows"][0]
    assert row == {"原始行号": 13, "A": "项目", "B": "12"}
    assert "start" not in receipt["data"]


def test_pdf_slides_and_image(monkeypatch):
    from app.services import xiaoju_office_render as renderer
    def unavailable(*_):
        raise renderer.RenderUnavailable()
    monkeypatch.setattr(renderer, "office_pdf", unavailable)
    import pymupdf
    from pptx import Presentation
    from PIL import Image
    with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page().insert_text((72, 72), "Page two")
        content = doc.tobytes()
    result = preview("doc.pdf", content, page=2)
    assert result["pages"] == 2 and result["image"] and not result["more"]
    assert "Page two" in preview("doc.pdf", content, page=2, agent=True)["text"]
    slides = Presentation()
    slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = "第一张"
    slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = "第二张"
    buf = BytesIO()
    slides.save(buf)
    assert preview("汇报.pptx", buf.getvalue(), page=2)["blocks"][0]["text"] == "第二张"
    buf = BytesIO()
    Image.new("RGB", (60, 80)).save(buf, "PNG")
    assert preview("截图.png", buf.getvalue())["height"] == 80


def test_bad_files_do_not_leak_parsing_details():
    for name in ("bad.xlsx", "bad.docx", "bad.pdf", "bad.png", "unknown.exe"):
        with pytest.raises(BizError) as e:
            preview(name, b"private invalid data")
        assert "private" not in str(e.value)
    assert preview("金额.csv", '学校,"甲,乙"\nA,100'.encode("gb18030"))["rows"][0][1] == "甲,乙"


def test_office_output_and_workspace_access(account, login, client, tmp_path, monkeypatch):
    from app.services import xiaoju_office_render as renderer
    def unavailable(*_):
        raise renderer.RenderUnavailable()
    monkeypatch.setattr(renderer, "office_pdf", unavailable)
    from openpyxl import load_workbook
    sid = sessions.create(account)["id"]
    tools = xiaoju_tools.XiaoJuTools(account, session_id=sid)
    table = {"title": "项目", "columns": [{"key": "amount", "title": "金额"}, {"key": "label", "title": "原文"}],
             "rows": [{"amount": 1234.5, "label": "=1+2"}]}
    assert tools.execute("render_table_artifact", table)["ok"]
    created = tools.execute("create_office_document", {"title": "../汇报", "format": "xlsx"})
    assert created["ok"] and "/" not in created["filename"]
    content, _ = workspace.read_file(account, sid, created["filename"])
    ws = load_workbook(BytesIO(content)).active
    assert ws["A2"].value == 1234.5 and ws["B2"].data_type == "s"
    second = tools.execute("create_office_document", {"title": "../汇报", "format": "xlsx"})
    assert second["filename"] != created["filename"]
    query = {"source": "workspace", "id": sid, "path": created["filename"]}
    assert data(client.post(PREVIEW, json=query, headers=login("admin")))["rows"][1][1] == "=1+2"
    assert client.post(PREVIEW, json=query, headers=login("zengli")).status_code == 404
    outside = tmp_path / "secret.txt"
    outside.write_text("private")
    (workspace.folder(account, sid) / "link.txt").symlink_to(outside)
    for path in ("link.txt", "../secret.txt", "/secret.txt"):
        assert client.post(PREVIEW, json={**query, "path": path}, headers=login("admin")).status_code in {403, 404}
    name, content = office.build("汇报", "docx", "## 本月\n\n**核实**金额", tools.artifacts)
    simplified = preview(name, content)
    assert simplified["layout"] is False and "排版" in simplified["note"]
    blocks = simplified["blocks"]
    assert blocks[0]["text"] == "汇报" and blocks[-1]["cells"][1] == "=1+2"


def test_export_and_receipt_authorization(client, login, db, account, monkeypatch):
    from app.core.storage import save_bytes, file_brief
    task = data(client.post(API + "/tasks", json={"message": "测试报告"}, headers=login("admin")))
    service._change(service.task_root(), task["id"], lambda t: t.update(state="succeeded", message="已完成"))
    url = API + "/tasks/" + task["id"] + "/report?format=docx"
    assert client.get(url, headers=login("admin")).content.startswith(b"PK")
    assert client.get(url, headers=login("zengli")).status_code == 403
    file = save_bytes(db, data=b"a,b\n1,2", category="report", filename="receipt.csv")
    db.commit()
    monkeypatch.setattr(business, "read_result", lambda rid, uid: {"files": [file_brief(file)] if uid == account else []})
    query = {"source": "business", "id": "a" * 32, "file_id": file.id}
    assert data(client.post(PREVIEW, json=query, headers=login("admin")))["rows"][1] == ["1", "2"]
    assert client.post(PREVIEW, json={**query, "file_id": file.id + 1}, headers=login("admin")).status_code == 404
    assert client.post(PREVIEW, json=query, headers=login("zengli")).status_code == 404


def test_customer_service_queries_follow_menu(account, db):
    assert catalog.operations()["business_workbook.save_collection_receipt_review"].effect == "confirm"
    for user in ("zengli", "admin"):
        uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == user))
        p = business.principal(uid)
        ops = catalog.available(p, db)
        assert ("cs_workbench.xft_summary" in ops) == p.has_menu("service")
        assert not any("source" in key for key in ops if key.startswith("cs_workbench."))
    result = business.BusinessExecutor(account).discover("校付通咨询")
    assert any(op["operation_id"] == "cs_workbench.xft_summary" for op in result["operations"])


def test_attachment_units_and_chart_data(account):
    tools = xiaoju_tools.XiaoJuTools(account)
    tools.business.results.append({"operation_id": "attachments.preview", "data": {"rows": [["区域", "预算"], ["一区", 100]]}})
    spec = {"title": "预算", "categories": ["一区"], "series": [{"name": "预算", "data": [100]}], "chartType": "bar"}
    assert not tools.execute("render_chart_artifact", {**spec, "unit": "万元"})["ok"]
    assert tools.execute("render_chart_artifact", spec)["ok"]
    tools.business.results[0]["data"]["rows"][0][1] = "预算（元）"
    assert tools.execute("render_chart_artifact", {**spec, "unit": "元"})["ok"]
    for invalid in ([None], ["not a number"], [], [float("nan")]):
        assert not tools.execute("render_chart_artifact", {**spec, "series": [{"name": "预算", "data": invalid}]})["ok"]


def test_quoted_row_is_read_from_owned_file(client, login, account, monkeypatch):
    captured = []
    monkeypatch.setattr(service._executor, "submit", lambda *args: captured.append(args[-1]))
    original = state.upload(account, "example.csv", b"region,budget,actual\nA,100,125")
    ref = {"id": original["id"], "source": "upload", "row": 2}
    query = {"message": "这行的差额是多少", "attachment_ids": [original["id"]], "reference": ref}
    assert client.post(API + "/tasks", json=query, headers=login("zengli")).status_code == 403
    assert client.post(API + "/tasks", json={**query, "reference": {**ref, "row": 9}}, headers=login("admin")).status_code == 400
    assert client.post(API + "/tasks", json={**query, "reference": {**ref, "source": "workspace"}}, headers=login("admin")).status_code == 403
    data(client.post(API + "/tasks", json=query, headers=login("admin")))
    assert captured[0]["first_row"] == ["region", "budget", "actual"]
    assert captured[0]["row"] == 2 and "125" in captured[0]["excerpt"] and "region" not in captured[0]["excerpt"]


def test_preview_row_is_identical_across_agent_and_screen(account):
    import json
    from app.services.xiaoju_preview import excerpt
    data = ("区域,预算,实际\n" + "\n".join(f"{n}区,{320+n},457" for n in range(1, 110))).encode()
    upload = state.upload(account, "核对.csv", data)
    quote = excerpt("核对.csv", data, page=2, sheet=0, row=81)
    assert "page" not in quote
    assert json.loads(quote["excerpt"]) == {"A81": "80区", "B81": "400", "C81": "457"}
    page = business.preview_file(upload["id"], account, page=7)
    rows = page["sheets"][0]["rows"]
    assert rows[8] == {"原始行号": 81, "A": "80区", "B": "400", "C": "457"}
    assert rows[9]["原始行号"] == 82 and rows[9]["A"] == "81区"


def test_quotes_are_complete_json_and_reject_replaced_files():
    import json
    from app.services.xiaoju_preview import excerpt
    text = ("长文本，包含引号、制表符和换行符。\t\"\n" * 1600).encode()
    first = preview("资料.md", text)
    quote = excerpt("资料.md", text, page=1, sheet=0, file_revision=first["file_revision"])
    assert quote["partial"] and len(quote["excerpt"]) <= 6000
    assert text.decode().startswith(json.loads(quote["excerpt"]))
    with pytest.raises(BizError, match="文件已更新"):
        excerpt("资料.md", text + b"changed", page=1, sheet=0, file_revision=first["file_revision"])
    wide = (",".join("x" * 600 for _ in range(80)) + "\n").encode()
    row = excerpt("宽表.csv", wide, page=1, sheet=0, row=1)
    assert row["partial"] and len(row["excerpt"]) <= 6000
    assert json.loads(row["excerpt"])["A1"] == "x" * 600


def test_rotation_metadata_and_out_of_range_pages():
    import base64
    import pymupdf
    from PIL import Image
    image = Image.new("RGB", (28, 60))
    meta = Image.Exif()
    meta[274] = 6
    buf = BytesIO()
    image.save(buf, "JPEG", exif=meta)
    shown = preview("手机照片.jpg", buf.getvalue())
    actual = Image.open(BytesIO(base64.b64decode(shown["image"])))
    assert (shown["width"], shown["height"]) == actual.size == (60, 28)
    with pymupdf.open() as pdf:
        pdf.new_page()
        with pytest.raises(BizError, match="页码"):
            preview("一页.pdf", pdf.tobytes(), page=2)


def test_reference_rejects_same_path_with_new_content(client, login, account):
    sid = sessions.create(account)["id"]
    file = workspace.prepare(account, sid) / "同名文件.csv"
    file.write_text("第 1 版\n原记录")
    query = {"source": "workspace", "id": sid, "path": file.name}
    opened = data(client.post(PREVIEW, json=query, headers=login("admin")))
    ref = {**query, "row": 2, "file_revision": opened["file_revision"]}
    file.write_text("第 2 版\n新记录")
    result = client.post(API + "/tasks", json={"session_id": sid, "message": "核对这行", "reference": ref}, headers=login("admin"))
    assert result.status_code == 409 and "文件已更新" in result.json()["message"]
    assert sessions.load(account, sid)["messages"] == []
    latest = data(client.post(PREVIEW, json=query, headers=login("admin")))
    assert latest["file_revision"] != opened["file_revision"]
    ref["file_revision"] = latest["file_revision"]
    data(client.post(API + "/tasks", json={"session_id": sid, "message": "核对这行", "reference": ref}, headers=login("admin")))
