"""Authorized operations records, including the actual receipt and alarm snapshots."""
from sqlalchemy import func, or_, select

from app.models import (ArrearsLedger, ArrearsTask, OpsAssetMovement, OpsCompetitor, OpsDailyReceipt,
                        OpsEquipment, OpsImportBatch, OpsIncome,
                        OpsMaintenanceRecord, OpsProduct, OpsProject, OpsProjectControl, OpsProjectIncome,
                        OpsProjectProgress, OpsProjectUser, OpsSchool, OpsSchoolVisit, OpsTask, OpsTaskUpdate)
from app.services import operations_daily_income as daily, operations_policy as policy

from .base import Edge, Target


def _relation(index, project_id, section, key, title, kind, version, *, target=None, task=None):
    row = index.ops[project_id]
    path = f"/operations/{project_id}?tab={section}" + (f"&task={task}" if task else "")
    return Edge("operations", key, title, path,
                "按原记录的任务编号归集。" if target else "按原记录的运营项目编号归集。",
                [target or index.operation(row)], [project_id, version], auto=True, native=True,
                reviewer=project_id in index.managed and row.status == "active", kind=kind)


def _tasks(db, p, index):
    ids = index.ids("tasks")
    tasks = {}
    if ids:
        visible = policy.task_access(p) if p is not None else ~policy.archived()
        query = select(OpsTask.id, OpsTask.project_id, OpsTask.title, OpsTask.revision).where(
            OpsTask.project_id.in_(ids), OpsTask.approval_status == "approved", visible)
        tasks = {r.id: r for r in db.execute(query)}
        for t in tasks.values():
            yield _relation(index, t.project_id, "tasks", f"task:{t.id}", t.title, "运营任务", t.revision, task=t.id)
    if tasks:
        update = OpsTaskUpdate
        for tid, count, latest in db.execute(select(update.task_id, func.count(update.id), func.max(update.id))
                .where(update.task_id.in_(tasks), update.kind == "feedback").group_by(update.task_id)):
            t = tasks[tid]
            target = Target(f"ops-task:{tid}", t.title, f"/operations/{t.project_id}?task={tid}")
            yield _relation(index, t.project_id, "tasks", f"task-feedback:{tid}", f"{count} 条任务反馈",
                            "任务反馈", [tid, count, latest], target=target, task=tid)
    ids = index.ids("progress")
    if ids:
        progress = OpsProjectProgress
        grouped = (select(progress.project_id, progress.task_id, func.count(progress.id), func.max(progress.id))
                   .where(progress.project_id.in_(ids), or_(progress.task_id.is_(None), progress.task_id.in_(tasks)))
                   .group_by(progress.project_id, progress.task_id))
        for i, tid, count, latest in db.execute(grouped):
            t = tasks.get(tid)
            if tid and (not t or t.project_id != i):
                continue
            target = Target(f"ops-task:{tid}", t.title, f"/operations/{i}?task={tid}") if t else None
            yield _relation(index, i, "progress", f"progress:{i}:{tid or 0}", f"{index.ops[i].name} · {count} 条进展",
                            "进展与计划", [count, latest], target=target)


def _sections(db, index):
    # Group by stable project FK and section. No contact names, individual debtors or prices are needed.
    for model, section, label in (
        (OpsProjectUser, "user_list", "用户清单"), (OpsProduct, "products", "产品"),
        (OpsCompetitor, "competitors", "对手信息"), (OpsProjectIncome, "income", "项目收入登记"),
        (OpsMaintenanceRecord, "customers", "客户维护"), (OpsMaintenanceRecord, "device_maintenance", "设备维护"),
        (OpsMaintenanceRecord, "collection_maintenance", "催收维护"), (OpsMaintenanceRecord, "arrears", "欠费维护"),
        (OpsSchool, "outreach", "学校档案"), (OpsSchoolVisit, "outreach", "学校走访"),
        (OpsImportBatch, "income", "收入导入"), (OpsImportBatch, "procurement", "采购导入"),
        (OpsAssetMovement, "warehouse", "出入库"), (OpsAssetMovement, "scrap", "报废登记"),
        (OpsIncome, "income", "学校收入登记"),
        (OpsEquipment, "procurement", "学校采购"),
    ):
        ids = index.ids(section)
        if section == "arrears":
            ids = {i for i in ids if index.ops[i].name.strip() != "一键报警"}
        if not ids:
            continue
        child = model in (OpsSchoolVisit, OpsIncome, OpsEquipment)
        project = OpsSchool.project_id if child else model.project_id
        totals = select(project, func.count(model.id), func.max(model.id)).select_from(model)
        if child:
            totals = totals.join(OpsSchool, OpsSchool.id == model.school_id)
        if model == OpsMaintenanceRecord:
            totals = totals.where(model.kind == section)
        if model == OpsImportBatch:
            totals = totals.where(model.kind == ("equipment" if section == "procurement" else "income"))
        if model == OpsAssetMovement:
            scrap = model.action.in_(("scrap_warehouse", "scrap_operating"))
            totals = totals.where(scrap if section == "scrap" else ~scrap)
        for i, count, latest in db.execute(totals.where(project.in_(ids)).group_by(project)):
            yield _relation(index, i, section, f"{model.__tablename__}:{section}:{i}",
                            f"{index.ops[i].name} · {count} 条{label}", label, [count, latest])


