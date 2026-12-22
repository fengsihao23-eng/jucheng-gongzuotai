"""统一资料导入：同事上传任何资料 → 按文件类型和内容分流，不要求同事知道数据该进哪张表。

- 表格（xlsx/csv）：先按用途描述/文件名识别目标台账，认不出再按表头匹配模板；有台账导入权限的人直接生成清洗预览
  （clean_job），由本人核对映射后导入；没权限或认不出的进入待整理池，由整理人（imports:handle）分派。
- 文档（docx/pdf/pptx/md/txt）：抽取正文并建议知识库分类，上传人确认分类与可见范围后进入知识库（审核规则见 kb_service）。
- 其他文件或解析失败：进入待整理池，附失败原因。
- 每份资料一条 import_batch，保留原件；撤回时按去向回滚：清洗预览取消 / 已导入台账整批删除（被引用则拒绝）/
  知识库未发布删除、已发布下架。
"""
import codecs
import hashlib
import io
import uuid
from pathlib import Path

from sqlalchemy import func, or_, select, text as sql_text
from sqlalchemy.orm import Session

from app.core.response import BizError, bad_request, conflict, forbidden, not_found
from app.core.config import settings
from app.core.storage import file_brief, read_bytes, save_bytes
from app.core.timeutil import today, utcnow
from app.models import CleanJob, ImportBatch, KbDocument, SysFile, SysUser
from app.services import clean_service, kb_privacy, kb_service, smart_intake
from app.services.kb_extract import (DOC_EXTS, IMAGE_EXTS, MAX_BYTES, TABLE_EXTS, ext_of,
                                     extract_document, needs_vision, validate_archive, vision_available)
from app.services.intake_access import batch_conditions, batch_filter, can_view_batch, can_handle_department

STATUS_NAMES = {"processing": "识别中", "pending": "待确认", "pool": "待整理", "done": "已提交", "withdrawn": "已撤回", "dismissed": "已处理"}
ROUTE_NAMES = {"clean": "业务台账", "kb": "知识库", "pool": "待整理池", "agent": "小聚智能整理"}
HANDLE_BUTTON = "imports:handle"
PRIVATE_NOTICE = "检测到人事档案，仅上传本人可查看原件。已停止智能整理、知识入库和转交。"


def _private_table(data, filename):
    """只在本地检查。工作簿可能有封面，不能只查首张或数据量最大的表。"""
    if ext_of(filename) not in TABLE_EXTS:
        return False
    if not data.startswith(b"PK"):
        for charset in ("utf-8-sig", "gb18030", "utf-16"):
            try:
                sample = codecs.getincrementaldecoder(charset)().decode(data[:65536], final=False)
                return kb_privacy.sensitive(sample)
            except UnicodeError:
                continue
        return False
    from openpyxl import load_workbook
    validate_archive(data)
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            for sheet in book.worksheets:
                if kb_privacy.sensitive(sheet.title):
                    return True
                sample = []
                for row in sheet.iter_rows(max_row=80, max_col=200, values_only=True):
                    values = [str(v)[:100] for v in row if v is not None]
                    if values:
                        sample.append(values)
                        if len(sample) == 30:
                            break
                if kb_privacy.sensitive(sample):
                    return True
        finally:
            book.close()
    except Exception:
        # 破损文件交还现有解析流程，不能在这里把文件内容发送给模型。
        return False
    return False


def mark_private(b):
    """保留原件与撤回已有操作所需的回执，私密资料不进入公共待整理池。"""
    b.route = "private"
    if b.status != "withdrawn":
        b.status, b.note = "private", PRIVATE_NOTICE
    b.suggestion = {**(b.suggestion or {}), "sensitive": True}
    plan = b.suggestion.get("agent_plan") or {}
    if plan.get("state") == "executing":
        b.suggestion = {**b.suggestion, "agent_plan": {**plan, "state": "stopped"}}


def _private_view(b, p, db):
    if b.uploader_id != p.id:
        raise not_found("导入记录")
    withdrawn = b.status == "withdrawn"
    notice = "资料已撤回，仅保留操作回执。" if withdrawn else PRIVATE_NOTICE
    return {"id": b.id, "filename": "已撤回的资料" if withdrawn else b.filename,
            "uploader_id": b.uploader_id, "sensitive": True, "route": "private", "route_name": "个人资料",
            "status": "withdrawn" if withdrawn else "private", "stage": "withdrawn" if withdrawn else "private",
            "status_name": "已撤回" if withdrawn else "仅本人可见", "ready": False, "created_at": b.created_at,
            "updated_at": b.updated_at, "note": notice, "next_step": notice, "suggestion": {}, "content_chars": 0,
            "file": None if withdrawn else file_brief(db.get(SysFile, b.file_id)),
            "source_snapshot": None, "kb_doc": None, "clean_job": None, "agent_plan": None,
            "actions": [] if withdrawn else ["withdraw"]}



def is_handler(p) -> bool:
    return p.is_admin or p.can(HANDLE_BUTTON)


def can_clean(p) -> bool:
    return p.has_menu("clean") and p.can("clean:import")


def classify(filename: str) -> str:
    ext = ext_of(filename)
    if ext in TABLE_EXTS or ext == ".xls":
        return "table"
    if ext in DOC_EXTS or ext in IMAGE_EXTS or ext in (".doc", ".ppt"):
        return "document"
    return "other"


def _handlers(db: Session) -> list[SysUser]:
    from app.core.deps import build_principal
    return [u for u in db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.is_deleted.is_(False)))
            if is_handler(build_principal(u))]


