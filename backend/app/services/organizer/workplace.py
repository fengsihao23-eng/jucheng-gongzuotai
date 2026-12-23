"""Company and personal source adapters. No private payloads are copied to the relation index."""
from collections import defaultdict
from urllib.parse import quote
import re
import unicodedata

from sqlalchemy import select, func, or_
from sqlalchemy.orm import load_only

from app import models as m
from app.core.response import BizError
from app.core.timeutil import today
from app.services import hr_service, intake_access, kb_privacy, kb_service
from .base import Edge, Target

MODULES = frozenset({"portal", "hr", "kb", "clean", "imports", "admin", "mcp", "operation_records",
                     "account", "notifications", "record_followups", "wecom_sync", "wecom_api", "xiaoju"})


def _exact(module, key, title, path, reason, target, version, kind):
    return Edge(module, key, title, path, reason, [target], version, auto=True, native=True, kind=kind)


def _action(module, key, title, path, reason, version, kind):
    return Edge(module, key, title, path, reason, [], version, reviewer=True, native=True, kind=kind)


def _hr(db, p):
    from app.services import hr_doc_service, vehicle_intake
    def enabled(section):
        return p is None or p.has_section("hr", section)
    users = hr_service.visible_user_ids(p)
    write = p is not None and p.can("hr:write")
    if enabled("employees"):
        employees = {row.user_id: row for row in db.scalars(select(m.HrEmployee).where(
            m.HrEmployee.user_id.in_(users)))}
        for user_id, e in employees.items():
            if not e.user or e.user.is_deleted:
                continue
            yield _exact("hr", f"employee:{e.id}", e.user.name + " · 员工档案", "/hr?tab=employees",
                         "按档案内绑定的员工账号和组织关系核对", Target(f"user:{user_id}", "员工与部门", "/hr?tab=employees"),
                         [user_id, e.user.department_id], "组织档案")
        if write and p.data_scope == "all":
            # Only active directory personnel with no HR record. Never use a login alone to assert employment.
            query = select(m.SysUser).where(m.SysUser.id.in_(users), m.SysUser.status == 1,
                        m.SysUser.department_id.is_not(None), m.SysUser.workbench_enabled.is_(True))
            for u in db.scalars(query):
                if u.id not in employees and (u.preferences or {}).get("company_directory"):
                    yield _action("hr", f"roster:{u.id}", u.name + " · 待核实在职档案", "/hr?tab=employees",
                                  "通讯录已有在职账号，尚未匹配人事档案，请核对员工编号后建档。",
                                  [u.id, u.department_id], "档案补充")
    if enabled("attendance"):
        stmt = select(m.HrAttendanceSummary, m.SysUser.name).join(
            m.SysUser, m.SysUser.id == m.HrAttendanceSummary.user_id).where(m.HrAttendanceSummary.user_id.in_(users))
        for entry, name in db.execute(stmt):
            path = "/hr?tab=attendance&period=" + quote(entry.period)
            yield _exact("hr", f"attendance:{entry.id}", f"{name} · {entry.period} 考勤", path,
                         "按人员编号和考勤月份关联，保留原汇总表", Target(f"person:{entry.user_id}", name, path),
                         [entry.user_id, entry.period], "考勤归档")
    if enabled("alerts") and write:
        for alert in hr_service.alert_rows(db, viewer=p):
            yield _action("hr", f"alert:{alert['id']}", alert["name"] + " · " + alert["alert_type_name"],
                          "/hr?tab=alerts", f"到期日 {alert['due_date']}，请在到期预警中处理。",
                          [alert["id"], alert["due_date"]], "人事预警")
    if enabled("docs"):
        docs = select(m.HrDocument).where(m.HrDocument.file_id.is_not(None))
        if p:
            docs = docs.where(hr_doc_service.document_scope(p))
        for doc in db.scalars(docs):
            yield _exact("hr", f"doc:{doc.id}", doc.title, "/hr?tab=docs", "文书与原生成文件编号一致",
                         Target(f"file:{doc.file_id}", "文书原件", "/hr?tab=docs"), doc.file_id, "文书")
    if enabled("recruit") and (not p or p.data_scope == "all"):
        for c in db.scalars(select(m.HrCandidate)):
            if c.position and c.stage:
                yield _exact("hr", f"candidate:{c.id}", c.name + " · " + c.position, "/hr?tab=recruit",
                             "按招聘职位和实际流程阶段整理", Target(f"job:{c.position}:{c.stage}", "招聘流程", "/hr?tab=recruit"),
                             [c.position, c.stage], "招聘")
    if enabled("vehicles") and (not p or p.data_scope == "all"):
        for car in db.scalars(select(m.HrVehicle).where(m.HrVehicle.active.is_(True))):
            if car.keeper_id and db.scalar(select(m.SysUser.id).where(m.SysUser.id == car.keeper_id,
                    m.SysUser.status == 1, ~m.SysUser.is_deleted)):
                path = f"/hr?tab=vehicles&vehicle={car.id}"
                yield _exact("hr", f"car:{car.id}", car.plate, path, "已登记的车辆责任人",
                             Target(f"keeper:{car.keeper_id}", "责任档案", path), car.keeper_id, "车辆")
        if write:
            plan = vehicle_intake.review(db, p)
            for g in plan["groups"]:
                path = "/hr?tab=vehicles"
                if g["vehicle_id"]:
                    path += f"&vehicle={g['vehicle_id']}"
                path += "&review=" + g["version"]
                yield _action("hr", "fleet:" + g["key"], g["title"], path,
                              g["reason"] + ((" 待补充" + "、".join(g["missing"])) if g["missing"] else ""),
                              g["version"], "车辆核对")


