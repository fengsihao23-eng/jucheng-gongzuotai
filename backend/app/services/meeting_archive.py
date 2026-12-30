"""会议审核通过后的一键归档引擎：真实写入任务、项目、知识库、运营四大业务模块（带权限校验与幂等防重）。"""
from __future__ import annotations

import hashlib
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select

from app.core.audit import log_op
from app.core.config import settings
from app.core.response import bad_request, forbidden
from app.core.storage import save_bytes
from app.core.timeutil import today, utcnow
from app.models import (
    BizProject,
    BizProjectFeedback,
    KbDocument,
    MeetingRecord,
    OpsMember,
    OpsProject,
    OpsProjectProgress,
    OpsSchool,
    SysDepartment,
    SysUser,
)
from app.schemas.operations import ProjectProgressIn, TaskIn
from app.services import kb_service, meeting_service, meeting_whiteboard as wb_service
from app.services import operations_scope, operations_service, project_service

MODULE_LABELS = {
    "tasks": "任务模块",
    "project": "项目模块",
    "kb": "知识库",
    "operations": "运营模块",
}


def _parse_date(raw: Any, fallback: date) -> date:
    if isinstance(raw, date):
        return raw
    s = str(raw or "").strip()[:10]
    if s:
        try:
            return date.fromisoformat(s)
        except ValueError:
            pass
    return fallback


def archive_options(db, p) -> dict:
    """加载当前用户有权归档的四大模块目标选项。"""
    # 1. 运营项目与下属学校
    ops_items = []
    try:
        ops_rows = db.scalars(select(OpsProject).where(OpsProject.status != "archived").order_by(OpsProject.id.desc()).limit(100)).all()
        for proj in ops_rows:
            role = operations_service.role(db, p, proj)
            if not role and not p.is_admin:
                continue
            can_manage = bool(p.is_admin or role in operations_service.MANAGE_ROLES)
            schools = db.scalars(select(OpsSchool).where(OpsSchool.project_id == proj.id).order_by(OpsSchool.name)).all()
            ops_items.append({
                "id": proj.id,
                "name": proj.name,
                "category": proj.category,
                "owner_id": proj.owner_id,
                "owner_name": proj.owner.name if proj.owner else "",
                "can_manage": can_manage,
                "schools": [{"id": s.id, "name": s.name, "stage": s.stage} for s in schools],
            })
    except Exception:
        ops_items = []

    # 2. 业务项目列表
    biz_items = []
    try:
        biz_rows = db.scalars(
            select(BizProject).where(BizProject.is_deleted.is_(False)).order_by(BizProject.is_key.desc(), BizProject.id.desc()).limit(120)
        ).all()
        for bp in biz_rows:
            if not project_service.can_view(db, p, bp):
                continue
            biz_items.append({
                "id": bp.id,
                "project_code": bp.project_code,
                "name": bp.name,
                "customer_name": bp.customer_name,
                "business_line": bp.business_line,
                "is_key": bool(bp.is_key),
                "can_edit": project_service.can_edit(p, bp),
            })
    except Exception:
        biz_items = []

    # 3. 知识库分类树
    try:
        kb_service.ensure_categories(db)
        kb_cats = kb_service.category_tree(db, p)
    except Exception:
        kb_cats = []

    depts = [
        {"id": d.id, "code": d.dept_code, "name": d.name}
        for d in db.scalars(select(SysDepartment).order_by(SysDepartment.sort, SysDepartment.id))
    ]
    users = [
        {"id": u.id, "name": u.name, "department_id": u.department_id,
         "department": u.department.name if u.department else ""}
        for u in db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.is_deleted.is_(False)).order_by(SysUser.name))
    ]
    return {
        "ops_projects": ops_items,
        "biz_projects": biz_items,
        "kb_categories": kb_cats,
        "departments": depts,
        "users": users,
        "business_lines": [
            {"code": "XY", "label": "校园业务 (XY)"},
            {"code": "AF", "label": "安防集成 (AF)"},
            {"code": "KP", "label": "软件开发 (KP)"},
            {"code": "YW", "label": "运维服务 (YW)"},
        ],
    }


