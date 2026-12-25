"""Versioned synchronization with separate read, preview, and publication."""
import json
import logging
from collections import Counter
from datetime import timedelta
from io import BytesIO

from openpyxl import Workbook
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core.audit import log_op
from app.core.config import settings
from app.core.data_sync import MODULE_SYNC_MINUTE, SYNC_MINUTES, next_sync_at
from app.core.db import SessionLocal
from app.core.deps import build_principal
from app.core.response import BizError, bad_request, conflict, forbidden, not_found, page_data
from app.core.timeutil import utcnow
from app.models import ContractWorkbook, SysDepartment, SysUser, WecomSyncRecord, WecomSyncRun, WecomSyncSource
from app.services import business_workbook, dict_service, finance_ledgers, wecom_cli_service as cli, wecom_import_service as imports
from app.services import wecom_sync_catalog as catalog, wecom_sync_mapping as mapping, wecom_sync_reader as reader

log = logging.getLogger(__name__)
LIVE = ("queued", "running")
LEASE = timedelta(minutes=20)
MAX_PREVIEW_BYTES = 16 * 1024 * 1024


def _resource(snapshot):
    target = snapshot.location
    return mapping.digest([target["kind"], target.get("docid") or target.get("file_id")])


def existing_workbook(db, p, module):
    if not module.workbook_view:
        return None
    config = dict_service.get(db, business_workbook.CONFIG, "primary") or {}
    if not config.get("enabled"):
        return None
    wb = db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == config.get("source_key")))
    if not wb or not business_workbook.can_access_view(p, wb.config, module.workbook_view):
        return None
    info = business_workbook.source_info(wb, p)
    return {**info, "original_url": reader.original_url(info["url"]) if info["url"] else None}


def inspect_source(p, module, target, sheet_id, header_row, use_ai):
    catalog.require_manager(p)
    snap = reader.read(p, target, sheet_id, header_row, inspect=True)
    return inspection(snap, module, header_row, use_ai=use_ai)


def inspection(snap, module, header_row, *, use_ai=False):
    return {
        "title": snap.title, "kind": snap.location["kind"], "mode": snap.mode,
        "tables": snap.tables, "sheet_id": snap.sheet_id, "sheet_name": snap.sheet_name,
        "columns": [{**column, "mappable": mapping._simple_column(column)} for column in snap.columns],
        "sample": [row["values"] for row in snap.rows[:5]],
        "text": snap.text[:1000], "structure": mapping.structure(snap, header_row), "header_row": header_row,
        "suggestion": mapping.suggest(snap, module, use_ai),
    }


def _check_audience(db, ids):
    ids = sorted(set(ids))
    actual = set(db.scalars(select(SysDepartment.id).where(SysDepartment.id.in_(ids)))) if ids else set()
    if actual != set(ids):
        raise bad_request("查看范围含不存在的部门，请重新选择")
    return ids


def _check_binding(p, source=None):
    catalog.require_manager(p)
    if source is not None and not source.binding_id:
        raise forbidden("同步来源缺少有效绑定，请由读取人重新确认来源")
    binding = cli._owned(p.id, source.binding_id if source is not None else None)
    scope = imports._scope(p)
    if source is not None and (source.reader_id != p.id or scope != source.scope):
        raise forbidden("同步账号权限或密码已变化，请在列映射中重新确认来源")
    return binding["binding_id"], scope


def create_source(db, p, key, spec, target, sheet_id, header_row, form, alias):
    binding_id, scope = _check_binding(p)
    snapshot = reader.read(p, target, sheet_id, header_row, binding_id=binding_id, inspect=True)
    configured = existing_workbook(db, p, spec)
    if configured and configured.get("url"):
        original = reader.location(url=configured["url"])
        if original.get("docid") and original["docid"] == snapshot.location.get("docid"):
            raise conflict("这份工作簿已通过本模块的固定来源同步，请使用原有同步入口")
    mapped = mapping.validate_mapping(snapshot, header_row, form)
    source = WecomSyncSource(
        module=key, resource_key=_resource(snapshot), sheet_id=snapshot.sheet_id,
        title=(alias.strip() or snapshot.title)[:200], location=snapshot.location, reader_id=p.id,
        binding_id=binding_id, scope=scope, mapping={**mapped, "sheet_name": snapshot.sheet_name},
        audience=[], revision=1, automatic=False, interval_minutes=SYNC_MINUTES,
    )
    db.add(source)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise conflict("此资料和子表已绑定到当前模块") from None
    log_op(db, p.id, "wecom_sync.bind", "wecom_sync_source", source.id, after={"module": key})
    db.commit()
    return source