def _notify_pool(db: Session, batches: list[ImportBatch], uploader_name: str) -> None:
    from app.services import notify_service
    batches = [b for b in batches if not kb_privacy.protected_batch(b) and not (b.suggestion or {}).get("auto_import")]
    if not batches:
        return
    uploader_ids = {b.uploader_id for b in batches}
    from app.core.deps import build_principal
    users = [u for u in _handlers(db) if u.id not in uploader_ids
             and all(can_view_batch(build_principal(u), b) for b in batches)]
    if not users or not batches:
        return
    b = batches[0]
    if len(batches) == 1:
        reason = b.suggestion.get("reason") or b.note or ""
        title = f"资料待整理：{b.filename}"
        content = (f"**{uploader_name}** 上传了《{b.filename}》{('（' + b.purpose + '）') if b.purpose else ''}，"
                   f"系统未能自动入库：{reason}")
    else:
        title = f"资料待整理：{uploader_name} 的 {len(batches)} 份资料"
        names = "、".join(f"《{x.filename}》" for x in batches[:5]) + (" 等" if len(batches) > 5 else "")
        content = f"**{uploader_name}** 上传的 {names} 需要人工判断去向{('（' + b.purpose + '）') if b.purpose else ''}。"
    notify_service.send(db, users, "import_pool", title, content, link="/imports?tab=pool", ref_type="import_batch",
                        ref_id=str(b.id))


def _notify_uploader(db: Session, b: ImportBatch, actor_id: int | None, text: str) -> None:
    """别人处理了我的资料（整理人分派、导入、标记已处理、撤回）时通知上传人。自己操作不通知。"""
    from app.services import notify_service
    if not b.uploader_id or b.uploader_id == actor_id:
        return
    u = db.get(SysUser, b.uploader_id)
    notify_service.send(db, [u], "import_result", f"资料处理进度：{b.filename}", text,
                        link="/imports", ref_type="import_batch", ref_id=str(b.id))


def _to_pool(b: ImportBatch, reason: str) -> None:
    if kb_privacy.protected_batch(b):
        mark_private(b)
        return
    b.route, b.status = "pool", "pool"
    b.suggestion = {**(b.suggestion or {}), "reason": reason}


def _start_clean(db: Session, p, b: ImportBatch, data: bytes, target: str) -> None:
    job = clean_service.preview(db, p.id, data, b.filename, purpose=b.purpose, target=target)
    job.mapping = {**job.mapping, "import_batch_id": b.id}
    b.route, b.status, b.target, b.clean_job_id = "clean", "pending", target, job.id
    _source_rules(db, b)


def _source_rules(db, b):
    source = (b.suggestion or {}).get("external_source")
    if source and b.clean_job_id:
        job = db.get(CleanJob, b.clean_job_id)
        if job:
            job.mapping = {**job.mapping, "blocked_source_columns": source.get("complex_columns", [])}
            job.stats = {**job.stats, "blocked_source_columns": source.get("complex_columns", [])}


def _route_table(db: Session, p, b: ImportBatch, data: bytes) -> None:
    metadata = {}
    try:
        rows = clean_service.read_table(data, b.filename, metadata=metadata)
    except BizError as exc:
        _to_pool(b, exc.message)
        return
    if kb_privacy.sensitive([cells for _, cells in rows[:30]]):
        mark_private(b)
        return
    target = clean_service.detect_target(b.purpose, b.filename)
    how = "用途描述/文件名"
    scores = {}
    if not target:
        target, scores = clean_service.guess_target(db, data, b.filename)
        how = "表头匹配"
    ai = None
    if not target:
        ai = _ask_table(db, b, data)
        if ai and ai["target"]:
            target, how = ai["target"], "AI 判断"
    sug = {"target": target, "target_name": clean_service.TARGET_NAMES.get(target), "scores": scores,
           "source": "llm" if ai else "rule", "description": (ai or {}).get("description")}
    header = clean_service.detect_header(rows, clean_service.templates(db)[target or "contract"]) if rows else 0
    sug["table_profile"] = {**metadata, "header_row": rows[header][0] if rows else None,
        "columns": [str(v or "")[:80] for v in rows[header][1][:20]] if rows else [],
        "sample_rows": [[str(v or "")[:120] for v in cells[:20]] for _, cells in rows[header + 1:header + 6]],
        "note": "只展示前 5 行样例；台账导入须核对工作表和完整清洗结果"}
    if not target:
        b.suggestion = sug
        what = f"看起来是「{ai['description']}」，" if ai and ai.get("description") else ""
        _to_pool(b, f"{what}不属于现有的合同 / 商机 / 回款 / 项目台账模板，需要整理人判断去向")
        return
    sug["reason"] = f"按{how}识别为「{clean_service.TARGET_NAMES[target]}」" + (f"（{ai['reason']}）" if ai and ai.get("reason") else "")
    b.suggestion, b.target = sug, target
    if not can_clean(p):
        _to_pool(b, sug["reason"] + "；你没有台账导入权限，已交给整理人导入")
        return
    try:
        _start_clean(db, p, b, data, target)
    except BizError as exc:
        _to_pool(b, f"表格解析失败：{exc.message}")
        return
    job = db.get(CleanJob, b.clean_job_id) if b.clean_job_id else None
    if job and (job.stats or {}).get("not_a_ledger"):
        # 自动猜的台账一行都导不进，说明是进度表/凭证/分析表之类；转知识库，别让人卡在字段映射。
        why = job.stats.get("not_a_ledger_reason") or "表头与台账模板不匹配"
        target_name = clean_service.TARGET_NAMES.get(target, target)
        job.status = "cancelled"
        b.clean_job_id, b.target = None, None
        _route_document(db, b, data)
        if b.route == "kb":
            b.suggestion = {**(b.suggestion or {}), "auto_rerouted": True,
                            "reroute": {"from": target_name, "reason": why}}
            b.note = f"这张表不像{target_name}，已自动转为知识库资料：{why}"
        else:
            _to_pool(b, f"这张表不像{target_name}：{why}")