def _build_kb_markdown(row: MeetingRecord) -> str:
    ai = (row.metadata_json or {}).get("ai_analysis") or {}
    conclusion = str(ai.get("executive_conclusion") or "").strip()
    decisions = wb_service.normalize_decisions(row.decisions)
    risks = wb_service.normalize_risks(row.risks)
    actions = wb_service.normalize_action_items(row.action_items)
    wb = row.whiteboard if isinstance(row.whiteboard, dict) else {}
    nodes = wb.get("nodes") or []

    lines = [
        f"# {row.title}",
        "",
        f"- **来源**：{row.source}",
        f"- **会议时间**：{row.started_at.strftime('%Y-%m-%d %H:%M') if row.started_at else '未记录'}",
        f"- **发起人**：{row.owner.name if row.owner else row.owner_id}",
        f"- **审核状态**：已审核归档（审核人：{row.reviewer.name if row.reviewer else '-'}）",
    ]
    if row.keywords:
        lines.append(f"- **关键词**：{'、'.join(str(k) for k in row.keywords)}")
    lines.append("")

    if conclusion:
        lines += ["## 核心结论", "", f"> {conclusion}", ""]
    if row.summary:
        lines += ["## 会议摘要", "", row.summary.strip(), ""]
    if decisions:
        lines += ["## 核心决策", ""]
        for idx, d in enumerate(decisions, 1):
            owner = f"（责任人：{d['owner']}）" if d.get("owner") else ""
            lines.append(f"{idx}. **{d['title']}**{owner}")
            if d.get("detail"):
                lines.append(f"   - {d['detail']}")
        lines.append("")
    if risks:
        lines += ["## 风险与阻塞", ""]
        for idx, r in enumerate(risks, 1):
            lines.append(f"{idx}. [{r.get('severity', 'medium').upper()}] **{r['title']}**")
            if r.get("mitigation"):
                lines.append(f"   - 应对建议：{r['mitigation']}")
        lines.append("")
    if actions:
        lines += ["## 行动项清单", "", "| 事项 | 责任人 | 截止日期 | 优先级 | 归档去向 |", "| --- | --- | --- | --- | --- |"]
        for a in actions:
            lines.append(
                f"| {a['title']} | {a.get('owner') or '待定'} | {a.get('due_date') or '-'} | "
                f"{a.get('priority', 'medium')} | {MODULE_LABELS.get(a.get('archive_target', 'tasks'), '任务模块')} |"
            )
        lines.append("")
    if nodes:
        insight_nodes = [n for n in nodes if n.get("type") == "insight"]
        if insight_nodes:
            lines += ["## 方案白板核心思路", ""]
            for n in insight_nodes:
                lines.append(f"- **{n.get('title')}**：{n.get('content') or ''}")
            lines.append("")
    if row.transcript:
        excerpt = row.transcript.strip()
        if len(excerpt) > 12000:
            excerpt = excerpt[:12000] + "\n\n...（完整转写请回共享会议库查看）"
        lines += ["## 会议转写摘录", "", excerpt, ""]
    return "\n".join(lines).strip() + "\n"


