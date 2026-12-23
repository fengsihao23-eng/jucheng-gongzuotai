"""Synthetic Word tenders and HR records. Do not use an employee's actual upload."""
import io
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

import pytest
from docx import Document

from app.api.kb import _read_upload
from app.core.response import BizError
from app.services import kb_extract, kb_privacy, smart_intake
from tests.conftest import data


def _tender(*, private=False, large=False):
    doc = Document()
    doc.add_heading("业务投标文件 " + uuid4().hex, 1)
    doc.add_paragraph("请列出主要负责人的姓名。")
    doc.add_paragraph("系统交付周期、功能清单和验收要求。" * 30)
    doc.add_paragraph("设备运维咨询请拨打联系电话。")
    doc.add_paragraph("安装调试后，交付清单由项目经理验收。" * 30)
    doc.add_paragraph("公司开户行与对公结算资料请另附证明。")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).merge(tbl.cell(0, 1)).text = "技术要求"
    tbl.cell(1, 1).text = "三年保修"
    if private:
        nested = tbl.cell(1, 0).add_table(rows=1, cols=3)
        for idx, label in enumerate(("姓名", "工号", "入职日期")):
            nested.cell(0, idx).text = label
    buf = io.BytesIO()
    doc.save(buf)
    if large:
        # Stored custom XML simulates a large Office package without committing binary fixtures.
        with ZipFile(buf, "a", compression=ZIP_STORED) as archive:
            archive.writestr("customXml/sample.xml", b"<fixture>" + b"x"*6_760_000 + b"</fixture>")
    return buf.getvalue()


def test_ordinary_bid_labels_can_be_previewed_and_submitted(client, login):
    h = login("admin")
    attachment = ("合成投标文件.docx", _tender(large=True))
    assert 6.45 < len(attachment[1]) / 2**20 < 6.55
    body = kb_extract.extract_text(attachment[1], attachment[0])
    assert body.startswith("## 业务投标文件") and "三年保修" in body and body.count("技术要求") == 1
    assert not kb_privacy.sensitive(body)
    info = data(client.post("/api/v1/kb/suggest", headers=h, files={"file": attachment}))
    assert info["chars"] == len(body)
    uploaded = data(client.post("/api/v1/kb/docs", headers=h, files={"file": attachment},
                                data={"category": "方案模板", "subcategory": "投标文件", "visibility": "private"}))
    assert uploaded["status"] == "published" and uploaded["visibility"] == "private"


@pytest.mark.parametrize("name,content", [
    ("售前方案.docx", _tender(private=True)),
    ("合规投标文件.txt", ("设备性能说明。" * 95_000 + "\n姓名 | 性别 | 联系电话").encode()),
    ("投标应答.txt", b"synthetic 11010119900101001X"),
    ("投标报价.txt", "售后条款随投标响应附在职人员信息登记表".encode()),
    ("项目报价.txt", "身份证正反面复印件说明".encode()),
    ("员工登记表.docx", _tender()),
], ids=["nested", "late", "id", "roster", "copy", "filename"])
def test_personnel_blocked_before_ai_even_in_tender(client, login, monkeypatch, name, content):
    monkeypatch.setattr(smart_intake, "describe_document", lambda *a: pytest.fail("不得提交模型"))
    h = login("admin")
    for path in ("suggest", "docs"):
        resp = client.post("/api/v1/kb/" + path, headers=h, files={"file": (name, content)},
                           data={"category": "方案模板", "subcategory": "投标文件"})
        assert resp.status_code == 400 and resp.json()["message"] == kb_privacy.NOTICE


def test_complete_scanning_and_explicit_upload_limit():
    assert kb_privacy.sensitive("项目" * 63_998 + "姓名，工号，入职日期")
    assert kb_privacy.sensitive("示例" * 280_000 + "１２３４５６１９９９０１０１００１Ｘ")
    assert kb_privacy.sensitive(["姓名", "性别", "联系电话"])
    assert kb_privacy.sensitive("姓名：示例手机号码：示例开户行：示例支行")
    assert kb_privacy.sensitive("1 110101199901010010 2")
    assert kb_privacy.sensitive("姓名：示例\n员工编号：示例工号\n出生日期：待确认")
    assert not kb_privacy.sensitive("企业法定代表人姓名。公开招标人联系电话。投标单位开户行。")
    with pytest.raises(BizError, match="超过"):
        _read_upload(SimpleNamespace(file=None, size=50 * 1024**2 + 1))