def may_read(db, p, source):
    if p.id == source.reader_id and catalog.can_manage(p):
        return True
    if source.published_at is None or p.user.department_id not in source.audience:
        return False
    if source.module != "operations":
        return p.data_scope == "all"
    value = source.mapping.get("fixed", {}).get("operations_project", "")
    if value.isdecimal() and 0 < int(value) < 10**18:
        return bool(mapping.visible_link(db, p, "operations_project", {"id": int(value), "code": value}))
    return False


def get_source(db, p, module, ident, *, manage=False, lock=False):
    catalog.module_for(p, module)
    stmt = select(WecomSyncSource).where(WecomSyncSource.module == module, WecomSyncSource.id == ident)
    if lock:
        stmt = stmt.with_for_update()
    source = db.scalar(stmt)
    if not source or not may_read(db, p, source):
        raise not_found("模块同步来源")
    if manage:
        catalog.require_manager(p)
        if source.reader_id != p.id:
            raise forbidden()
    return source


def _current(db, ident, *, config_revision=None):
    stmt = select(WecomSyncRun).where(WecomSyncRun.source_id == ident)
    if config_revision is not None:
        stmt = stmt.where(WecomSyncRun.config_revision == config_revision)
    return db.scalar(stmt.order_by(WecomSyncRun.id.desc()).limit(1))


def _ensure_idle(db, source):
    run = _current(db, source.id)
    if run and run.status in LIVE:
        if run.updated_at > utcnow() - LEASE:
            raise conflict("当前来源正在同步，请等待本次任务结束")
        run.status, run.finished_at = "error", utcnow()
        run.report = {"message": "上次任务中断，已保留发布的数据"}
    return run


def reconfigure(db, p, source, expected, header_row, form):
    if source.revision != expected:
        raise conflict("来源配置已变化，请重新载入")
    _ensure_idle(db, source)
    binding_id, scope = _check_binding(p)
    snap = reader.read(p, source.location, source.sheet_id, header_row, binding_id=binding_id, inspect=True)
    mapped = mapping.validate_mapping(snap, header_row, form)
    if _resource(snap) != source.resource_key or mapped["mode"] != source.mapping["mode"]:
        raise conflict("企业微信资料标识或类型已变化，请作为独立来源接入")
    if source.published_at and mapped["keys"] != source.mapping["keys"]:
        raise conflict("已发布来源的唯一键不能更换，请核对原表或另建来源")
    if source.published_at and mapped["mode"] == "table":
        labels = lambda config: {column["id"]: column["label"] for column in config["fields"]}
        old_labels, new_labels = labels(source.mapping), labels(mapped)
        if any(old_labels.get(key) != new_labels.get(key) for key in mapped["keys"]):
            raise conflict("已发布来源的标识列表头发生变化，请恢复原表标识")
    source.mapping = {**mapped, "sheet_name": snap.sheet_name}
    source.binding_id, source.scope = binding_id, scope
    source.revision += 1
    source.automatic, source.due_at = False, None
    # A new mapping first needs its own preview. Until then expose it only to its owner.
    source.audience = []
    log_op(db, p.id, "wecom_sync.mapping", "wecom_sync_source", source.id, after={"revision": source.revision})
    db.commit()
    return source


def _next_run(now):
    return next_sync_at(now, MODULE_SYNC_MINUTE + (60 if settings.scheduler_sync_only else 0))