def _archive_to_tasks(db, p, row: MeetingRecord, cfg: dict, actions: list[dict]) -> tuple[list[dict], list[dict]]:
    ops_project_id = cfg.get("ops_project_id")
    if not ops_project_id:
        raise bad_request("归档到任务模块时，请选择目标运营项目")
    project = operations_service.get_project(db, p, int(ops_project_id), lock=True)
    operations_service.manage(db, p, project)
    operations_scope.require(db, p, project, "tasks")

    selected_ids = set(cfg.get("action_item_ids") or [])
    school_id = int(cfg["ops_school_id"]) if cfg.get("ops_school_id") else None
    default_due = _parse_date(cfg.get("default_due_date"), today() + timedelta(days=7))
    created_records: list[dict] = []

    member_roles = {
        uid: r for uid, r in db.execute(select(OpsMember.user_id, OpsMember.role).where(OpsMember.project_id == project.id)).all()
    }
    active_user_ids = set(db.scalars(select(SysUser.id).where(SysUser.status == 1, SysUser.is_deleted.is_(False))))

    for item in actions:
        if selected_ids and item["id"] not in selected_ids:
            continue
        if item.get("archived_task_id"):
            continue  # 幂等防重：已归档的行动项不再重复创建
        owner_id = item.get("owner_id")
        if not owner_id or owner_id not in active_user_ids:
            owner_id = int(cfg.get("default_owner_id") or project.owner_id or p.id)
        if owner_id != project.owner_id:
            current_role = member_roles.get(owner_id)
            if current_role is None:
                db.add(OpsMember(project_id=project.id, user_id=owner_id, role="member"))
                db.flush()
                member_roles[owner_id] = "member"
            elif current_role not in operations_service.EXECUTION_ROLES:
                member_row = db.scalar(select(OpsMember).where(OpsMember.project_id == project.id, OpsMember.user_id == owner_id))
                if member_row:
                    member_row.role = "member"
                    db.flush()
                    member_roles[owner_id] = "member"
        due = _parse_date(item.get("due_date"), default_due)
        prio = "key" if item.get("priority") == "high" else "normal"
        desc_parts = [f"【来源会议】{row.title} (#{row.id})"]
        if item.get("detail"):
            desc_parts.append(item["detail"])
        if row.review_note:
            desc_parts.append(f"审核说明：{row.review_note}")
        task_body = TaskIn(
            title=item["title"][:160],
            description="\n".join(desc_parts)[:2000],
            owner_id=owner_id,
            school_id=school_id,
            due_date=due,
            priority=prio,
            cadence="daily" if prio == "key" else "weekly",
            plan_month=due.strftime("%Y-%m"),
            source="company",
            kind="general",
            visibility="team",
        )
        task = operations_service.create_task(db, p, project.id, task_body)
        item["archived_task_id"] = task.id
        item["status"] = "archived"
        created_records.append({
            "module": "tasks",
            "module_label": MODULE_LABELS["tasks"],
            "target_id": task.id,
            "target_label": f"{project.name} · 任务 #{task.id}",
            "title": task.title,
            "route": f"/operations/{project.id}",
            "source_action_id": item["id"],
            "archived_at": utcnow().isoformat(),
            "archived_by": p.id,
            "archived_by_name": p.user.name,
        })

    if not created_records and not any(a.get("archived_task_id") for a in actions):
        raise bad_request("没有可归档到任务模块的待办行动项")
    return created_records, actions