def _ask_table(db: Session, b: ImportBatch, data: bytes) -> dict | None:
    try:
        rows = clean_service.read_table(data, b.filename)
    except BizError:
        return None
    rows = [r for r in rows if any(not clean_service._is_blank(v) for v in r[1])]
    if not rows:
        return None
    idx = clean_service.detect_header(rows, clean_service.templates(db)["contract"])
    return smart_intake.describe_table(rows[idx][1], [r[1] for r in rows[idx + 1:idx + 6]], b.filename, b.purpose)


def _route_document(db: Session, b: ImportBatch, data: bytes | None = None, text: str | None = None) -> None:
    """文档入知识库待确认；text 已存在时直接复用，避免扫描件重复调用模型。"""
    meta = (b.suggestion or {}).get("extract")
    if not (text or "").strip():
        try:
            out = extract_document(data if data is not None else read_bytes(db.get(SysFile, b.file_id)), b.filename)
        except BizError as exc:
            _to_pool(b, exc.message)
            return
        text, meta = out.text, out.meta()
    text = text.strip()
    if kb_privacy.sensitive(text):
        mark_private(b)
        return
    sug = smart_intake.describe_document(db, b.filename, text, b.purpose)
    b.route, b.status = "kb", "pending"
    b.content = text
    b.suggestion = {**sug, "chars": len(text), "preview": text[:300], "extract": meta or {"method": "text"}}


ZIP_MAX_ENTRIES = settings.import_zip_max_files
ZIP_MAX_TOTAL = settings.import_zip_max_expanded_bytes
ZIP_SKIP = ("__MACOSX/", ".DS_Store", "Thumbs.db", "desktop.ini")


def _dup(db: Session, p, sha: str) -> ImportBatch | None:
    candidates = db.scalars(select(ImportBatch).where(ImportBatch.uploader_id == p.id, ImportBatch.sha256 == sha,
                                                    ImportBatch.status.notin_(["withdrawn", "dismissed"])))
    return next((b for b in candidates if can_view_batch(p, b)), None)


def _one(db: Session, p, data: bytes, filename: str, purpose: str | None, channel: str,
         archive_name: str | None = None, deferred: bool = False, intelligent: bool = False) -> ImportBatch:
    filename = Path(filename or "upload").name[:200]
    sha = hashlib.sha256(data).hexdigest()
    if db.bind.dialect.name == "postgresql":
        lock_key = int(hashlib.sha256(f"import:{p.id}:{sha}".encode()).hexdigest()[:15], 16)
        db.execute(sql_text("select pg_advisory_xact_lock(:key)"), {"key": lock_key})
    if (dup := _dup(db, p, sha)) is not None:
        raise conflict(f"资料重复：你已经上传过同一份文件（{dup.filename}，{STATUS_NAMES.get(dup.status)}），本次不会重复导入",
                       data={"duplicate": True, "batch_id": dup.id, "filename": dup.filename, "status": dup.status})
    f = save_bytes(db, data=data, filename=filename, category="import",
                   key=f"import/{today():%Y-%m}/{uuid.uuid4().hex[:12]}/{filename}", uploader_id=p.id)
    b = ImportBatch(filename=filename, file_id=f.id, sha256=sha, size=len(data), purpose=(purpose or "").strip()[:255] or None,
                    kind=classify(filename), route="pool", status="pool", suggestion={}, uploader_id=p.id,
                    dept_code=p.dept_code, channel=channel, archive_name=archive_name)
    db.add(b)
    db.flush()
    if kb_privacy.protected_batch(b) or _private_table(data, filename):
        mark_private(b)
        return b
    if intelligent:
        b.route, b.status = "agent", "processing"
        b.suggestion = {"agent_mode": True}
        return b
    # 扫描件/图片要逐页调用多模态模型，耗时远超一次请求；先返回「识别中」，由后台任务处理。
    if deferred or needs_vision(data, filename):
        b.status = "processing"
        return b
    _classify_batch(db, p, b, data)
    return b


def _classify_batch(db, p, b, data):
    if kb_privacy.protected_batch(b):
        mark_private(b)
        return
    source = (b.suggestion or {}).get("external_source")
    b.kind = classify(b.filename)  # 旧版本把图片记成 other，重新识别时按当前规则升级
    if b.kind == "table":
        _route_table(db, p, b, data)
    elif b.kind == "document":
        _route_document(db, b, data, text=b.content)
    else:
        _to_pool(b, f"系统不能自动识别 {ext_of(b.filename) or '无扩展名'} 文件，需要整理人处理")
    if source:
        b.suggestion = {**(b.suggestion or {}), "external_source": source}
        _source_rules(db, b)
    db.flush()