def configure(db, p, source, expected, automatic, audience):
    if source.revision != expected:
        raise conflict("来源配置已变化，请重新载入")
    approved = db.scalar(select(WecomSyncRun.id).where(
        WecomSyncRun.source_id == source.id, WecomSyncRun.config_revision == expected,
        WecomSyncRun.status == "published").limit(1))
    if (automatic or audience) and approved is None:
        raise conflict("请先核对并发布此配置的第一版完整数据")
    if audience and source.module == "operations" and not source.mapping["fixed"].get("operations_project"):
        raise bad_request("运营资料共享前请先指定固定运营项目，查看者须有该项目访问权限")
    if automatic or audience:
        _check_binding(p, source)
    source.automatic, source.interval_minutes = automatic, SYNC_MINUTES
    source.audience = _check_audience(db, audience)
    source.due_at = _next_run(utcnow()) if automatic else None
    log_op(db, p.id, "wecom_sync.settings", "wecom_sync_source", source.id,
           after={"automatic": automatic, "interval_minutes": SYNC_MINUTES, "departments": source.audience})
    db.commit()
    return source


def _enqueue(db, source, intent, expected=None):
    run = WecomSyncRun(source_id=source.id, config_revision=source.revision, intent=intent, status="queued",
                      expected_revision=expected, report={}, rows=[])
    db.add(run)
    db.flush()
    return run


def enqueue(db, p, source, preview_id=None):
    _check_binding(p, source)
    prev = _current(db, source.id)
    if prev and prev.status in LIVE and prev.intent == "publish" and prev.report.get("preview_id") == preview_id:
        return prev
    if prev and prev.status == "published" and preview_id is not None and prev.report.get("preview_id") == preview_id:
        return prev
    _ensure_idle(db, source)
    if preview_id is not None:
        if (not prev or prev.id != preview_id or prev.config_revision != source.revision or prev.status != "ready"
                or not prev.report.get("eligible")):
            raise conflict("请核对当前可发布的最新预览")
        run = _enqueue(db, source, "publish", prev.content_revision)
        run.report = {"preview_id": preview_id}
    else:
        run = _enqueue(db, source, "preview")
    db.commit()
    return run


def _acquire(db, run_id):
    source_id = db.scalar(select(WecomSyncRun.source_id).where(WecomSyncRun.id == run_id))
    if source_id is None:
        return None, None
    source = db.scalar(select(WecomSyncSource).where(WecomSyncSource.id == source_id).with_for_update())
    return source, db.get(WecomSyncRun, run_id)


def _principal(db, source):
    user = db.get(SysUser, source.reader_id)
    if not user or user.is_deleted or user.status != 1:
        raise forbidden("同步账号已停用，请联系系统管理员")
    p = build_principal(user)
    catalog.module_for(p, source.module)
    _check_binding(p, source)
    return p


def _compare(db, source, plan):
    prior = {row.identity: row for row in db.scalars(select(WecomSyncRecord).where(WecomSyncRecord.source_id == source.id))}
    positions = {row["identity"] for row in plan if row["identity"]}
    # Only a fully identified dataset can justify marking previous records absent.
    missing = [row for ident, row in prior.items() if row.present and ident not in positions] if all(
        row["identity"] and not row["issues"] for row in plan) else []
    for row in plan:
        old = prior.get(row["identity"])
        if row["issues"]:
            row["status"] = "review"
        elif not old:
            row["status"] = "new"
        elif (old.present and old.mapping_revision == source.revision and old.position == row["position"]
              and old.values == row["values"] and old.links == row["links"]):
            row["status"] = "unchanged"
        else:
            row["status"] = "updated"
    counts = Counter(row["status"] for row in plan)
    return prior, missing, {"total": len(plan), "eligible": len(plan) - counts["review"], "new": counts["new"],
                            "updated": counts["updated"], "unchanged": counts["unchanged"], "review": counts["review"],
                            "missing": len(missing)}


def _publish(db, p, source, run, plan, prior, missing):
    for row in plan:
        if row["status"] in {"review", "unchanged"}:
            continue
        record = prior.get(row["identity"])
        if record is None:
            record = WecomSyncRecord(source_id=source.id, identity=row["identity"])
            db.add(record)
        record.values, record.links = row["values"], row["links"]
        record.position, record.present, record.last_run_id = row["position"], True, run.id
        record.mapping_revision = source.revision
    for record in missing:
        record.present = False
    source.published_at = utcnow()
    log_op(db, p.id, "wecom_sync.publish", "wecom_sync_source", source.id,
           after={"run": run.id, **{key: run.report[key] for key in ("new", "updated", "missing", "review")}})


