"""市场部 / 项目部定时任务。

- project_milestone_scan  每日 09:00：节点到期/延期扫描标红（PRD 6.5），到期前 3 天内提醒责任人一次，首次延期提醒责任人和项目经理
- project_weekly_progress 每周一 09:00：给每个项目经理推送其负责项目的周进度，汇总推送市场部与总办
- market_weekly_report    每周一 10:30：生成上周市场部重点项目周报，推送 SC-01/SC-02/ZB-01
- market_monthly_report   每月 1 日 11:00：生成上月市场部重点项目月报
"""
from datetime import date, timedelta

from sqlalchemy import or_, select

from app.core.deps import build_principal
from app.core.timeutil import last_week, prev_month, today, week_no
from app.jobs.registry import job
from app.jobs.operations import FEEDBACK_CRON, FEEDBACK_SCHEDULE, _deliver
from app.models import BizMilestoneLog, BizProject, BizProjectMilestone, SysNotify, SysUser
from app.services import key_projects, market_service, milestone_notices, notify_service
from app.services import project_service as ps

DUE_LEAD_DAYS = milestone_notices.LEAD_DAYS


@job("key_project_feedback_reminders", "重点和一般项目任务反馈提醒", FEEDBACK_CRON, FEEDBACK_SCHEDULE,
     idempotency=lambda _: f"key_project_feedback_reminders:{today()}")
def key_project_feedback_reminders(db, params):
    return _deliver(db, key_projects.scan_reminders(db))


def _day(params: dict) -> date:
    d = params.get("date")
    return date.fromisoformat(d) if d else today()


@job("project_milestone_scan", "项目节点到期/延期扫描", {"hour": 9, "minute": 0}, "每日 09:00",
     idempotency=lambda p: f"milestone_scan:{p.get('date') or today().isoformat()}")
def project_milestone_scan(db, params: dict) -> dict:
    from app.core.timeutil import utcnow
    T = _day(params)
    end = T + timedelta(days=DUE_LEAD_DAYS)
    node = BizProjectMilestone
    # 同一批排期先锁节点，提交队列以后再投递。正常重扫、强制重跑和多进程使用同一去重依据。
    query = (select(node, BizProject).join(BizProject, BizProject.id == node.project_id)
             .where(milestone_notices.actionable_clause(), BizProject.status.in_((2, 3, 4)),
                    or_(BizProject.is_key.is_(True), ~milestone_notices.has_task_plan()),
                    node.plan_date <= end,
                    or_(node.status != 4, node.alert_flag.is_(False)))
             .order_by(node.id).with_for_update(of=node).execution_options(populate_existing=True))
    rows = db.execute(query).all()
    prior = select(SysNotify).execution_options(include_removed_records=True).where(SysNotify.ref_type == "milestone",
        SysNotify.ref_id.in_([str(m.id) for m, _ in rows]), SysNotify.msg_type.in_(milestone_notices.TYPES))
    seen = {(n.msg_type, n.ref_id, n.user_id, milestone_notices.schedule(n)) for n in db.scalars(prior)}
    notices = []
    delayed = due = 0
    for m, proj in rows:
        if m.plan_date < T:
            before = ps._snap(m)
            m.status, m.alert_flag = 4, True
            db.add(BizMilestoneLog(project_id=proj.id, milestone_id=m.id, action="update", before=before,
                                   after=ps._snap(m), operator_id=None, source="system", created_at=utcnow()))
            delayed += 1
            kind, title = milestone_notices.DELAY, "项目节点延期"
            targets = {m.owner_id, proj.owner_id}
            content = (f"{proj.name}（{proj.project_code}）\n节点「{m.node_name}」计划 {m.plan_date} 完成，已延期。\n"
                       f"责任人：{m.owner.name if m.owner else '—'}；进展：{m.progress_note or '请尽快更新进展'}")
        elif m.status in (1, 2):
            due += 1
            kind, title = milestone_notices.DUE, "项目节点即将到期"
            targets = {m.owner_id}
            content = f"{proj.name}\n节点「{m.node_name}」计划 {m.plan_date} 完成。\n岗位职责：{m.duty or '—'}"
        else:
            continue
        if proj.is_key:
            continue
        users = []
        for uid in targets - {None}:
            if (kind, str(m.id), uid, m.plan_date) in seen:
                continue
            user = db.get(SysUser, uid)
            if user and key_projects.is_member(db, build_principal(user), proj):
                users.append(user)
        if users:
            notices.extend(notify_service.send(db, users, kind, title, content, defer=True,
                link=f"/projects/{proj.project_code}?milestone={m.id}&plan_date={m.plan_date}",
                ref_type="milestone", ref_id=str(m.id)))
    result = _deliver(db, notices)
    return {"rows": delayed + due, "message": f"新增延期 {delayed} 个，3 天内到期 {due} 个，新增提醒 {result['rows']} 人次"}


