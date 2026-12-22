"""人事定时任务：合同、试用期及车辆到期扫描，月度考勤与人力分析。"""
from app.core.deps import build_principal
from app.core.storage import file_brief
from app.core.timeutil import now, prev_month, today
from app.jobs.registry import job
from app.services import attendance_service as att
from app.services import hr_service, notify_service


@job("hr_contract_alert", "合同/试用期到期扫描", {"hour": 9, "minute": 0}, "每日 09:00",
     idempotency=lambda p: f"hr_alert:{p.get('date') or today().isoformat()}")
def hr_contract_alert(db, params):
    r = hr_service.scan_alerts(db, notify=params.get("notify", True))
    db.commit()
    return {"rows": r["created"], "message": f"命中 {r['hits']} 条（新增 {r['created']}），通知 {r['notified_users']} 人；"
                                            f"提前量 合同 {r['rule']['contract_lead_days']} 天 / 试用期 {r['rule']['probation_lead_days']} 天"}


@job("hr_monthly_analysis", "月度考勤汇总与人力分析 PPT", {"day": 2, "hour": 9, "minute": 30}, "每月 2 日 09:30",
     idempotency=lambda p: f"hr_monthly:{p.get('period') or prev_month(f'{today():%Y-%m}')}")
def hr_monthly_analysis(db, params):
    period = params.get("period") or prev_month(f"{today():%Y-%m}")
    hr_users = [u for u in notify_service.users_by_roles(db, ["RS-01"])
                if hr_service.eligible_notice(build_principal(u), "hr_monthly")]
    ppt = hr_service.build_ppt(db, period)
    lines = [f"**{period} 月度人力分析**", hr_service.analysis_brief(db, period)]
    att_file = None
    if att.latest_import(db, period):
        s = att.attendance_summary(db, period)
        att_file = s["file"]
        lines.append(s["analysis"].split("\n")[0])
        lines.append(f"[考勤汇总表]({att_file['url']})")
    else:
        lines.append(f"> {period} 考勤 Excel 尚未导入，请在人事中心上传后重新生成考勤汇总。")
    lines.append(f"[人力分析 PPT 初稿]({file_brief(ppt)['url']})")
    notify_service.send(db, hr_users, "hr_monthly", f"{period} 考勤汇总与人力分析", "\n".join(lines),
                        link="/hr?tab=analysis", ref_type="hr_monthly", ref_id=period)
    db.commit()
    return {"rows": 1 + bool(att_file), "message": f"{period} PPT 已生成，推送 HR {len(hr_users)} 人"}


@job("hr_vehicle_alert", "车辆保险、年检与保养提醒", {"hour": "9,16", "minute": 10}, "每日 09:10、16:10",
     idempotency=lambda p: f"hr_vehicle_alert:{now():%Y-%m-%d:%H}" if p.get("notify", True) else None)
def hr_vehicle_alert(db, params):
    from app.services import vehicle_notices

    result = vehicle_notices.scan(db, notify=params.get("notify", True))
    db.commit()
    if result["pending_ids"]:
        db.expire_all()
        notify_service.deliver_pending(db, result["pending_ids"])
        db.commit()
    return {"rows": result["queued"], "message": f"车辆提醒命中 {result['hits']} 项，"
            f"新增 {result['queued']} 条，涉及 {result['recipients']} 位责任人"}


@job("hr_vehicle_intake", "小聚整理车辆档案", {"minute": "8,38"}, "每小时第 8、38 分钟")
def hr_vehicle_intake(db, params):
    from app.services import vehicle_intake
    result = vehicle_intake.organize(db)
    db.commit()
    return {"rows": result["created"], "message": f"核对已通过审批 {result['approved']} 笔，新增车辆 {result['created']} 辆"}