def _complete(db, p, source, run, snapshot):
    if mapping.structure(snapshot, source.mapping["header_row"]) != source.mapping["structure"]:
        raise conflict("源表结构已变化，保留已有数据。请在列映射中核对新表头")
    plan = mapping.prepare(db, snapshot, source.mapping, principal=p)
    if not plan:
        raise bad_request("源资料没有可核对的记录，保留上次数据")
    encoded = json.dumps(plan, ensure_ascii=False).encode()
    if len(encoded) > MAX_PREVIEW_BYTES or b"\\u0000" in encoded:
        raise bad_request("资料包含不受支持的字符或超出同步容量，请核对原表")
    revision = mapping.digest([source.mapping["structure"], plan])
    prior, missing, report = _compare(db, source, plan)
    run.report = {**run.report, **report, "source_version": snapshot.source_version, "fields": source.mapping["fields"]}
    run.content_revision = revision
    run.rows = plan
    run.status = "ready"
    if run.intent == "publish" and run.expected_revision != revision:
        run.report = {**run.report, "message": "预览后源资料或关联发生变化，请核对这次新预览"}
        return
    if run.intent == "automatic" and not source.automatic:
        return
    if run.intent in {"publish", "automatic"} and report["eligible"]:
        if run.intent == "automatic" and not any(report[key] for key in ("new", "updated", "missing")):
            if not report["review"]:
                run.status, run.rows = "unchanged", []
            return
        run.status = "published"
        _publish(db, p, source, run, plan, prior, missing)


def execute(run_id):
    """Run outside the HTTP request and publish atomically after the external read."""
    with SessionLocal() as db:
        source, run = _acquire(db, run_id)
        if not run or run.status != "queued":
            return
        if run.config_revision != source.revision:
            run.status, run.finished_at = "error", utcnow()
            run.report = {"message": "映射配置已变化，请重新读取"}
            db.commit()
            return
        run.status = "running"
        db.commit()
        try:
            p = _principal(db, source)
            target, sheet_id, header, binding_id = source.location, source.sheet_id, source.mapping["header_row"], source.binding_id
            db.expunge(p.user)
            db.rollback()
            snapshot = reader.read(p, target, sheet_id, header, binding_id=binding_id)
            source, run = _acquire(db, run_id)
            db.refresh(source)
            db.refresh(run, attribute_names=["status", "config_revision", "report"])
            if run.status != "running":
                return
            if run.config_revision != source.revision or source.resource_key != _resource(snapshot):
                raise conflict("配置或企业微信原始资料标识已变化，请重新核对")
            p = _principal(db, source)
            _complete(db, p, source, run, snapshot)
            run.finished_at = utcnow()
            db.commit()
        except Exception as exc:
            db.rollback()
            source, run = _acquire(db, run_id)
            if not run or run.status != "running":
                return
            if isinstance(exc, BizError):
                msg, data = exc.message, exc.data if isinstance(exc.data, dict) else {}
            else:
                log.error("wecom sync run %s failed (%s)", run_id, type(exc).__name__)
                msg, data = "同步任务读取或校验失败，已保留上次数据", {}
            run.report = {**run.report, "message": msg,
                          **{key: data[key] for key in ("authorization_url", "authorization_label") if key in data}}
            run.status, run.finished_at = "error", utcnow()
            db.commit()