def test_retry_in_flight_creates_one_document(client, login, db):
    from concurrent.futures import ThreadPoolExecutor
    import hashlib
    from threading import Barrier
    from sqlalchemy import select

    from app.models import KbDocument

    body = _tender()
    h = login("admin")
    barrier = Barrier(2)

    def send():
        barrier.wait(timeout=8)
        return client.post("/api/v1/kb/docs", headers=h, files={"file": ("同一份原件.docx", body)},
                           data={"category": "方案模板", "visibility": "private"})

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: send(), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    saved = next(data(r) for r in results if r.status_code == 200)
    duplicate = next(r.json() for r in results if r.status_code == 409)
    assert duplicate["data"]["doc_id"] == saved["id"]
    ids = db.scalars(select(KbDocument.id).where(KbDocument.sha256 == hashlib.sha256(body).hexdigest()))
    assert list(ids) == [saved["id"]]


def test_embedded_roster_is_checked_before_model(client, login, monkeypatch):
    from tests.test_kb_imports import _xlsx
    embedded = _xlsx([["姓名", "员工编号", "入职日期"], ["虚构", "sample", "示例日期"]])
    candidate = io.BytesIO(_tender())
    with ZipFile(candidate, "a") as archive:
        archive.writestr("word/embeddings/Worksheet1.xlsx", embedded)
    monkeypatch.setattr(smart_intake, "describe_document", lambda *a: pytest.fail("不得提交模型"))
    for command in ("suggest", "docs"):
        response = client.post("/api/v1/kb/" + command, headers=login("admin"),
                               files={"file": ("业务文件.docx", candidate.getvalue())})
        assert response.status_code == 400 and response.json()["message"] == kb_privacy.NOTICE


def test_qualification_requirements_are_not_filled_personnel_records(client, login, monkeypatch):
    from app.integration import llm
    from tests.test_kb_imports import _docx

    monkeypatch.setattr(llm, "enabled", lambda: False)
    body = _docx("投标人须提供法定代表人身份证复印件，需加盖单位公章。", "企业开户账号应与投标人名称一致。",
                 "请提供授权代表姓名、联系电话及身份证号码。", heading="投标须知 " + uuid4().hex)
    h = login("admin")
    attachment = ("投标文件.docx", body)
    data(client.post("/api/v1/kb/suggest", files={"file": attachment}, headers=h))
    data(client.post("/api/v1/kb/docs", headers=h, files={"file": attachment},
                     data={"category":"方案模板", "subcategory":"投标文件", "visibility":"private"}))


@pytest.mark.parametrize("line", [
    "投标人须提供法定代表人身份证号码：12345619990101001X。",
    "请提供身份证复印件。证件 12345619990101001X。",
    "请提供企业开户账号：6211234567891234。",
    "企业开户账号为某银行开户。", "姓名 | 工号 | 电话", "附件：法定代表人身份证复印件",
    "投标人须填写在职人员信息登记表。", "员工银行卡号", "必须填写身份证号码：****。",
])
def test_identifying_evidence_overrides_requirement_language(line):
    assert kb_privacy.sensitive(line)


def test_picture_next_to_credential_caption_never_reaches_model(client, login, monkeypatch):
    from PIL import Image
    doc = Document()
    doc.add_paragraph("须提供法定代表人身份证复印件。")
    picture = io.BytesIO()
    Image.new("RGB", (100, 70), "gray").save(picture, format="PNG")
    doc.add_picture(picture)
    raw = io.BytesIO()
    doc.save(raw)
    monkeypatch.setattr(smart_intake, "describe_document", lambda *a: pytest.fail("不得提交模型"))
    for command in ("suggest", "docs"):
        response = client.post("/api/v1/kb/" + command, headers=login("admin"),
                               files={"file": ("投标文件.docx", raw.getvalue())})
        assert response.status_code == 400 and response.json()["message"] == kb_privacy.NOTICE