def _kb(db, p):
    from app.services import kb_scope, kb_sharing
    if p:
        for request in db.scalars(select(m.KbShareRequest).where(m.KbShareRequest.recipient_id == p.id,
                m.KbShareRequest.state == "pending")):
            if kb_sharing.eligible_notice(db, p, f"{request.id}:{request.version}"):
                yield _action("kb", f"share:{request.id}", "跨部门资料申请",
                              f"/kb?share={request.id}", "有同事申请查阅本部门资料，请选择可以分享的文档。",
                              request.version, "资料申请")
    directory = {}
    for entry in db.scalars(select(m.KbCategory)):
        directory[entry.parent_id, entry.name] = entry.id
    same = defaultdict(list)
    docs = select(m.KbDocument).where(m.KbDocument.status != "archived")
    for doc in db.scalars(docs):
        if p and not kb_service.can_view(db, p, doc):
            continue
        if kb_privacy.sensitive(doc.title, doc.summary, doc.content_text):
            continue
        path = f"/kb?doc={doc.id}"
        if doc.status != "published":
            if p and doc.status == "pending" and kb_service.can_review(db, p, doc.category):
                yield _action("kb", f"review:{doc.id}", doc.title, path + "&tab=review",
                              "分类审核通过后才进入检索。", doc.version, "分类审核")
            elif p and doc.status == "rejected" and doc.uploader_id == p.id:
                yield _action("kb", f"return:{doc.id}", doc.title, path, "原文被退回，请核对后再提交。", doc.version, "文档补充")
            continue
        category = directory.get((None, doc.category))
        if category and doc.subcategory:
            category = directory.get((category, doc.subcategory))
        if category:
            yield _exact("kb", f"category:{doc.id}", doc.title, path, "文档与知识目录完整路径一致",
                         Target(f"category:{category}", doc.subcategory or doc.category,
                                "/kb?category=" + quote(doc.category, safe="")), [doc.version, category], "分类")
        elif p and doc.uploader_id == p.id:
            yield _action("kb", f"category:{doc.id}", doc.title, path, "未匹配现有目录，请补充分类。",
                          doc.version, "分类核对")
        if doc.file_id:
            yield _exact("kb", f"file:{doc.id}", doc.title, path, "按文档原件编号归档",
                         Target(f"file:{doc.file_id}", "来源文件", path), [doc.file_id, doc.version], "原件")
        dept = kb_scope.department_code(db, doc)
        if dept and doc.visibility == "dept" and doc.title.strip():
            same[dept, unicodedata.normalize("NFKC", doc.title).strip().casefold()].append(doc)
    for entries in same.values():
        ordered = sorted(entries, key=lambda d: d.id)
        for i, doc in enumerate(ordered[1:], 1):
            prior = ordered[:i]
            exact = [d for d in prior if doc.sha256 and d.sha256 == doc.sha256]
            choices = exact[:1] or prior[-10:]
            # A title alone never merges or republishes a document.
            yield Edge("kb", f"related:{doc.id}", doc.title, f"/kb?doc={doc.id}",
                       "同部门同名文档内容一致" if exact else "同部门有同名文档，请确认相关版本。不会合并或覆盖原文。",
                       [Target(f"doc:{d.id}", f"{d.title} · #{d.id}", f"/kb?doc={d.id}") for d in choices],
                       [doc.version, doc.sha256], auto=bool(exact),
                       reviewer=bool(p and p.id == doc.uploader_id), kind="相关版本")


