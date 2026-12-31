"""总经办领域定时任务（PRD 6.5）：看板晨报推送、周报/月报催交、企微汇报同步、合同归档回款刷新。"""
from datetime import date, timedelta

from app.core.timeutil import month_range, now, today, week_no
from app.jobs.registry import job
from app.services import board_service, contract_service, dict_service, notify_service
from app.services import submission_service as ss


def _date(params: dict) -> date:
    return date.fromisoformat(params["date"]) if params.get("date") else today()


@job("morning_board_push", "看板晨报快照+企微推送", {"hour": 8, "minute": 0}, "每日 08:00",
     idempotency=lambda p: f"morning:{p.get('date') or today()}")
def morning_board_push(db, params):
    d = _date(params)
    r = board_service.build_morning_report(db, d)
    rule = dict_service.get(db, "notify_rule", "morning_report") or {}
    users = notify_service.users_by_roles(db, rule.get("roles") or ["ZB-01", "ZB-02"])
    from app.core.deps import build_principal
    from app.services import business_workbook, contract_workbook_sync
    source = business_workbook.configured_source(db)
    if source is not None:
        users = [u for u in users if contract_workbook_sync.can_view(build_principal(u), source.config)]
    from app.core.storage import signed_url
    img = signed_url(r["image_file"], ttl=86400, absolute=True)
    from app.core.config import settings
    board_url = settings.public_base_url.rstrip("/") + "/board"
    content = r["text_markdown"] + f"\n\n[查看晨报卡片]({img})　[打开实时看板]({board_url})"
    notifications = []
    for full, body in ((True, content), (False, f"请打开[经营看板]({board_url})查看本人范围内的晨报数据。")):
        recipients = [u for u in users if u.all_business_access == full]
        if recipients:
            notifications.extend(notify_service.send(db, recipients, "morning_report", f"经营晨报 {d:%m-%d}",
                                                    body, link="/board", ref_type="morning_summary", ref_id=str(d)))
    try:  # 晨报快照入报表库（可追溯）
        from app.models import RptReport
        db.add(RptReport(report_type="morning_report", period=d.isoformat(), title=f"经营晨报 {d}",
                         metrics=__import__("app.core.response", fromlist=["encode"]).encode(r["summary"]),
                         file_ids=[r["image_file"].id], trigger=params.get("trigger", "schedule")))
    except Exception:  # noqa: BLE001
        pass
    db.commit()
    count = sum(r.channel == "inapp" and r.send_status == 1 for r in notifications)
    external = [r for r in notifications if r.channel == "wecom_app"]
    sent = sum(r.send_status == 1 for r in external)
    from app.core.config import settings
    channel = "企微接口已接受" if settings.source_mode("wecom") == "live" else "企微联调"
    return {"rows": count, "status": "partial" if sent < len(external) or count < len(users) else "success",
            "message": f"晨报站内通知 {count} 人，{channel} {sent} 人，待核对 {len(external) - sent} 人"}


def _reminder_kinds(d: date) -> list[str]:
    kinds = []
    if d.weekday() == 4:
        kinds.append("weekly")
    _, me = month_range(ref=d)
    if d.day <= 3 or d >= me - timedelta(days=2):  # 月末 3 天 / 月初 3 日
        kinds.append("monthly")
    return kinds


@job("journal_reminder", "周报/月报未提交催交", {"hour": 17, "minute": 0}, "每周五 17:00（周报）；月末/月初 3 日 17:00（月报）",
     idempotency=lambda p: f"journal_reminder:{p.get('kind') or 'auto'}:{p.get('period') or p.get('date') or today()}")
def journal_reminder(db, params):
    d = _date(params)
    kinds = [params["kind"]] if params.get("kind") else _reminder_kinds(d)
    if not kinds:
        return {"status": "skipped", "rows": 0, "message": f"{d} 非周报/月报催交日，跳过"}
    out, total, incomplete = [], 0, False
    for k in kinds:
        period = params.get("period") or (week_no(d) if k == "weekly" else ss.current_period("monthly", d))
        r = ss.remind(db, k, period, summary_to_exec=True)
        total += r["count"]
        delivery = r["delivery"]
        incomplete |= bool(delivery["retrying"] or delivery["undelivered"] or delivery["skipped"])
        outbound = "企微联调" if delivery["mode"] == "mock" else "企微接口已接受"
        out.append(f"{ss.TYPES[k]} {period} 站内通知 {r['count']} 人，{outbound} {delivery['sent']} 人，"
                   f"待重试 {delivery['retrying']} 人，未送达 {delivery['undelivered']} 人，跳过 {delivery['skipped']} 人")
    return {"rows": total, "status": "partial" if incomplete else "success", "message": "；".join(out)}


@job("oa_journal_sync", "企微汇报记录补同步", None, "手动")
def oa_journal_sync(db, params):
    end = now()
    hours = int(params.get("hours", 3))
    r = ss.sync_journals(db, end - timedelta(hours=hours), end)
    board_service.invalidate()
    return r


@job("contract_payment_refresh", "合同归档回款关联刷新", {"day_of_week": "mon", "hour": 7, "minute": 30}, "每周一 07:30",
     idempotency=lambda p: f"contract_payment_refresh:{p.get('date') or week_no(today())}")
def contract_payment_refresh(db, params):
    return contract_service.refresh_archived(db)