def process_many(user_id, batch_ids):
    """上传原件已持久化后后台识别。中断的记录保留，可由本人重试；不自动写台账。"""
    from app.core.db import SessionLocal
    from app.core.deps import build_principal
    for batch_id in batch_ids:
        with SessionLocal() as db:
            candidate = db.get(ImportBatch, batch_id)
            if candidate and candidate.status == "processing" and kb_privacy.protected_batch(candidate):
                mark_private(candidate)
                db.commit()
                continue
            intelligent = bool(candidate and candidate.route == "agent" and candidate.status == "processing")
        if intelligent:
            from app.services import intake_agent
            intake_agent.analyze(batch_id, user_id)
            continue
        with SessionLocal() as db:
            batch = db.scalar(select(ImportBatch).where(ImportBatch.id == batch_id).with_for_update())
            if not batch or batch.status != "processing" or batch.uploader_id != user_id:
                continue
            user = db.get(SysUser, user_id)
            if not user or user.status != 1 or user.is_deleted:
                _to_pool(batch, "上传人账号已停用，需要管理员核对资料归属后处理")
                db.commit()
                continue
            p = build_principal(user)
            try:
                with db.begin_nested():
                    _classify_batch(db, p, batch, read_bytes(db.get(SysFile, batch.file_id)))
            except Exception:
                _to_pool(batch, "自动识别未完成，原件已保留。可重新识别或交给整理人核对，尚未写入台账或知识库")
            if batch.status == "pool":
                _notify_pool(db, [batch], user.name)
            db.commit()


def _locked_clean(db, job_id):
    return db.scalar(select(CleanJob).where(CleanJob.id == job_id).with_for_update()
                     .execution_options(populate_existing=True))


def _zip_name(info) -> str:
    """Windows 压缩的中文文件名多为 GBK 且未置 UTF-8 标志位，zipfile 会按 cp437 解码成乱码，这里还原。"""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("gb18030")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name


def _unzip(data):
    """Validate the whole archive first, then decompress one bounded entry at a time."""
    import io
    import zipfile
    try:
        zf = zipfile.ZipFile(io.BytesIO(data) if isinstance(data, bytes) else data)
    except (zipfile.BadZipFile, OSError):
        raise bad_request("压缩包已损坏或不是 zip 格式") from None
    skipped, chosen, total = [], [], 0
    try:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        for info in infos:
            name = _zip_name(info)
            base = Path(name.replace("\\", "/")).name
            if not base or any(x in name for x in ZIP_SKIP) or base.startswith(("._", "~$")):
                continue
            if len(chosen) + len(skipped) >= ZIP_MAX_ENTRIES:
                raise bad_request(f"压缩包最多 {ZIP_MAX_ENTRIES} 个文件，请拆分后上传")
            if info.flag_bits & 0x1:
                skipped.append({"filename": base, "reason": "加密文件，无法读取"}); continue
            if ext_of(base) in (".zip", ".rar", ".7z"):
                skipped.append({"filename": base, "reason": "压缩包里的压缩包请先解开再上传"}); continue
            if info.file_size > MAX_BYTES:
                skipped.append({"filename": base, "reason": "单个文件超过 50MB"}); continue
            total += info.file_size
            if total > ZIP_MAX_TOTAL:
                raise bad_request(f"压缩包解压后不能超过 {ZIP_MAX_TOTAL // (1024 * 1024)}MB，请拆分上传")
            chosen.append((base, info))
        if not chosen and not skipped:
            raise bad_request("压缩包里没有可导入的文件")
    except Exception:
        zf.close(); raise

    def entries():
        try:
            for base, info in chosen:
                try:
                    with zf.open(info) as stream:
                        content = stream.read(MAX_BYTES + 1)
                    if len(content) > MAX_BYTES:
                        skipped.append({"filename": base, "reason": "单个文件超过 50MB"}); continue
                    yield base, content
                except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
                    skipped.append({"filename": base, "reason": "压缩条目损坏或编码不支持，请单独上传"})
        finally:
            zf.close()
    return entries(), skipped


def create_many(db: Session, p, data: bytes, filename: str, purpose: str | None = None,
                channel: str = "web", deferred: bool = False, intelligent: bool = False) -> dict:
    """上传一个文件；zip 压缩包逐个解开分别建批次。返回 {batches, skipped, archive}。待整理的资料合并成一条通知。"""
    if not data:
        raise bad_request("文件为空")
    filename = Path(filename or "upload").name[:200]
    archive = ext_of(filename) == ".zip"
    if isinstance(data, bytes):
        size = len(data)
    else:
        data.seek(0, 2); size = data.tell(); data.seek(0)
    limit = settings.import_zip_max_bytes if archive else MAX_BYTES
    if size > limit:
        raise bad_request(f"{'压缩包' if archive else '文件'}超过 {limit // (1024 * 1024)}MB，请拆分上传")
    if ext_of(filename) in (".rar", ".7z"):
        raise bad_request("暂不支持 rar / 7z，请改成 zip 压缩包或直接上传文件")
    if ext_of(filename) != ".zip":
        b = _one(db, p, data, filename, purpose, channel, deferred=deferred, intelligent=intelligent)
        if b.status == "pool":
            _notify_pool(db, [b], p.user.name)
        return {"batches": [b], "skipped": [], "archive": None}
    files, skipped = _unzip(data)
    batches = []
    for name, content in files:
        if not content:
            skipped.append({"filename": name, "reason": "空文件"})
            continue
        try:
            with db.begin_nested():
                batches.append(_one(db, p, content, name, purpose, channel, archive_name=filename, deferred=deferred, intelligent=intelligent))
        except BizError as exc:
            skipped.append({"filename": name, "reason": exc.message, **(exc.data or {})})
    if not batches and any(x.get("duplicate") for x in skipped):
        raise conflict("压缩包中的资料重复，本次未重复导入", data={"duplicate": True, "duplicates": skipped})
    if not batches:
        raise bad_request("压缩包里的文件都没能导入：" + "；".join(f"{x['filename']}（{x['reason']}）" for x in skipped[:5]))
    pooled = [b for b in batches if b.status == "pool"]
    if pooled:
        _notify_pool(db, pooled, p.user.name)
    return {"batches": batches, "skipped": skipped, "archive": filename}


