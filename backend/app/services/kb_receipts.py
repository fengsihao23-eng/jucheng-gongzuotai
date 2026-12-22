"""从小聚回执的已知业务字段提取授权对象。知识、标书、上传文件和批次各自独立编号。"""
from urllib.parse import parse_qs, urlsplit


_KB_DOCS = {"kb.doc", "kb.docs", "kb.upload", "kb.new_version", "kb.update_doc", "kb.create_entry",
            "kb.edit_entry", "kb.review", "kb.archive"}
_BATCH_VIEWS = {"imports.upload", "imports.analyze", "imports.decision", "imports.batch", "imports.batches",
                "imports.batch_text", "imports.confirm_kb", "imports.to_clean", "imports.to_kb", "imports.to_pool",
                "imports.dismiss", "imports.withdraw", "imports.retry", "imports.wecom_confirm"}
_BIDS = {"kb.bid_check", "mcp.kb.bid_check", "tender.check", "tender.start_check", "tender.reply", "tender.bid_check",
         "tender.generate", "tender.generation"}
_OTHER = {"hr.qa", "mcp.cs.ticket_register", "operations.draft_proposal", "market.intel_brief",
          "notify.my_notifications"}


def relevant(operation_id: str) -> bool:
    """决定截断卡片是否需要回读完整回执。"""
    return isinstance(operation_id, str) and (operation_id in _OTHER or operation_id.startswith(
        ("kb.", "mcp.kb.", "imports.", "clean.", "service.", "tender.", "record_followups.")))


def _rows(value, *containers):
    """仅展开接口的分页、批量、MCP 包装。附件、用户单元格、原文中的 JSON 不作授权依据。"""
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            yield node
            stack.extend(node[k] for k in containers if k in node)


def _add(ids, value):
    # 旧的通知和跟进目标把主键存为字符串。只接受正的 PostgreSQL bigint。
    if isinstance(value, str) and 0 < len(value) <= 19 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is int and 0 < value < 2**63:
        ids.add(value)


def _link(ids, url, *, batch=False, internal_only=False):
    if not isinstance(url, str) or not url or len(url) > 2048:
        return
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("", "http", "https") or (internal_only and (parsed.scheme or parsed.netloc)):
            return
        if parsed.path.rstrip("/") != ("/imports" if batch else "/kb"):
            return
        query = parse_qs(parsed.query, max_num_fields=32)
    except ValueError:
        return
    for key in (("id", "batch") if batch else ("doc",)):
        for value in query.get(key, []):
            _add(ids, value)


def _source(ids, ref):
    if ref.get("doc_id") is not None:
        _add(ids, ref["doc_id"])
    else:
        # 旧的 HR 答疑与标书证据只保留知识原文链接。
        _link(ids, ref.get("url"))


def _pointer(ids, operation_id, row, *, batch=False):
    if operation_id.startswith("record_followups."):
        for target in _rows(row.get("target")):
            if target.get("kind") == ("import" if batch else "knowledge"):
                _add(ids, target.get("id"))
    elif operation_id == "notify.my_notifications":
        if row.get("ref_type") == ("import_batch" if batch else "kb_document"):
            _add(ids, row.get("ref_id"))
        _link(ids, row.get("link"), batch=batch, internal_only=True)


def _import_refs(ids, row):
    _add(ids, row.get("kb_doc_id"))
    for ref in _rows(row.get("kb_doc")):
        _add(ids, ref.get("id"))
    # 老批次的计划在 suggestion 内，现行批次只返回经过权限核对的 agent_plan。
    for parent in _rows(row, "suggestion"):
        for plan in _rows(parent.get("agent_plan")):
            for step in _rows(plan.get("steps")):
                if step.get("kind") == "knowledge":
                    _add(ids, step.get("doc_id"))
                    _add(ids, step.get("duplicate_doc_id"))


def _tender_refs(ids, row):
    for item in _rows(row, "findings", "sections"):
        for key in ("evidence", "citations", "references", "other_sources"):
            for ref in _rows(item.get(key)):
                if key == "other_sources" or ref.get("type") in ("lexiang", "local", "kb"):
                    _source(ids, ref)
    if isinstance(row.get("knowledge_ids"), list):
        for ident in row["knowledge_ids"]:
            _add(ids, ident)


def reference_ids(operation_id: str, data) -> set[int]:
    ids = set()
    if not relevant(operation_id):
        return ids
    for row in _rows(data, "data", "items", "hits", "results", "batches"):
        if operation_id in _BIDS:
            _tender_refs(ids, row)
        elif operation_id.startswith(("kb.", "mcp.kb.")):
            if operation_id in _KB_DOCS or "source_doc_id" in row:
                _add(ids, row.get("id"))
            _add(ids, row.get("doc_id"))
            for ref in _rows(row.get("evidence")):
                _source(ids, ref)
        elif operation_id == "tender.library":
            for documents in row.values():
                for doc in _rows(documents):
                    if "source_doc_id" in doc:
                        _add(ids, doc.get("id"))
        elif operation_id == "hr.qa":
            for source in _rows(row.get("sources")):
                if source.get("from") == "kb":
                    _source(ids, source)
        elif operation_id.startswith("service.") or operation_id == "mcp.cs.ticket_register":
            for suggestion in _rows(row, "suggestion", "ticket"):
                for source in _rows([suggestion.get("kb"), suggestion.get("steps_source")]):
                    _source(ids, source)
        elif operation_id == "operations.draft_proposal":
            for source in _rows(row.get("sources")):
                _add(ids, source.get("id", source.get("doc_id")))
        elif operation_id == "market.intel_brief":
            for source in _rows(row.get("kb")):
                if source.get("ok") is True:
                    _add(ids, source.get("result"))
        elif operation_id in _BATCH_VIEWS:
            _import_refs(ids, row)
        else:
            _pointer(ids, operation_id, row)
    return ids


def batch_ids(operation_id: str, data) -> set[int]:
    ids = set()
    if not relevant(operation_id):
        return ids
    for row in _rows(data, "data", "items", "batches", "results"):
        if operation_id in _BATCH_VIEWS:
            _add(ids, row.get("id"))
        if operation_id.startswith(("imports.", "clean.")):
            _add(ids, row.get("batch_id"))
        else:
            _pointer(ids, operation_id, row, batch=True)
    return ids