def _archive_to_project(db, p, row: MeetingRecord, cfg: dict, actions: list[dict]) -> tuple[list[dict], list[dict]]:
    mode = str(cfg.get("project_mode") or "existing").strip().lower()
    created_records: list[dict] = []

    if mode == "create":
        name = str(cfg.get("new_project_name") or row.title).strip()[:128]
        customer = str(cfg.get("new_project_customer") or "内部立项").strip()[:128]
        line = str(cfg.get("new_project_line") or "XY").strip().upper()
        if line not in ("XY", "AF", "KP", "YW"):
            line = "XY"
        proj = project_service.create_project(
            db,
            {
                "name": name,
                "customer_name": customer,
                "business_line": line,
                "owner_id": int(cfg.get("new_project_owner_id") or p.id),
                "is_key": bool(cfg.get("new_project_is_key", False)),
                "status": 2,
                "start_date": today(),
                "milestone_template": "none",
                "remark": f"由共享会议《{row.title}》(#{row.id}) 审核通过后一键归档立项。\n\n{(row.summary or '')[:1000]}",
            },
            operator_id=p.id,
            source="web",
        )
        route = f"/market/projects/{proj.project_code}" if proj.is_key else f"/projects/{proj.project_code}"
        created_records.append({
            "module": "project",
            "module_label": MODULE_LABELS["project"],
            "target_id": proj.id,
            "target_label": f"新建项目 {proj.project_code}",
            "title": proj.name,
            "route": route,
            "archived_at": utcnow().isoformat(),
            "archived_by": p.id,
            "archived_by_name": p.user.name,
        })
    else:
        biz_project_id = cfg.get("biz_project_id")
        if not biz_project_id:
            raise bad_request("归档到项目模块时，请选择关联项目或切换为新建项目")
        proj = project_service.get_project(db, int(biz_project_id), p, lock=True)
        project_service.ensure_edit(db, p, proj)
        route = f"/market/projects/{proj.project_code}" if proj.is_key else f"/projects/{proj.project_code}"

    # 写入项目会议进展反馈（若本会议尚未归档反馈到该项目）
    already_fb = any(
        r.get("module") == "project" and r.get("kind") == "feedback" and r.get("project_id") == proj.id
        for r in (row.archive_records or [])
    )
    if not already_fb:
        ai = (row.metadata_json or {}).get("ai_analysis") or {}
        decisions = wb_service.normalize_decisions(row.decisions)
        risks = wb_service.normalize_risks(row.risks)
        parts = [f"【会议决策归档】{row.title}"]
        if ai.get("executive_conclusion"):
            parts.append(f"核心结论：{ai['executive_conclusion']}")
        elif row.summary:
            parts.append(row.summary[:800])
        if decisions:
            parts.append("确认决策：\n" + "\n".join(f"- {d['title']}" for d in decisions[:8]))
        if risks:
            parts.append("重点风险：\n" + "\n".join(f"- {r['title']}" for r in risks[:5]))
        fb = BizProjectFeedback(
            project_id=proj.id,
            feedback_date=today(),
            kind="risk" if any(r.get("severity") == "high" for r in risks) else "progress",
            content="\n\n".join(parts)[:4000],
            risk_level=2 if any(r.get("severity") == "high" for r in risks) else (1 if risks else 0),
            reporter_id=p.id,
        )
        db.add(fb)
        db.flush()
        created_records.append({
            "module": "project",
            "module_label": MODULE_LABELS["project"],
            "kind": "feedback",
            "project_id": proj.id,
            "target_id": fb.id,
            "target_label": f"{proj.project_code} · {proj.name}（会议进展）",
            "title": f"会议决策反馈：{row.title}",
            "route": route,
            "archived_at": utcnow().isoformat(),
            "archived_by": p.id,
            "archived_by_name": p.user.name,
        })

    # 可选将选定行动项写入项目里程碑节点
    if cfg.get("create_milestones"):
        from app.models import KeyProjectMember
        selected_ids = set(cfg.get("project_action_ids") or cfg.get("action_item_ids") or [])
        default_due = today() + timedelta(days=14)
        team_ids = {
            uid for uid in db.scalars(select(KeyProjectMember.user_id).where(KeyProjectMember.project_id == proj.id))
        }
        if proj.owner_id:
            team_ids.add(proj.owner_id)
        for item in actions:
            if selected_ids and item["id"] not in selected_ids:
                continue
            if item.get("archived_milestone_id"):
                continue
            candidate_owner = item.get("owner_id") or proj.owner_id
            ms_owner = candidate_owner if candidate_owner in team_ids else proj.owner_id
            ms = project_service.add_milestone(
                db,
                proj,
                {
                    "node_name": item["title"][:64],
                    "owner_id": ms_owner,
                    "duty": (item.get("detail") or f"来源会议：{row.title}")[:255],
                    "plan_date": _parse_date(item.get("due_date"), default_due),
                    "status": 1,
                },
                operator_id=p.id,
                source="web",
            )
            item["archived_milestone_id"] = ms.id
            created_records.append({
                "module": "project",
                "module_label": MODULE_LABELS["project"],
                "kind": "milestone",
                "project_id": proj.id,
                "target_id": ms.id,
                "target_label": f"{proj.project_code} · 节点 #{ms.id}",
                "title": ms.node_name,
                "route": route,
                "source_action_id": item["id"],
                "archived_at": utcnow().isoformat(),
                "archived_by": p.id,
                "archived_by_name": p.user.name,
            })

    return created_records, actions