def create(db: Session, p, data: bytes, filename: str, purpose: str | None = None, channel: str = "web") -> ImportBatch:
    """单文件上传（兼容旧调用）；zip 请用 create_many。"""
    return create_many(db, p, data, filename, purpose, channel)["batches"][0]


# ---------------------------------------------------------------- 状态同步 / 视图
def _sync(db: Session, b: ImportBatch) -> None:
    """清洗任务的状态在清洗页变化，这里读取后同步到批次。"""
    if b.route == "clean" and b.clean_job_id and b.status == "pending":
        job = db.get(CleanJob, b.clean_job_id)
        if job and job.status == "imported":
            b.status, b.handled_at = "done", job.updated_at
            _notify_uploader(db, b, job.created_by,
                             f"《{b.filename}》已导入{clean_service.TARGET_NAMES.get(b.target, '台账')} "
                             f"{(job.stats or {}).get('imported', 0)} 行。")
        elif job and job.status in ("cancelled", "rolled_back"):
            b.status = "withdrawn"
            b.note = b.note or "已在数据清洗页取消"


def _get(db: Session, p, batch_id: int, *, manage: bool = False, include_receipt: bool = False,
         withdrawing: bool = False) -> ImportBatch:
    query = select(ImportBatch).where(ImportBatch.id == batch_id)
    b = db.scalar(query.with_for_update() if manage else query)
    if b is None or not can_view_batch(p, b, include_receipt=include_receipt and not manage):
        raise not_found("导入记录")
    if manage and not withdrawing:
        if (b.suggestion or {}).get("auto_import"):
            raise forbidden("个人企微材料只能在本人的智能导入核对单处理")
        if b.channel == "wecom":
            from app.services.wecom_import_service import check_saved_source
            check_saved_source(db, b)
    if kb_privacy.protected_batch(b):
        if manage and not withdrawing:
            raise forbidden(PRIVATE_NOTICE)
    else:
        _sync(db, b)
    return b


def _actions(b: ImportBatch, p) -> list[str]:
    if b.route == 'agent':
        from app.services import intake_agent
        return intake_agent.actions(b, p)
    owner, handler = can_view_batch(p, b), can_handle_department(p, b.dept_code)
    acts = []
    if b.status == "pending" and owner:
        if b.route == "kb":
            acts.append("confirm_kb")
            if b.kind == "table" and can_clean(p):
                acts.append("to_clean")
        if b.route == "clean":
            if can_clean(p):
                acts.append("open_clean")
            acts.append("to_kb")  # 表格也可能只是参考资料（如报价清单）
        acts.append("to_pool")
    if b.status == "pool" and owner:
        if b.kind == "table" and can_clean(p):
            acts.append("to_clean")
        if b.kind in ("table", "document") or ext_of(b.filename) in IMAGE_EXTS:
            acts.append("to_kb")
        acts.append("retry")
        if handler:
            acts.append("dismiss")
    if b.status == "processing" and owner:
        acts.append("retry")
    if b.status in ("processing", "pending", "pool", "done") and owner:
        acts.append("withdraw")
    if b.status in ('pending', 'pool') and owner:
        acts.append('analyze_agent')
    return acts