def _imports(db, p, modules):
    if "clean" in modules:
        jobs = select(m.CleanJob).options(load_only(m.CleanJob.id, m.CleanJob.file_id, m.CleanJob.target,
                m.CleanJob.status, m.CleanJob.created_by, m.CleanJob.updated_at))
        if p:
            jobs = jobs.where(intake_access.clean_filter(p), m.CleanJob.created_by == p.id)
        for job in db.scalars(jobs):
            path = f"/clean?job={job.id}"
            if job.status == "preview" and p and p.can("clean:import"):
                yield _action("clean", str(job.id), f"清洗任务 #{job.id}", path, "已预处理，核对映射与重复行。",
                              job.updated_at, "清洗")
            elif job.file_id and job.status == "imported":
                yield _exact("clean", str(job.id), f"清洗任务 #{job.id}", path, "按实际导入任务回溯来源",
                             Target(f"file:{job.file_id}", "导入原件", path), job.file_id, "清洗回执")
    if not {"imports", "xiaoju"} & modules:
        return
    rows = select(m.ImportBatch).where(m.ImportBatch.status.notin_(["withdrawn", "dismissed", "private"]))
    if p:
        rows = rows.where(or_(m.ImportBatch.uploader_id == p.id, m.ImportBatch.handler_id == p.id))
    for b in db.scalars(rows):
        mod = "xiaoju" if b.channel == "xiaoju" else "imports"
        if mod not in modules or (p and (not p.has_menu("imports") or not intake_access.can_view_batch(p, b))):
            continue
        if kb_privacy.protected_batch(b):
            continue
        path = f"/imports?batch={b.id}"
        if b.status in ("pool", "pending"):
            if p and (b.uploader_id == p.id or b.handler_id == p.id):
                yield _action(mod, f"intake:{b.id}", b.filename, path, "已生成清单，请核对去向和缺失资料。",
                              b.updated_at, "导入核对")
        elif b.status == "done" and b.file_id:
            yield _exact(mod, f"intake:{b.id}", b.filename, path, "导入回执与原始文件编号一致",
                         Target(f"file:{b.file_id}", "导入回执", path), [b.file_id, b.route, b.uploader_id], "导入来源")



def _followups(db, p, modules):
    from app.services import record_followups
    F = m.RecordFollowup
    stmt = select(F)
    if p:
        stmt = stmt.where(or_(F.author_id == p.id, F.recipient_id == p.id))
    replies = select(F.reply_to_id).where(F.reply_to_id.is_not(None))
    answered = set(db.scalars(replies))
    for row in db.scalars(stmt):
        path = f"/record-followups/{row.id}"
        if p:
            try:
                record = record_followups.resolve_entry(db, p, row)
            except BizError:
                continue
            title, dest = record.title, record.path or path
        else:
            title, dest = "", path
        if "portal" in modules and row.action == "request" and row.id in answered:
            yield _exact("portal", f"closed:{row.id}", title, path, "按原跟进要求和回复编号对应",
                         Target(f"request:{row.id}", "查看回复", path), [row.target_key, row.recipient_id], "已回复")
        if "record_followups" in modules:
            yield _exact("record_followups", f"entry:{row.id}", title, path,
                         "跟进记录与原业务编号一致", Target(row.target_key, "原业务记录", dest),
                         [row.target_kind, row.target_key], "业务跟进")
        if (p and row.action == "request" and row.recipient_id == p.id and row.id not in answered
                and record_followups._can_feedback(db, p, record)):
            for module in modules & {"portal", "record_followups"}:
                yield _action(module, f"reply:{row.id}", title, path,
                              "有发给你的跟进要求，尚未收到对应回复。", row.updated_at, "待回复")


def _notifications(db, p):
    from app.api.notify import _visible_notifications
    N = m.SysNotify
    stmt = _visible_notifications(db, p) if p else select(N).where(N.channel == "inapp")
    # Group repeated notices under the same recipient and source; never disclose bodies or outbound URLs.
    stmt = stmt.where(N.ref_id.is_not(None), N.ref_type.is_not(None)).with_only_columns(
        N.user_id, N.ref_type, N.ref_id, N.title, N.link, N.id).order_by(N.id.desc())
    seen = set()
    for uid, kind, ident, title, url, number in db.execute(stmt):
        marker = uid, kind, ident
        if marker in seen or not ident:
            continue
        seen.add(marker)
        href = url if url and url.startswith("/") else "/notifications"
        yield _exact("notifications", f"notice:{uid}:{kind}:{ident}", title, "/notifications",
                     "同一收件人和同一业务编号的提醒只展示最新一条",
                     Target(f"{kind}:{ident}", "原业务", href), number, "通知归档")