def scheduled(db):
    now = utcnow()
    expired = list(db.scalars(select(WecomSyncRun.id).where(
        WecomSyncRun.status == "running", WecomSyncRun.updated_at <= now - LEASE).limit(20)))
    interrupted = 0
    for ident in expired:
        _, run = _acquire(db, ident)
        if run.status == "running" and run.updated_at <= now - LEASE:
            interrupted += 1
            run.status, run.finished_at = "error", now
            run.report = {**run.report, "message": "同步任务中断，已保留发布的数据"}
        db.commit()
    queued = list(db.scalars(select(WecomSyncRun.id).where(WecomSyncRun.status == "queued")
                             .order_by(WecomSyncRun.id).limit(4)))
    due = list(db.scalars(select(WecomSyncSource).where(
        WecomSyncSource.automatic.is_(True), or_(WecomSyncSource.due_at <= now, WecomSyncSource.due_at.is_(None),
                                                WecomSyncSource.interval_minutes != SYNC_MINUTES))
        .order_by(WecomSyncSource.due_at, WecomSyncSource.id).with_for_update(skip_locked=True)))
    for source in due:
        source.interval_minutes, source.due_at = SYNC_MINUTES, _next_run(now)
        last = _current(db, source.id)
        if not last or last.status not in LIVE:
            queued.append(_enqueue(db, source, "automatic").id)
    db.commit()
    for ident in queued:
        execute(ident)
    # execute uses a separate session and persists source errors instead of raising them.
    # Query scalar columns so the identity map cannot report stale 'queued' objects.
    results = db.execute(select(WecomSyncRun.status, WecomSyncRun.intent, WecomSyncRun.report)
                         .where(WecomSyncRun.id.in_(queued))).all() if queued else []
    failed = interrupted + len(queued) - len(results)
    successful = pending = review = 0
    for status, intent, report in results:
        if status == "error":
            failed += 1
        elif status in LIVE:
            pending += 1
        elif status == "ready" and intent != "preview":
            review += 1
        elif status in {"published", "unchanged", "ready"}:
            successful += 1
            review += int(bool(report.get("review")) and intent != "preview")
        else:
            failed += 1
    message = (f"检查 {len(queued) + interrupted} 项企微资料同步，完成 {successful} 项，"
               f"失败 {failed} 项，执行中 {pending} 项，含待核对 {review} 项")
    if not queued and not interrupted:
        return {"status": "skipped", "rows": 0, "message": "本轮没有到期的企微资料同步"}
    return {"status": "failed" if failed else "partial" if pending or review else "success",
            "rows": successful, "message": message}


def run_view(run):
    if not run:
        return None
    return {"id": run.id, "status": run.status, "intent": run.intent, "revision": run.config_revision,
            "report": run.report, "created_at": run.created_at, "finished_at": run.finished_at}


def source_view(db, p, source):
    manage = p.id == source.reader_id and catalog.can_manage(p)
    current = None
    connected = False
    sync_block = None
    if manage:
        try:
            _check_binding(p, source)
            current = _current(db, source.id, config_revision=source.revision)
            connected = True
        except BizError as error:
            sync_block = error.message
    fields = source.mapping["fields"]
    output = {
        "id": source.id, "module": source.module, "title": source.title, "kind": source.location["kind"],
        "mode": source.mapping["mode"], "fields": fields, "sheet_name": source.mapping["sheet_name"],
        "published_at": source.published_at, "can_manage": manage,
    }
    if source.location["kind"] != "file" and (not manage or connected):
        output["original_url"] = reader.original_url(source.location.get("url"))
    if manage:
        output.update(revision=source.revision, audience=source.audience, automatic=source.automatic,
                      interval_minutes=SYNC_MINUTES,
                      due_at=source.due_at if source.interval_minutes == SYNC_MINUTES else _next_run(utcnow()) if source.automatic else None,
                      current_run=run_view(current), sync_block=sync_block,
                      url=source.location.get("url", "") if connected else "",
                      file_id=source.location.get("file_id", "") if connected else "",
                      sheet_id=source.sheet_id, mapping={key: source.mapping[key] for key in
                                                        ("header_row", "columns", "keys", "links", "fixed", "structure")})
        if connected and source.location["kind"] == "file":
            output.update(original_url=reader.original_url(source.location.get("original_url")),
                          can_download_original=True)
    return output


def get_run(db, source, ident, *, current_config=False):
    run = db.get(WecomSyncRun, ident)
    if not run or run.source_id != source.id or current_config and run.config_revision != source.revision:
        raise not_found("同步记录")
    return run


def _records_page(db, p, stmt, page, size):
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    records = db.execute(stmt.order_by(WecomSyncRecord.present.desc(), WecomSyncRecord.id)
                         .offset((page - 1) * size).limit(size))
    output = []
    for record, source in records:
        fields = source.mapping["fields"]
        links = [{"role": role, **visible} for role, value in record.links.items()
                 if (visible := mapping.visible_link(db, p, role, value))]
        output.append({"id": record.id, "source": source.id, "module": source.module, "title": source.title,
                       "position": record.position, "values": {col["id"]: record.values.get(col["id"]) for col in fields},
                       "fields": fields, "links": links, "present": record.present, "updated_at": record.updated_at})
    return page_data(output, total, page, size)