def view(db: Session, b: ImportBatch, p, names: dict | None = None) -> dict:
    if kb_privacy.protected_batch(b):
        return _private_view(b, p, db)
    if (b.suggestion or {}).get("auto_import") and not can_view_batch(p, b):
        if b.uploader_id != p.id:
            raise not_found("导入记录")
        reason = "已撤回，仅保留操作回执" if b.status == "withdrawn" else "原件授权已变化，请重新选择本人企微资料"
        return {"id": b.id, "filename": "企微资料", "status": b.status, "stage": b.status,
                "route": "agent", "channel": b.channel, "uploader_id": p.id, "status_name": reason,
                "next_step": reason, "note": reason, "suggestion": {"auto_import": True},
                "agent_plan": {"auto_import": {"state": "review", "can_confirm": False, "reason": reason,
                                               "imported": 0}}, "file": None, "source_snapshot": None,
                "actions": [], "ready": False, "created_at": b.created_at, "updated_at": b.updated_at}
    names = names if names is not None else dict(db.execute(select(SysUser.id, SysUser.name).where(
        SysUser.id.in_({b.uploader_id, b.handler_id} - {None}))).all())
    job = db.get(CleanJob, b.clean_job_id) if b.clean_job_id else None
    doc = db.scalar(select(KbDocument).where(KbDocument.id == b.kb_doc_id)) if b.kb_doc_id else None
    if b.kb_doc_id and (not doc or not kb_service.can_view(db, p, doc)):
        # 只保留上传人已移除的回执，或代提交人本次操作的结果，不回传文件、摘录和原文编号。
        removed = not doc and b.uploader_id == p.id
        submitted = doc and doc.status == "pending" and b.handler_id == p.id and can_handle_department(p, b.dept_code)
        if not (removed or submitted):
            raise not_found("导入记录")
        return {"id": b.id, "route": b.route, "status": b.status, "created_at": b.created_at,
                "stage": "removed" if removed else "review", "status_name": "入库记录已移除" if removed else "待审核",
                "next_step": "如需再次入库请重新上传" if removed else "已代为提交，请由所属部门审核",
                "ready": False, "filename": "已移除的资料" if removed else "已提交的资料", "suggestion": {},
                "kb_doc": None, "file": None, "source_snapshot": None, "agent_plan": None, "actions": []}
    readiness = {"processing": ("processing", "识别中", b.note or "原件已保存，正在识别。长时间未完成可重新识别"),
                 "pending": ("confirmation", "待核对", "核对分类、可见范围或表格字段后确认"),
                 "pool": ("needs_help", "待整理", "尚未入库，可选择知识库、台账或重新识别"),
                 "withdrawn": ("withdrawn", "已撤回", "资料不再参与检索或统计"),
                 "dismissed": ("dismissed", "已处理（未入库）", "查看整理人的处理说明")}.get(b.status, ("ready", "已入库", ""))
    if b.status == "done" and doc:
        readiness = {"pending": ("review", "待审核", "分类审核通过后，小聚和授权同事才能检索"),
                     "rejected": ("rejected", "已驳回", doc.review_note or "请到知识库修改后重新提交审核"),
                     "archived": ("archived", "已下架", "已从知识检索中移除"),
                     "published": ("ready", "已发布", "已建立检索索引，按可见范围供同事和小聚使用")}[doc.status]
    elif b.status == "done" and job:
        stats = job.stats or {}
        issues = stats.get("error", 0) + stats.get("import_failed", 0)
        readiness = ("failed", "未导入有效记录", "请下载清洗报告，修正异常后重新提交") if not stats.get("imported") else (
            ("partial", "部分入库", f"已导入 {stats['imported']} 行，另有 {issues} 行异常；请核对清洗报告") if issues else
            ("ready", "已入台账", f"已导入 {stats['imported']} 行，使用台账原有权限与统计口径"))
    elif b.status == "done":
        readiness = ("removed", "入库记录已移除", "原件仍保留；如需重新入库，请撤回本次记录后重新上传")
    defaults = {"visibility": "dept" if b.dept_code else "private", "visible_depts": [b.dept_code] if b.dept_code else [], "visible_roles": []}
    source = (b.suggestion or {}).get("external_source")
    if source:
        defaults = {"visibility": "private", "visible_depts": [], "visible_roles": []}
    agent = None
    if b.route == 'agent':
        from app.services import intake_agent
        agent = intake_agent.plan_view(db, p, b)
        state = agent.get('state')
        if b.status == 'processing':
            readiness = ('processing', '导入中' if state == 'executing' else '小聚整理中', b.note or '正在读取、筛选并整理资料')
        elif b.status == 'pending':
            readiness = ('confirmation', '待你决定', agent.get('summary') or '小聚已准备好清单，选择是或否即可')
        elif state == 'attention':
            readiness = ('partial', '需继续处理', agent.get('error') or '请核对已完成和未完成的清单')
        elif state in ('completed', 'stopped'):
            pending_review = any(s.get('document_status') == 'pending' for s in agent.get('steps', []))
            ledger_done = agent.get('totals', {}).get('imported', 0) or any(s.get('kind') == 'business' and s.get('state') == 'executed' for s in agent.get('steps', []))
            readiness = ('review', '待审核', '资料已整理并提交分类审核，审核发布后参与知识检索') if pending_review and not ledger_done else (
                'ready', '已按清单导入', '业务数据已同步；知识原件待分类审核' if pending_review else '已核对业务回执，台账、统计与知识检索按各自规则同步')
    suggestion = dict(b.suggestion or {})
    suggestion.pop("_auto_request", None)
    if suggestion.get("auto_import"):
        if b.uploader_id != p.id:
            raise not_found("导入记录")
        if b.status == "pending":
            readiness = ("confirmation", "待本人核对", b.note or "请核对来源资料和清洗结果")
        elif b.status == "done" and not b.kb_doc_id:
            readiness = ("ready", "已写入台账", b.note or "已核对写入回执")
        elif b.status == "done" and doc:
            if doc.status == "pending":
                readiness = ("review", "待审核", "本人已确认送审，审核通过后可检索")
            elif doc.status == "published":
                readiness = ("ready", "已保存到个人知识库", "已按原知识库权限保存")
    suggestion.pop("agent_plan", None)  # 对外只返回 plan_view 复核过的引用。
    return {"id": b.id, "filename": b.filename, "size": b.size, "purpose": b.purpose, "kind": b.kind,
            "channel": b.channel, "archive_name": b.archive_name,
            "route": b.route, "route_name": "待识别" if b.status == "processing" else ROUTE_NAMES.get(b.route), "status": b.status,
            "status_name": readiness[1], "stage": readiness[0], "next_step": readiness[2], "ready": readiness[0] == "ready",
            "default_visibility": defaults, "target": b.target,
            "source_snapshot": file_brief(db.get(SysFile, source["raw_file_id"])) if source and source.get("raw_file_id") else None,
            "target_name": clean_service.TARGET_NAMES.get(b.target), "suggestion": suggestion, "note": b.note,
            "content_chars": len(b.content or ""), "agent_plan": agent,
            "uploader_id": b.uploader_id, "uploader": names.get(b.uploader_id), "dept_code": b.dept_code,
            "handler": names.get(b.handler_id), "handled_at": b.handled_at, "created_at": b.created_at, "updated_at": b.updated_at,
            "file": file_brief(db.get(SysFile, b.file_id)),
            "clean_job": {"id": job.id, "status": job.status, "stats": {k: v for k, v in (job.stats or {}).items()
                                                                         if k in ("total", "importable", "error", "duplicate",
                                                                                  "imported", "import_failed", "skipped", "rolled_back")}}
            if job else None,
            "kb_doc": {"id": doc.id, "title": doc.title, "status": doc.status,
                       "status_name": kb_service.STATUS_NAMES.get(doc.status), "category": doc.category,
                       "visibility": doc.visibility, "visible_depts": doc.visible_depts, "visible_roles": doc.visible_roles} if doc else None,
            "actions": _actions(b, p)}