def _connections(db, p):
    from app.services import wecom_sync as sync, wecom_sync_catalog as catalog
    R, S, Run = m.WecomSyncRecord, m.WecomSyncSource, m.WecomSyncRun
    for s in db.scalars(select(S)):
        if s.module not in catalog.MODULES:
            continue
        if p:
            try:
                catalog.module_for(p, s.module)
                if not sync.may_read(db, p, s):
                    continue
            except BizError:
                continue
        path = f"/wecom-sync/{s.module}?source={s.id}"
        run = db.scalar(select(Run).where(Run.source_id == s.id,
                       Run.config_revision == s.revision).order_by(Run.id.desc()).limit(1))
        try:
            sync._principal(db, s)
        except BizError:
            if p and catalog.can_manage(p) and s.reader_id == p.id:
                yield _action("wecom_sync", f"binding:{s.id}", s.title, path,
                              "原授权或读取范围已变化，请核对列映射和可见范围后再启用同步。",
                              s.revision, "来源授权核对")
            continue
        if p and catalog.can_manage(p) and s.reader_id == p.id and run:
            issues = int((run.report or {}).get("review") or 0)
            if issues or run.status == "failed":
                reason = f"{issues} 行资料需要核对，已保留可用的原记录。" if issues else "读取未完成，请核对源表与授权。"
                yield _action("wecom_sync", f"review:{s.id}", s.title, path, reason, [run.id, s.revision], "同步核对")
        if not s.published_at:
            continue
        # Projected columns only. Never load raw files, table bodies or old unpublished previews.
        stmt = select(R.id, R.links).where(R.source_id == s.id, R.mapping_revision == s.revision, R.present.is_(True))
        by_ref = defaultdict(list)
        for ident, links in db.execute(stmt):
            for role, link in links.items():
                if role in sync.mapping.RELATIONS:
                    by_ref[role, link["id"], link["code"]].append(ident)
        for (role, ident, code), ids in by_ref.items():
            link = sync.mapping.visible_link(db, p, role, {"id": ident, "code": code}) if p else {}
            if link is None:
                continue
            title = sync.mapping.RELATIONS[role].label
            yield _exact("wecom_sync", f"source:{s.id}:{role}:{ident}", s.title, path,
                         f"{len(ids)} 条已发布行按{title}关联", Target(f"{role}:{ident}", title, link.get("path", path)),
                         [s.revision, code, sorted(ids)], "来源关联")


def _personal(db, p, modules):
    if "account" in modules:
        from app.services import wecom_sync_service as personal
        users = select(m.SysUser).where(~m.SysUser.is_deleted, m.SysUser.status == 1,
                                       m.SysUser.workbench_enabled.is_(True))
        if p:
            users = users.where(m.SysUser.id == p.id)
        for person in db.scalars(users):
            if person.department:
                yield _exact("account", f"membership:{person.id}", "我的组织归属", "/account",
                             "按当前员工账号和部门编号核对", Target(f"dept:{person.department_id}", person.department.name,
                             "/account"), [person.id, person.department_id], "个人信息")
        I = m.SysWecomItem
        stmt = select(I.id, I.service, I.user_id, I.external_id)
        if p:
            stmt = stmt.where(personal._current_items(p.id, personal._active_binding(p.id)))
        for ident, kind, uid, external in db.execute(stmt):
            title = "企微日程" if kind == "calendar" else "企微待办"
            yield _exact("account", f"personal:{ident}", title, "/account", "本人已同步资料和原始事项编号一致",
                         Target(f"{uid}:{kind}:{external}", "个人企微事项", "/account"), [uid, external], "个人事项")
    if "notifications" in modules:
        yield from _notifications(db, p)
    if modules & {"portal", "record_followups"}:
        yield from _followups(db, p, modules)
    if "portal" in modules:
        # The portal presents the employee's own outstanding import decisions only.
        if p and p.has_menu("imports"):
            for b in db.scalars(select(m.ImportBatch).where(m.ImportBatch.uploader_id == p.id,
                               m.ImportBatch.status == "pending")):
                if not kb_privacy.protected_batch(b) and intake_access.can_view_batch(p, b):
                    yield _action("portal", f"batch:{b.id}", b.filename, f"/imports?batch={b.id}",
                                  "你提交的资料有待核对字段。", b.updated_at, "导入待办")
    if "xiaoju" in modules:
        # A background scan must not open employee conversations. Session checks run as their owner only.
        if p:
            from app.services import xiaoju_sessions
            for session in xiaoju_sessions.list_for_user(p.id):
                if session.get("last_task_id"):
                    path = "/xiaoju/" + session["id"]
                    yield Edge("xiaoju", f"receipt:{p.id}:{session['id']}", "本人会话 · 最近一次处理", path,
                               "已核对当前会话和最近任务的归属，不提取对话正文。",
                               [Target(f"task:{session['last_task_id']}", "打开会话", path)],
                               [p.id, session["last_task_id"]], auto=True, reviewer=True, native=True, kind="会话回执")
                if session.get("pending"):
                    yield _action("xiaoju", f"session:{session['id']}", "待确认的业务操作",
                                  "/xiaoju/" + session["id"], "请在本人原会话核对仍有效的操作。", session["updated_at"], "小聚确认")
        inbound = select(m.SysWecomInbound).where(m.SysWecomInbound.batch_id.is_not(None))
        if p:
            if not p.has_menu("imports"):
                return
            inbound = inbound.where(m.SysWecomInbound.user_id == p.id)
        for row in db.scalars(inbound):
            b = db.get(m.ImportBatch, row.batch_id)
            if (not b or row.user_id != b.uploader_id or b.status in {"withdrawn", "dismissed"}
                    or kb_privacy.protected_batch(b) or p and not intake_access.can_view_batch(p, b)):
                continue
            yield _exact("xiaoju", f"inbound:{row.id}", "企微资料转入", "/xiaoju",
                         "已核对本人消息与对应的导入回执", Target(f"batch:{b.id}", "导入回执", f"/imports?batch={b.id}"),
                         [row.user_id, b.id], "个人回执")