def records_page(db, p, source, page, size, include_retained):
    stmt = select(WecomSyncRecord, WecomSyncSource).join(WecomSyncSource, WecomSyncSource.id == WecomSyncRecord.source_id)
    stmt = stmt.where(WecomSyncRecord.source_id == source.id, WecomSyncRecord.mapping_revision == source.revision)
    if not include_retained:
        stmt = stmt.where(WecomSyncRecord.present.is_(True))
    return _records_page(db, p, stmt, page, size)


def finance_draft(db, p, source, kind):
    spec = catalog.module_for(p, source.module)
    finance_ledgers.require_access(p, kind, write=True)
    if kind not in spec.finance_kinds or source.mapping["mode"] != "table":
        raise bad_request("此来源无法交接到所选财务台账")
    _check_binding(p, source)
    fields = source.mapping["fields"]
    run = _current(db, source.id, config_revision=source.revision)
    if not run or run.status not in {"published", "unchanged"}:
        raise conflict("请先完成最新来源核对，再生成财务入账草稿")
    if run.status == "unchanged":
        run = db.scalar(select(WecomSyncRun).where(
            WecomSyncRun.source_id == source.id, WecomSyncRun.config_revision == source.revision,
            WecomSyncRun.content_revision == run.content_revision, WecomSyncRun.status == "published")
            .order_by(WecomSyncRun.id.desc()).limit(1))
    rows = [row for row in run.rows if not row["issues"]] if run else []
    if not rows:
        raise conflict("没有可交接的已发布记录")
    book = Workbook()
    sheet = book.active
    positions = [row["position"] for row in rows]
    numeric = all(position.isdecimal() and 1 <= int(position) <= 20_000 for position in positions)
    header = source.mapping["header_row"] if numeric else 1

    def write(number, values):
        for index, value in enumerate(values, 1):
            cell = sheet.cell(number, index, value)
            if isinstance(value, str):
                cell.data_type = "s"

    write(header, [field["label"] for field in fields])
    for index, row in enumerate(rows, header + 1):
        write(int(row["position"]) if numeric else index, [row["values"].get(field["id"]) for field in fields])
    payload = BytesIO()
    book.save(payload)
    draft = finance_ledgers.build_draft(db, p, f"{source.title}.xlsx", payload.getvalue(), kind, False, None,
                                        prune_expired=False)
    if any(group["kind"] != kind for group in draft["groups"]):
        raise conflict("来源字段更接近另一张财务台账，请核对后再生成草稿")
    log_op(db, p.id, "wecom_sync.finance_draft", "wecom_sync_source", source.id, after={"kind": kind, "run": run.id})
    db.commit()
    return {"id": draft["id"], "kind": kind, "counts": draft["counts"]}


def related_page(db, p, source, record_id, role, page, size):
    record = db.get(WecomSyncRecord, record_id)
    if (not record or record.source_id != source.id or record.mapping_revision != source.revision
            or role not in mapping.RELATIONS):
        raise not_found("同步关联记录")
    link = record.links.get(role)
    if not link or not mapping.visible_link(db, p, role, link):
        raise not_found("同步关联记录")
    visible_modules = [key for key, spec in catalog.MODULES.items() if any(p.has_menu(menu) for menu in spec.menus)]
    sources = select(WecomSyncSource).where(WecomSyncSource.module.in_(visible_modules))
    targets = [item.id for item in db.scalars(sources) if may_read(db, p, item)]
    stmt = select(WecomSyncRecord, WecomSyncSource).join(WecomSyncSource, WecomSyncSource.id == WecomSyncRecord.source_id)
    stmt = stmt.where(WecomSyncRecord.id != record_id, WecomSyncRecord.present.is_(True),
                      WecomSyncRecord.source_id.in_(targets),
                      WecomSyncRecord.mapping_revision == WecomSyncSource.revision,
                      WecomSyncRecord.links[role]["id"].as_integer() == link["id"])
    return _records_page(db, p, stmt, page, size)