def _receipts(db, index):
    projects = {i: index.ops[i] for i in index.ids("income")}
    if not projects:
        return
    entry = OpsDailyReceipt
    # Exclusions, paused projects and source switches match the day and month income reports.
    period = func.to_char(entry.received_on, "YYYY-MM")
    query = (select(entry.project_id, entry.source, period, func.count(entry.id), func.max(entry.id))
             .where(entry.project_id.in_(projects), daily.included_receipts(db, projects))
             .group_by(entry.project_id, entry.source, period))
    for i, source, month, count, latest in db.execute(query):
        if source not in daily.receipt_sources(projects[i]):
            continue
        label = {"bank": "银行", "qr": "扫码"}.get(source, "订单")
        yield _relation(index, i, "income", f"daily:{i}:{source}:{month}",
                        f"{projects[i].name} · {month} · {count} 笔{label}收款", "日收入来源", [count, latest])


def _alarm(db, index):
    ids = index.ids("arrears")
    if not ids:
        return
    # The ledger has no project FK. Use the same global uniqueness rule as the alarm endpoint.
    alarm = list(db.scalars(select(OpsProject.id).where(
        func.trim(OpsProject.name) == "一键报警", OpsProject.status != "deleted").limit(2)))
    if len(alarm) != 1 or alarm[0] not in ids:
        return
    i = alarm[0]
    for model, title in ((ArrearsLedger, "欠费台账"), (ArrearsTask, "催收任务")):
        query = select(model.operator, func.count(model.id), func.max(model.id))
        if model == ArrearsTask:
            query = query.where(~model.is_deleted)
        for operator, count, latest in db.execute(query.group_by(model.operator)):
            if operator not in ("telecom", "mobile"):
                continue
            label = "电信" if operator == "telecom" else "移动"
            yield Edge("operations", f"{model.__tablename__}:{i}:{operator}", f"{label}{title} · {count} 条",
                       f"/operations/{i}?tab=arrears", "欠费维护使用全局唯一的有效一键报警项目。",
                       [index.operation(index.ops[i])], [i, count, latest], auto=True, native=True, kind=title)


def _business_links(db, index):
    if not (index.allowed("expenses") and index.allowed("projects")):
        return
    ids = index.ids("funds")
    if not ids:
        return
    controls = dict(db.execute(select(OpsProjectControl.project_id, OpsProjectControl.business_project_code)
                               .where(OpsProjectControl.project_id.in_(ids))).all())
    settings = index.ids("settings")
    for i in ids:
        op = index.ops[i]
        code = controls.get(i)
        allowed = i in index.managed and i in settings and op.status == "active"
        if code:
            target = index.codes.get(code)
            if target:
                yield Edge("operations", f"business:{i}", op.name, f"/operations/{i}?tab=funds",
                           "按项目设置中指定的业务项目编码关联。", [target], [i, code],
                           auto=True, reviewer=allowed, native=True, kind="业务项目")
        elif allowed and index.matches(op.name, business_only=True):
            yield Edge("operations", f"set-business:{i}", op.name, f"/operations/{i}?tab=settings",
                       "台账中有同名项目。请在项目设置中核实业务项目编码。", [], [op.name, op.owner_id],
                       reviewer=True, native=True, kind="核对业务项目")


def collect(db, p, index):
    yield from _tasks(db, p, index)
    yield from _sections(db, index)
    yield from _receipts(db, index)
    yield from _alarm(db, index)
    yield from _business_links(db, index)
