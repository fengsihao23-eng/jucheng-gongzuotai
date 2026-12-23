"""A new conversation referencing an authorized KB attachment retains its own authorization."""
from uuid import uuid4

from sqlalchemy import delete, select

from app.core.config import settings
from app.core.storage import save_bytes
from app.models import KbDocument, LogOperation, SysFile, SysUser
from app.services import xiaoju_business as business, xiaoju_service as service, xiaoju_sessions as sessions
from tests.conftest import data


def test_business_attachment_reference_rechecks_source_and_omits_filename(db, client, login, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    queued = []
    monkeypatch.setattr(service._executor, "submit", lambda *args: queued.append(args[-1]))
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "songjia"))
    sid = "up-direct-" + uuid4().hex
    file = save_bytes(db, data=b"Calibration procedure for fixture 0912", filename="internal-0912.txt",
                      key="kb/" + sid, category="kb", uploader_id=user.id)
    current = save_bytes(db, data=b"Second revision", filename="second.txt",
                         key="kb/" + sid, category="kb", uploader_id=user.id)
    d = KbDocument(source="upload", source_doc_id=sid, title="合成测试", category="制度", status="published",
                   visible_depts=[user.dept_code], visibility="dept", uploader_id=user.id, file_id=current.id,
                   version="v2", content_text="第二版校准记录。", url="")
    db.add(d)
    db.commit()
    try:
        headers = login("songjia")
        read = business.BusinessExecutor(user.id).execute("kb.doc", {"path": {"doc_id": str(d.id)}})
        ref = {"source": "business", "id": read["result_id"], "file_id": file.id}
        api = "/api/v1/assistant"
        preview = data(client.post(api + "/files/preview", headers=headers, json=ref))
        assert "0912" in preview["text"]
        task = data(client.post(api + "/tasks", headers=headers, json={
            "message": "帮我分析选中内容", "reference": ref, "business_enabled": True}))
        assert "0912" in queued[-1]["excerpt"] and "_kb_document_id" not in queued[-1]
        assert sessions.load(user.id, task["session_id"])["knowledge_ids"] == [d.id]
        logs = list(db.scalars(select(LogOperation).where(
            LogOperation.action == "xiaoju.file.preview", LogOperation.target_id == read["result_id"])))
        assert len(logs) == 2 and all("filename" not in r.after and r.after["doc_id"] == d.id for r in logs)
        d.visible_depts = ["CP" if user.dept_code != "CP" else "CW"]
        db.commit()
        assert client.get(api + "/tasks/" + task["id"], headers=headers).status_code == 403
        assert client.get(api + "/sessions/" + task["session_id"], headers=headers).status_code == 403
        assert client.post(api + "/files/preview", headers=headers, json=ref).status_code == 403
    finally:
        db.rollback()
        db.execute(delete(KbDocument).where(KbDocument.id == d.id))
        db.execute(delete(SysFile).where(SysFile.id.in_([current.id, file.id])))
        db.commit()