def list_batches(db: Session, p, scope: str = "mine", status: str | None = None, page: int = 1,
                 page_size: int = 20) -> dict:
    allowed, own_private = batch_conditions(p, db, include_receipt=True)
    include_private = scope in ("mine", "all") and status in (None, "", "private", "withdrawn")
    q = select(ImportBatch).where(or_(allowed, own_private) if include_private else allowed)
    if scope in ("pool", "all", "todo"):
        if not is_handler(p):
            raise forbidden("只有资料整理人可以查看")
        if scope == "pool":
            q = q.where(ImportBatch.status == "pool")
        elif scope == "todo":
            # 别人上传、已识别完等待确认的资料；仍受 batch_filter 的部门/接手范围限制
            q = q.where(ImportBatch.uploader_id != p.id, ImportBatch.status == "pending")
    else:
        q = q.where(ImportBatch.uploader_id == p.id)
    if status:
        q = q.where(ImportBatch.status == status)
    pending = list(db.scalars(q.where(allowed, ImportBatch.route == "clean", ImportBatch.status == "pending")))
    for b in pending:
        _sync(db, b)
    db.flush()
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = list(db.scalars(q.order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
                           .offset((page - 1) * page_size).limit(page_size)))
    ids = {x for b in rows for x in (b.uploader_id, b.handler_id) if x}
    names = dict(db.execute(select(SysUser.id, SysUser.name).where(SysUser.id.in_(ids))).all()) if ids else {}
    counts = {}
    if is_handler(p):
        counts["pool"] = db.scalar(select(func.count(ImportBatch.id)).where(ImportBatch.status == "pool", allowed)) or 0
        counts["todo"] = db.scalar(select(func.count(ImportBatch.id)).where(
            ImportBatch.uploader_id != p.id, ImportBatch.status == "pending", allowed)) or 0
    counts["mine_pending"] = db.scalar(select(func.count(ImportBatch.id)).where(
        ImportBatch.uploader_id == p.id, ImportBatch.status == "pending", allowed)) or 0
    processing = select(func.count(ImportBatch.id)).where(ImportBatch.status == "processing", allowed)
    if scope == "mine":
        processing = processing.where(ImportBatch.uploader_id == p.id)
    counts["processing"] = db.scalar(processing) or 0
    return {"items": [view(db, b, p, names) for b in rows], "total": total, "page": page, "page_size": page_size,
            "counts": counts, "is_handler": is_handler(p), "can_clean": can_clean(p)}


# ---------------------------------------------------------------- 操作
def _mark(b: ImportBatch, p, status: str, note: str | None = None) -> None:
    b.status = status
    if note:
        b.note = note[:500]
    if b.uploader_id != p.id or status in ("done", "dismissed"):
        b.handler_id = p.id
    b.handled_at = utcnow()


def confirm_kb(db: Session, p, batch_id: int, **meta) -> ImportBatch:
    b = _get(db, p, batch_id, manage=True)
    if kb_privacy.sensitive(meta.get("title"), meta.get("summary")):
        raise forbidden(PRIVATE_NOTICE)
    if b.route != "kb" or b.status != "pending":
        raise conflict("这份资料当前不在「待确认入知识库」状态")
    data = read_bytes(db.get(SysFile, b.file_id))
    from app.core.deps import build_principal
    owner = build_principal(db.get(SysUser, b.uploader_id))
    if (b.suggestion or {}).get("external_source") and not meta.get("visibility"):
        meta["visibility"] = "private"
    d = kb_service.upload_document(db, p, data=data, filename=b.filename, owner=owner,
                                   content=(b.content or "").strip() or None, **meta)
    b.kb_doc_id = d.id
    _mark(b, p, "done", "已发布到知识库" if d.status == "published" else "已提交知识库，等待分类审核人审核")
    db.flush()
    _notify_uploader(db, b, p.id, f"《{b.filename}》{b.note}（{d.category}）。")
    return b


def to_clean(db: Session, p, batch_id: int, target: str) -> ImportBatch:
    b = _get(db, p, batch_id, manage=True)
    if b.kind != "table":
        raise bad_request("只有表格可以导入业务台账")
    if target not in clean_service.TARGET_NAMES:
        raise bad_request("请选择目标台账")
    if b.status not in ("pending", "pool") or (b.route == "clean" and b.clean_job_id):
        raise conflict("这份资料已经在台账导入流程中")
    if not can_clean(p):
        raise forbidden("你没有台账导入权限")
    _start_clean(db, p, b, read_bytes(db.get(SysFile, b.file_id)), target)
    if b.uploader_id != p.id:
        b.handler_id, b.handled_at = p.id, utcnow()
        # 接手后不再显示「你没有台账导入权限」这类待整理原因，避免和「可导入 5 行」自相矛盾
        b.suggestion = {**(b.suggestion or {}), "reason": f"已由{p.user.name}接手导入{clean_service.TARGET_NAMES[target]}"}
    db.flush()
    _notify_uploader(db, b, p.id, f"{p.user.name} 正在把《{b.filename}》导入{clean_service.TARGET_NAMES[target]}。")
    return b


