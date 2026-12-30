"""月报名单只影响指定期间和月报催交，测试不对外发送。"""
from copy import deepcopy

import pytest
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.response import BizError
from app.core.timeutil import now
from app.models import OaSubmission, SysNotify, SysUser
from app.services import dict_service, notify_service, report_service, submission_service as ss

MONTH = "2026-12"


@pytest.fixture
def roster(db):
    original = dict_service.get(db, "report_rule", "submit")
    before = {kind: [u.id for u in ss.required_users(db, kind)] for kind in ss.TYPES}
    known = db.scalar(select(SysUser).where(SysUser.wecom_userid == "wangting"))
    extra = SysUser(wecom_userid="test_monthly_only", name="测试部门负责人", department_id=known.department_id,
                    status=1, workbench_enabled=True)
    db.add(extra)
    db.flush()
    entries = [{"userid": u.wecom_userid, "name": u.name, "dept_code": u.dept_code} for u in (known, extra)]
    new = deepcopy(original)
    new["monthly"].update(roster_from=MONTH, roster=entries)
    dict_service.put(db, "report_rule", "submit", new)
    db.commit()
    yield known, extra, before
    db.rollback()
    dict_service.put(db, "report_rule", "submit", original)
    db.execute(delete(OaSubmission).where(OaSubmission.user_id.in_([known.id, extra.id]),
                                         OaSubmission.report_type == "monthly", OaSubmission.period == MONTH))
    db.delete(extra)
    db.commit()


def test_period_statistics_and_reports(db, roster):
    known, extra, previous = roster
    assert extra.id not in previous["monthly"]
    for kind in ("weekly", "daily"):
        assert [u.id for u in ss.required_users(db, kind)] == previous[kind]
    older = ss.stats(db, "monthly", "2026-11")
    assert older["required"] == len(previous["monthly"]) and not older["named_roster"]
    db.add(OaSubmission(user_id=known.id, report_type="monthly", period=MONTH, submit_time=now()))
    db.flush()
    result = ss.stats(db, "monthly", MONTH, True)
    assert result["required"] == 2 and result["submitted"] == 1 and result["rate"] == .5
    assert result["missing"][0]["user_id"] == extra.id and not result["missing"][0]["consecutive"]
    assert result["trend"][-2]["required"] == older["required"]
    assert result["prev_rate"] == older["rate"] == result["trend"][-2]["rate"]
    assert ss.stats(db, "monthly", "2027-01")["required"] == 2
    report = report_service.submission_rate(db, "monthly", MONTH)
    assert report["must"] == 2 and report["submitted"] == 1


def test_manual_scheduled_and_retry_recipients(db, roster, monkeypatch):
    known, extra, previous = roster
    outsider = db.get(SysUser, next(i for i in previous["monthly"] if i != known.id))
    db.add(OaSubmission(user_id=known.id, report_type="monthly", period=MONTH, submit_time=now()))
    db.flush()
    sent = []
    def record(db, users, kind, title, *args, **kwargs):
        sent.extend((u.id, title) for u in users)
        return []

    monkeypatch.setattr(notify_service, "send", record)
    monkeypatch.setattr(notify_service, "users_by_roles", lambda *_: [outsider, known])
    assert ss.remind(db, "monthly", MONTH, [known.id, outsider.id])["delivery"]["requested"] == 0
    assert not sent
    result = ss.remind(db, "monthly", MONTH, summary_to_exec=True)
    assert result["delivery"]["requested"] == 1
    assert sent == [(extra.id, "月报提交提醒（2026-12）"), (known.id, "月报提交情况（2026-12）")]
    ss.remind(db, "monthly", "2026-11", [outsider.id])
    assert all(uid != outsider.id for uid, _ in sent)
    retry = [SysNotify(user_id=u.id, ref_type="submission", ref_id="monthly:" + MONTH,
                       title="月报提交提醒（2026-12）", channel="wecom_app", msg_type="reminder") for u in (known, outsider)]
    notify_service._deliver(db, retry)
    assert all(r.send_status == 2 and r.retry_count == notify_service.MAX_RETRY for r in retry)


def test_missing_replica_member_has_no_login_or_reminder(db, roster, monkeypatch):
    rule = ss.rule(db)
    rule["monthly"]["roster"].append({"userid": "not_local", "name": "未建档", "dept_code": "CW"})
    dict_service.put(db, "report_rule", "submit", rule)
    monkeypatch.setattr(settings, "scheduler_sync_only", True)
    result = ss.stats(db, "monthly", MONTH)
    assert result["required"] == 3 and not result["missing"][-1]["remindable"]
    assert result["missing"][-1]["user_id"] is None
    assert db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "not_local")) is None


def test_empty_or_invalid_roster_never_falls_back(db, roster):
    rule = ss.rule(db)
    rule["monthly"]["roster"] = []
    dict_service.put(db, "report_rule", "submit", rule)
    assert ss.stats(db, "monthly", MONTH)["required"] == 0
    rule = deepcopy(rule)
    rule["monthly"]["roster"] = [None]
    dict_service.put(db, "report_rule", "submit", rule)
    with pytest.raises(BizError):
        ss.stats(db, "monthly", MONTH)
