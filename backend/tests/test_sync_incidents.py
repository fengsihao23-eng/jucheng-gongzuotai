"""Synthetic job failures must not generate a cascade of enterprise messages."""
import time
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.timeutil import utcnow
from app.models import SysNotify
from app.services import notify_service as notices, wecom_cli_service as cli
from app.services.xiaoju_tools import private_write
from tests.test_admin_department_roles import isolated_db  # noqa: F401
from tests.test_wecom_cli import connection  # noqa: F401


def test_transient_alerts_merge_and_keep_business_notifications(isolated_db,monkeypatch):
    db = isolated_db
    sent = []
    monkeypatch.setattr(notices,"_deliver",lambda db,rows,*a:sent.extend(rows))
    users = notices.users_by_roles(db,["ADMIN-01"])
    for job in ("客服","欠费","校付通","客服"):
        notices.alert_admins(db,"定时任务失败：" + job,"暂时无法核实企业微信连接",binding_state="unavailable")
    q = select(SysNotify).where(SysNotify.ref_id == "wecom:unavailable")
    rows = db.scalars(q).all()
    assert rows and len(rows)==len(set(n.user_id for n in rows))
    assert all(r.channel=="inapp" for r in rows) and not sent
    notices.alert_admins(db,"手工重跑","failed",manual=True)
    assert not sent
    for i in range(3):
        notices.alert_admins(db,"其他定时任务失败","其他异常")
    assert sent and len(sent)==len({n.user_id for n in sent})
    sent.clear()
    notices.send(db,users,"approval","新审批","正常消息")
    assert sent and all(n.msg_type=="approval" for n in sent)


def test_expired_alert_is_distinct_from_unavailable_and_stale_queue_is_not_retried(isolated_db,monkeypatch):
    db = isolated_db
    uid = notices.users_by_roles(db,["ADMIN-01"])[0].id
    before = SysNotify(msg_type="job_failed",title="旧提醒",content=cli.MESSAGES["unavailable"],
                       user_id=uid,channel="wecom_app",send_status=2,retry_count=1)
    db.add(before)
    db.flush()
    monkeypatch.setattr(notices,"get_wecom",lambda:pytest.fail("旧连接告警不能再推"))
    notices.deliver_pending(db,[before.id])
    notices._deliver(db,[before])
    assert before.retry_count==notices.MAX_RETRY and before.send_status==2
    delivery=[]
    monkeypatch.setattr(notices,"_deliver",lambda db,rows,*a:delivery.extend(rows))
    notices.alert_admins(db,"网络不通","网络暂不可用",binding_state="unavailable")
    notices.alert_admins(db,"授权失效","应提示",binding_state="expired")
    assert delivery and all(r.ref_id=="wecom:expired" for r in delivery)


def test_reader_recheck_uses_original_binding_and_strict_identity(connection,monkeypatch):
    uid, manifest, calls = connection
    checked=[]
    monkeypatch.setattr(cli,"_probe",lambda config,args:checked.append(args))
    monkeypatch.setattr(cli,"check_identity",lambda config,services,ident: ident==uid)
    cli._mark(uid,manifest,"unavailable")
    def stale(state):
        private_write(cli.home(uid)/"connection.json",{"binding_id":manifest["binding_id"],
                      "state":state,"checked_at":time.time()-120})
    assert cli.recover_sync_reader(uid,manifest["binding_id"]) is None
    for state in ("expired","identity_mismatch","identity_unverified","ready"):
        stale(state)
        assert cli.recover_sync_reader(uid,manifest["binding_id"]) is None
    stale("unavailable")
    assert cli.recover_sync_reader(uid,uuid4().hex) is None
    assert not checked
    assert cli.recover_sync_reader(uid,manifest["binding_id"])=="ready"
    assert cli.saved_binding(uid)["binding_id"]==manifest["binding_id"]
    assert checked==[["auth","show","--status"]]
    stale("unavailable")
    monkeypatch.setattr(cli,"check_identity",lambda *a: False)
    assert cli.recover_sync_reader(uid,manifest["binding_id"])=="identity_unverified"
    assert cli.binding(uid) is None and not calls