def _platform(db, p, modules):
    if "admin" in modules:
        # Never infer or grant permissions. Only join active accounts to current department IDs.
        stmt = select(m.SysUser).where(~m.SysUser.is_deleted, m.SysUser.status == 1)
        for u in db.scalars(stmt):
            if u.department:
                yield _exact("admin", f"member:{u.id}", u.name, "/admin", "按通讯录部门编号核对账号归属",
                             Target(f"dept:{u.department.id}", u.department.name, "/admin"), u.department.id, "账号归属")
            elif p and p.is_system_manager and (u.preferences or {}).get("company_directory"):
                yield _action("admin", f"department:{u.id}", u.name, "/admin", "请核对部门归属，不自动分配任何角色。",
                              u.updated_at, "组织核对")
    if "mcp" in modules:
        from app.api.mcp_config import _can_call
        L = m.LogMcpAudit
        tools = {t.tool_code: t for t in db.scalars(select(m.McpTool)) if not p or _can_call(p, t)}
        stmt = select(L.user_id, L.tool_code, func.count(L.id)).group_by(L.user_id, L.tool_code)
        if p:
            stmt = stmt.where(L.user_id == p.id)
        for uid, key, n in db.execute(stmt):
            if key in tools:
                yield _exact("mcp", f"calls:{uid}:{key}", tools[key].name, "/workbuddy",
                             f"按工具编号归集 {n} 次调用，不提取请求参数", Target(f"tool:{key}", "工具登记", "/workbuddy"),
                             [uid, key], "调用归档")
    if "wecom_api" in modules:
        A = m.SysWecomApiCall
        for doc, method, n in db.execute(select(A.doc_path, A.method, func.count(A.id)).group_by(A.doc_path,A.method)):
            yield _exact("wecom_api", f"api:{doc}:{method}", f"{method} · {doc}", "/admin/wecom-api",
                         f"按接口目录编号归档 {n} 次调用", Target(f"doc:{doc}", "接口目录", "/admin/wecom-api"),
                         [doc,method], "接口调用")
    if "operation_records" in modules:
        from app.services import operations_service
        if p and not operations_service.can_manage_all(p):
            return
        A = m.AuditEvent
        # Only grouped execution metadata, never audit payloads, IPs, or snapshots of protected fields.
        stmt = select(A.module, A.source, func.count(A.id)).group_by(A.module, A.source)
        for module, origin, count in db.execute(stmt):
            if module and origin and module not in {"organizer", "organized_link", "小聚整理"}:
                yield _exact("operation_records", f"audit:{origin}:{module}", module, "/operation-records",
                             f"相同业务模块和来源共 {count} 次操作", Target(f"channel:{origin}", origin, "/operation-records"),
                             [module,origin], "操作归档")


def collect(db, p, modules):
    if "hr" in modules:
        yield from _hr(db, p)
    if "kb" in modules:
        yield from _kb(db, p)
    if modules & {"clean", "imports", "xiaoju"}:
        yield from _imports(db, p, modules)
    if "wecom_sync" in modules:
        yield from _connections(db, p)
    yield from _personal(db, p, modules)
    yield from _platform(db, p, modules)