@job("project_weekly_progress", "项目周进度推送", {"day_of_week": "mon", "hour": 9, "minute": 0}, "每周一 09:00",
     idempotency=lambda p: f"project_weekly_progress:{p.get('week') or last_week()}")
def project_weekly_progress(db, params: dict) -> dict:
    week = params.get("week") or last_week()
    projects = db.scalars(select(BizProject).where(BizProject.is_deleted.is_(False), BizProject.status.in_([2, 3, 4]))
                          .order_by(BizProject.project_code)).unique().all()
    n = 0
    for project in projects:
        user = project.owner
        if not user or not ps.can_view(db, build_principal(user), project) or key_projects.is_paused(db, project):
            continue
        data = ps.weekly_progress(db, [project], week)
        notify_service.send(db, [user], "project_weekly", f"我负责的项目周进度 {data['week']}", ps.weekly_text(data),
                            link=key_projects.project_link(project), ref_type="project_weekly", ref_id=str(project.id))
        n += 1
    content, fname, data = ps.export_weekly_xlsx(db, list(projects), week, title=f"项目周进度汇总 {week}")
    ps.save_weekly_xlsx(db, content, fname, data, trigger=params.get("trigger", "schedule"))
    delayed = sum(len(r["delayed"]) for r in data["projects"])
    db.commit()
    return {"rows": n, "message": f"推送项目经理 {n} 人，汇总 {len(projects)} 个项目（延期节点 {delayed}）"}


def _push_report(db, res, title: str) -> int:
    t = res["data"]["totals"]
    content = (f"**{title}**\n重点项目 {t['projects']} 个，异常 {t['alert_projects']} 个；完成节点 {t['done_nodes']} 个，"
               f"延期节点 {t['delayed_nodes']} 个；本期新签 {market_service._wan(t['period_signed'])}，"
               f"本期回款 {market_service._wan(t['period_received'])}。\n初稿已生成，请润色后发布。")
    users = [u for u in notify_service.users_by_roles(db, ["SC-01", "SC-02", "ZB-01"])
             if market_service.can_read_project_report(db, build_principal(u), res["report"], team_only=True)]
    notify_service.send(db, users, "report", title, content, link="/market?tab=reports",
                        ref_type="rpt_report", ref_id=str(res["report"].id))
    return len(users)


@job("market_weekly_report", "市场部重点项目周报", {"day_of_week": "mon", "hour": 10, "minute": 30}, "每周一 10:30",
     idempotency=lambda p: f"market_weekly_report:{p.get('period') or last_week()}")
def market_weekly_report(db, params: dict) -> dict:
    period = params.get("period") or last_week()
    res = market_service.build_market_report(db, "weekly", period, trigger=params.get("trigger", "schedule"))
    n = _push_report(db, res, f"市场部重点项目周报 {period}")
    db.commit()
    return {"rows": res["data"]["totals"]["projects"], "message": f"{period} 周报已生成，推送 {n} 人"}


@job("market_monthly_report", "市场部重点项目月报", {"day": 1, "hour": 11, "minute": 0}, "每月 1 日 11:00",
     idempotency=lambda p: f"market_monthly_report:{p.get('period') or prev_month(f'{today():%Y-%m}')}")
def market_monthly_report(db, params: dict) -> dict:
    period = params.get("period") or prev_month(f"{today():%Y-%m}")
    res = market_service.build_market_report(db, "monthly", period, trigger=params.get("trigger", "schedule"))
    n = _push_report(db, res, f"市场部重点项目月报 {period}")
    db.commit()
    return {"rows": res["data"]["totals"]["projects"], "message": f"{period} 月报已生成，推送 {n} 人"}


def _general_report(db, params, period_type, period):
    result = market_service.build_market_report(db, period_type, period, trigger=params.get("trigger", "schedule"), is_key=False)
    db.commit()
    return {"rows": result["data"]["totals"]["projects"], "message": f"已生成 {result['report'].title}"}


@job("general_weekly_report", "一般项目周报", {"day_of_week": "mon", "hour": 10, "minute": 30}, "每周一 10:30",
     idempotency=lambda p: f"general_weekly_report:{p.get('period') or last_week()}")
def general_weekly_report(db, params):
    return _general_report(db, params, "weekly", params.get("period") or last_week())


@job("general_monthly_report", "一般项目月报", {"day": 1, "hour": 11, "minute": 0}, "每月 1 日 11:00",
     idempotency=lambda p: f"general_monthly_report:{p.get('period') or prev_month(f'{today():%Y-%m}')}")
def general_monthly_report(db, params):
    return _general_report(db, params, "monthly", params.get("period") or prev_month(f"{today():%Y-%m}"))


__all__ = ["project_milestone_scan", "project_weekly_progress", "market_weekly_report", "market_monthly_report",
           "week_no"]