def _archive_to_kb(db, p, row: MeetingRecord, cfg: dict) -> list[dict]:
    kb_service.ensure_categories(db)
    category = str(cfg.get("kb_category") or "").strip()
    subcategory = str(cfg.get("kb_subcategory") or "").strip() or None
    if not category:
        tree = kb_service.category_tree(db, p)
        category = tree[0]["name"] if tree else "业务资料"
        if not subcategory and tree and tree[0].get("children"):
            subcategory = tree[0]["children"][0]["name"]
    kb_service._check_category(db, category, subcategory)

    md_text = _build_kb_markdown(row)
    data = md_text.encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()

    # 映射可见范围
    kb_vis = str(cfg.get("kb_visibility") or "").strip()
    visible_depts: list[str] = []
    if not kb_vis:
        if row.visibility == "company":
            kb_vis = "all"
        elif row.visibility == "department" and row.department_ids:
            kb_vis = "dept"
            dept_codes = list(db.scalars(select(SysDepartment.dept_code).where(SysDepartment.id.in_(row.department_ids))))
            visible_depts = [c for c in dept_codes if c]
            if not visible_depts:
                kb_vis = "private"
        else:
            kb_vis = "private"
    elif kb_vis == "dept":
        visible_depts = [str(x).strip() for x in (cfg.get("kb_visible_depts") or []) if str(x).strip()]
        if not visible_depts and p.dept_code:
            visible_depts = [p.dept_code]
        if not visible_depts:
            kb_vis = "private"
    elif kb_vis not in {"all", "dept", "private"}:
        kb_vis = "all"

    source_doc_id = f"meeting-{row.id}"
    existing = db.scalar(select(KbDocument).where(KbDocument.source_doc_id == source_doc_id))
    safe_filename = f"会议纪要-{row.id}-{row.title[:40].replace('/', '_')}.md"
    stored = save_bytes(
        db,
        data=data,
        filename=safe_filename[:200],
        category="kb",
        key=f"kb/{source_doc_id}",
        uploader_id=p.id,
        content_type="text/markdown; charset=utf-8",
    )
    now = utcnow()
    tags = kb_service._norm_tags(["会议纪要", *(row.keywords or []), *(cfg.get("kb_tags") or [])])
    ai = (row.metadata_json or {}).get("ai_analysis") or {}
    summary_brief = (str(ai.get("executive_conclusion") or row.summary or row.title).strip())[:500]

    if existing is None:
        doc = KbDocument(
            source="local",
            source_doc_id=source_doc_id,
            title=f"【会议纪要】{row.title}"[:200],
            category=category,
            subcategory=subcategory,
            tags=tags,
            summary=summary_brief,
            url="",
            content_text=md_text,
            version=f"v{stored.version}",
            source_updated_at=now,
            visibility=kb_vis,
            visible_depts=visible_depts if kb_vis == "dept" else [],
            visible_roles=[],
            status="published",
            file_id=stored.id,
            sha256=sha,
            uploader_id=p.id,
            reviewer_id=row.reviewer_id or p.id,
            reviewed_at=now,
            review_note="由共享会议库审核通过后自动归档沉淀",
        )
        db.add(doc)
        db.flush()
    else:
        doc = existing
        doc.title = f"【会议纪要】{row.title}"[:200]
        doc.category = category
        doc.subcategory = subcategory
        doc.tags = tags
        doc.summary = summary_brief
        doc.content_text = md_text
        doc.file_id = stored.id
        doc.sha256 = sha
        doc.version = f"v{stored.version}"
        doc.visibility = kb_vis
        doc.visible_depts = visible_depts if kb_vis == "dept" else []
        doc.status = "published"
        doc.source_updated_at = doc.updated_at = now
        db.flush()

    doc.url = f"{settings.public_base_url.rstrip('/')}/kb?doc={doc.id}"
    kb_service._rebuild_chunks(db, doc)
    db.flush()
    kb_service.invalidate_index()

    return [{
        "module": "kb",
        "module_label": MODULE_LABELS["kb"],
        "target_id": doc.id,
        "target_label": f"{category}" + (f" / {subcategory}" if subcategory else ""),
        "title": doc.title,
        "route": f"/kb?doc={doc.id}",
        "archived_at": now.isoformat(),
        "archived_by": p.id,
        "archived_by_name": p.user.name,
    }]


def _archive_to_operations(db, p, row: MeetingRecord, cfg: dict, actions: list[dict]) -> list[dict]:
    ops_project_id = cfg.get("ops_project_id")
    if not ops_project_id:
        raise bad_request("归档到运营模块时，请选择目标运营项目")
    project = operations_service.get_project(db, p, int(ops_project_id), lock=True)
    operations_service.manage(db, p, project)
    operations_scope.require(db, p, project, "progress")

    ai = (row.metadata_json or {}).get("ai_analysis") or {}
    decisions = wb_service.normalize_decisions(row.decisions)
    risks = wb_service.normalize_risks(row.risks)
    progress_lines = [f"【会议归档】{row.title}"]
    if ai.get("executive_conclusion"):
        progress_lines.append(f"核心结论：{ai['executive_conclusion']}")
    if row.summary:
        progress_lines.append(row.summary[:2400])
    if decisions:
        progress_lines.append("核心决策：" + "；".join(d["title"] for d in decisions[:6]))
    problems_text = "；".join(
        f"{r['title']}" + (f"（应对：{r['mitigation']}）" if r.get("mitigation") else "")
        for r in risks[:6]
    )[:2000]

    next_plan_text = "；".join(a["title"] for a in actions[:5])[:1500]
    next_due = None
    if next_plan_text:
        for a in actions:
            if a.get("due_date"):
                next_due = _parse_date(a["due_date"], today() + timedelta(days=7))
                break
        if next_due is None:
            next_due = _parse_date(cfg.get("default_due_date"), today() + timedelta(days=7))

    body = ProjectProgressIn(
        progress="\n".join(progress_lines)[:6000],
        problems=problems_text,
        next_plan=next_plan_text if next_due else "",
        next_due_date=next_due if next_plan_text else None,
    )
    saved = operations_service.record_project_progress(db, p, project.id, body)
    records = [{
        "module": "operations",
        "module_label": MODULE_LABELS["operations"],
        "target_id": saved["id"],
        "target_label": f"{project.name} · 运营进展 #{saved['id']}",
        "title": f"运营进展归档：{row.title}",
        "route": f"/operations/{project.id}",
        "archived_at": utcnow().isoformat(),
        "archived_by": p.id,
        "archived_by_name": p.user.name,
    }]

    # 如果关联了具体学校，同步把下一步行动写入该学校跟进栏
    school_id = cfg.get("ops_school_id")
    if school_id:
        school = db.get(OpsSchool, int(school_id))
        if school and school.project_id == project.id:
            action_summary = next_plan_text or str(ai.get("executive_conclusion") or row.title)
            school.next_action = f"[{today().isoformat()} 会议归档] {action_summary}"[:1000]
            if next_due:
                school.next_contact_date = next_due
            prefix = (school.note or "").strip()
            note_line = f"[{today().isoformat()}] 会议《{row.title}》决策同步：{action_summary[:300]}"
            school.note = (f"{prefix}\n{note_line}" if prefix else note_line)[:4000]
            db.flush()
            records.append({
                "module": "operations",
                "module_label": MODULE_LABELS["operations"],
                "target_id": school.id,
                "target_label": f"{project.name} · 学校 {school.name}",
                "title": f"学校下一步动作更新：{school.name}",
                "route": f"/operations/{project.id}",
                "archived_at": utcnow().isoformat(),
                "archived_by": p.id,
                "archived_by_name": p.user.name,
            })

    return records