def to_kb(db: Session, p, batch_id: int) -> tuple[ImportBatch, bool]:
    """改为知识库。扫描件/图片不在这里同步跑模型：转后台识别，接口立即返回「识别中」。

    返回 (批次, 是否已排入后台)。调用方负责把 queued=True 的批次交给 process_many。
    """
    b = _get(db, p, batch_id, manage=True)
    if b.status not in ("pending", "pool"):
        raise conflict("这份资料已处理")
    if b.route == "clean" and b.clean_job_id:
        job = _locked_clean(db, b.clean_job_id)
        if job and job.status == "imported":
            raise conflict("已导入台账，请先撤回")
        if job and job.status == "preview":
            job.status = "cancelled"
        b.clean_job_id = None
    data = read_bytes(db.get(SysFile, b.file_id))
    queued = not (b.content or "").strip() and needs_vision(data, b.filename)
    if queued and not vision_available():
        # 同步给出明确原因，不让用户以为「点了放入知识库」已经开始识别
        raise bad_request("这份资料是扫描件或图片，需要用多模态大模型识别；服务器还没有配置可用的视觉模型，"
                          "请联系管理员配置 LLM_VISION_MODEL 或 LLM_MODEL 后重试")
    if queued:
        b.route, b.status = "kb", "processing"
        b.note = "扫描件正在逐页识别，完成后请核对再入库"
    else:
        _route_document(db, b, data, text=b.content)
        if b.status == "pool":
            raise bad_request(b.suggestion.get("reason") or "文件无法放入知识库")
        b.note = None
    if b.uploader_id != p.id:
        b.handler_id, b.handled_at = p.id, utcnow()
    db.flush()
    return b, queued


def to_pool(db: Session, p, batch_id: int, note: str | None = None) -> ImportBatch:
    b = _get(db, p, batch_id, manage=True)
    if b.status != "pending":
        raise conflict("只有待确认的资料可以交给整理人")
    if b.route == "clean" and b.clean_job_id:
        job = _locked_clean(db, b.clean_job_id)
        if job and job.status == "imported":
            raise conflict("已导入台账，不能再转交")
        if job and job.status == "preview":
            job.status = "cancelled"
        b.clean_job_id = None
    _to_pool(b, (note or "").strip()[:200] or "上传人请整理人协助处理")
    db.flush()
    _notify_pool(db, [b], p.user.name)
    return b


def dismiss(db: Session, p, batch_id: int, note: str) -> ImportBatch:
    b = _get(db, p, batch_id, manage=True)
    if not is_handler(p):
        raise forbidden("只有资料整理人可以处理待整理池")
    if b.status != "pool":
        raise conflict("只有待整理的资料可以标记已处理")
    if not (note or "").strip():
        raise bad_request("请写明处理方式，例如「已线下录入」「无需入库」")
    _mark(b, p, "dismissed", note.strip())
    db.flush()
    _notify_uploader(db, b, p.id, f"{p.user.name} 已处理《{b.filename}》：{b.note}")
    return b


def retry(db: Session, p, batch_id: int) -> ImportBatch:
    b = _get(db, p, batch_id, manage=True)
    if b.status not in ("pool", "processing") or b.clean_job_id or b.kb_doc_id:
        raise conflict("只能重新识别尚未进入知识库或台账的资料")
    if b.status == "processing" and (utcnow() - b.updated_at).total_seconds() < 300:
        raise conflict("资料仍在识别中，请稍后刷新；超过 5 分钟未完成可重试")
    b.status, b.note = "processing", None
    b.content = None  # 「重新识别」真的重读原件：扫描件会再次逐页调用模型，而不是复用上次结果
    if b.uploader_id != p.id:
        b.handler_id, b.handled_at = p.id, utcnow()
    b.updated_at = utcnow()
    db.flush()
    return b


def withdraw(db: Session, p, batch_id: int) -> ImportBatch:
    """撤回：按去向回滚已产生的数据。台账记录被后续业务引用时整体拒绝（错误里列出原因）。"""
    b = _get(db, p, batch_id, manage=True, withdrawing=True)
    if kb_privacy.protected_batch(b):
        mark_private(b)
    if b.route == 'agent' or (b.route == "private" and (b.suggestion or {}).get("agent_plan")):
        from app.services import intake_agent
        return intake_agent.withdraw(db, p, b)
    if b.status in ("withdrawn", "dismissed"):
        raise conflict("这份资料已撤回或已处理")
    note = "已撤回"
    if b.clean_job_id:
        job = _locked_clean(db, b.clean_job_id)
        if job and job.status == "preview":
            job.status = "cancelled"
            note = "已撤回（清洗预览已取消）"
        elif job and job.status == "imported":
            if not can_clean(p):
                raise forbidden("已导入台账的资料需由有台账导入权限的人撤回")
            r = clean_service.rollback_job(db, job)
            note = f"已撤回，删除台账记录 {r['removed']} 条"
    if b.kb_doc_id:
        d = db.get(KbDocument, b.kb_doc_id)
        if d and d.status in ("pending", "rejected"):
            kb_service.delete_document(db, p, d.id)
            note = "已撤回（知识库文档已删除）"
        elif d and d.status == "published":
            kb_service.set_archived(db, p, d.id, True)
            note = "已撤回（知识库文档已下架）"
    _mark(b, p, "withdrawn", note)
    db.flush()
    _notify_uploader(db, b, p.id, f"{p.user.name} 撤回了《{b.filename}》：{note}")
    return b