def archive_meeting(db, p, meeting_id: int, config: dict) -> dict:
    """审核通过后一键归档到任务、项目、知识库、运营模块。"""
    row = meeting_service.get(db, p, meeting_id, lock=True)
    if not meeting_service.can_review(p, row) and not meeting_service.can_edit(p, row):
        raise forbidden("只有会议创建人、审核人或管理员可以执行归档")
    if (row.review_status or "draft") not in {"approved", "archived"}:
        raise bad_request("会议尚未审核通过，请先完成人工审核后再一键归档")

    targets = [str(t).strip().lower() for t in (config.get("targets") or []) if str(t).strip()]
    targets = [t for t in targets if t in MODULE_LABELS]
    if not targets:
        raise bad_request("请至少选择一个归档目标模块（任务、项目、知识库、运营）")

    lookup = meeting_service._user_name_map(db)
    actions = wb_service.normalize_action_items(row.action_items, lookup)
    new_records: list[dict] = []

    if "tasks" in targets:
        recs, actions = _archive_to_tasks(db, p, row, config, actions)
        new_records.extend(recs)
    if "project" in targets:
        recs, actions = _archive_to_project(db, p, row, config, actions)
        new_records.extend(recs)
    if "kb" in targets:
        new_records.extend(_archive_to_kb(db, p, row, config))
    if "operations" in targets:
        new_records.extend(_archive_to_operations(db, p, row, config, actions))

    # 合并去重（按 module + target_id）
    existing = list(row.archive_records or [])
    by_key = {(r.get("module"), r.get("target_id"), r.get("kind", "")): r for r in existing if isinstance(r, dict)}
    for rec in new_records:
        by_key[(rec.get("module"), rec.get("target_id"), rec.get("kind", ""))] = rec
    merged_records = list(by_key.values())

    row.action_items = actions
    row.archive_records = merged_records
    row.review_status = "archived"
    row.status = "ready"
    row.whiteboard = wb_service.build_whiteboard_from_meeting(row, preserve_positions=True, actor_id=p.id)

    logs = list(row.review_logs or [])
    logs.append({
        "action": "archive",
        "from_status": "approved",
        "to_status": "archived",
        "actor_id": p.id,
        "actor_name": p.user.name,
        "note": f"一键归档至：{'、'.join(MODULE_LABELS[t] for t in targets)}（新增/更新 {len(new_records)} 条记录）",
        "revision": row.revision + 1,
        "at": utcnow().isoformat(),
    })
    row.review_logs = logs[-100:]
    row.revision += 1
    db.flush()
    log_op(db, p.id, "meeting.archive", "meeting_record", row.id,
           after={"targets": targets, "created_count": len(new_records)})
    return {
        "meeting": meeting_service.view(db, row, p),
        "created": new_records,
        "targets": targets,
    }
