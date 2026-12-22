"""智能台账草稿。原始文件不可改，逐次修订仅保存用户核对的映射和单元格差异。"""
import re
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from app.core.audit import log_op
from app.core.permissions import BUSINESS_LINES
from app.core.response import BizError, bad_request, conflict, forbidden
from app.models import CleanJob
from app.services import clean_service as clean, kb_privacy, wecom_auto_import as auto


def columns(mapping):
    return [{k: c.get(k) for k in ("col", "field", "header", "label", "unit", "method")}
            for c in mapping if not c.get("added")]


def editable_fields(db, target):
    builtin = {f["key"]: f for f in clean.DEFAULT_TEMPLATES[target]["fields"]}
    result = []
    for f in clean.templates(db)[target]["fields"]:
        key = f["key"]
        if key not in builtin or f["type"] != builtin[key]["type"]:
            continue
        item = {"key": key, "label": f["label"], "type": f["type"],
                "required": bool(f["required"] or key in auto._REQUIRED[target])}
        if f["type"] == "business_line":
            item["options"] = [{"label": text, "value": value} for value, text in BUSINESS_LINES.items()]
        result.append(item)
    return result


def expose(db, job, step, plan):
    step["editable_fields"] = editable_fields(db, job.target)
    plan["columns"] = columns(job.mapping["columns"])
    required = {f["key"] for f in step["editable_fields"] if f["required"]}
    changes = (job.mapping.get("review") or {}).get("changes", [])
    previous = {}
    for item in changes:
        previous.setdefault(item["row"], {})[item["field"]] = item.get("before")
    step["changed_cells"] = len(changes)
    types = {f["key"]: f["type"] for f in step["editable_fields"]}
    inspect = [(item["field"], types.get(item["field"]), item.get("unit")) for item in job.mapping["columns"]
               if item.get("field") and types.get(item["field"]) in ("money", "date")]
    step["preview"], step["review_rows"] = [], []
    step["review_truncated"] = False
    for row in job.rows:
        raw = row.get("_raw") or {}
        unclear = {}
        if not plan["auto_import"].get("can_confirm") and job.status == "preview":
            for key, kind, unit in inspect:
                if key in previous.get(row["_row"], {}) or raw.get(key) in ("", None):
                    continue
                value = clean.nfkc(raw[key]).strip()
                if kind == "money" and auto._amount(value, unit) is None:
                    unclear[key] = "金额或单位不明，请按元填写"
                if kind == "date" and not auto.EXPLICIT_DATE.fullmatch(value):
                    unclear[key] = "请填写完整年月日"
        needs_help = bool(row["_row"] in previous or unclear or row.get("_issues") or row.get("_warnings")
                          or any(row.get(k) in ("", None) for k in required))
        if len(step["preview"]) >= 20 and not needs_help:
            continue
        if len(step["review_rows"]) >= 500:
            step["review_truncated"] = True
            break
        # 不回显从其他合同、人员等反查到的内部编号或诊断。
        visible = {k: v for k, v in row.items() if k not in ("owner_id", "_import_error")}
        visible["_raw"] = {**raw, **previous.get(row["_row"], {})}
        if row.get("_status") == "duplicate":
            visible["_issues"] = ["与已有记录重复"]
        visible["_warnings"] = (["字段需要核对"] if row.get("_warnings") else []) + list(unclear.values())
        # 不将猜出的日期或金额预填为可确认的值，保留原表文本供本人比对。
        for key in unclear:
            visible[key] = None
        if needs_help:
            step["review_rows"].append(visible)
        if len(step["preview"]) < 20:
            step["preview"].append(visible)


def _as_cell(value, column, field):
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    if kb_privacy.sensitive(text) or text.startswith(("=", "+", "@")):
        raise bad_request("请填写普通业务值，不得包含个人档案或公式")
    if field["type"] == "money":
        if not re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?", text):
            raise bad_request("金额请按元填写，最多保留两位小数")
        if column["unit"] == "万元":
            return format(Decimal(text) / 10000, "f")
        return text + "元"
    return text


def _changes(previous, changes, mapping_changed):
    # 列含义调整后，之前逐行补正的值不能悄悄覆盖新映射。
    if previous and mapping_changed:
        raise bad_request("已存在逐行补充，请先重新整理原件再调整列映射")
    edited = {(item["row"], item["field"]): item for item in previous}
    seen = set()
    for item in changes:
        key = (item["row"], item["field"])
        if key in seen:
            raise bad_request(f"第 {item['row']} 行同一字段请只提交一次")
        seen.add(key)
        edited[key] = item
    return list(edited.values())


def apply_review(db, job, rows, review):
    """以原件重建行数据，确认时重新执行同一份修正，不能直接信任之前保存的结果。"""
    fields = {f["key"]: f for f in editable_fields(db, job.target)}
    canonical, _, _ = auto._columns(job.target, rows[0][1], clean.templates(db)[job.target])
    index = {n: list(values) for n, values in rows[1:]}
    allowed = {str(i) for i in range(len(canonical))}
    if not set(review["mapping"]).issubset(allowed):
        raise bad_request("列序号超出原表范围")
    by_field = {}
    for c in canonical:
        key = review["mapping"].get(str(c["col"]))
        if not key:
            if any(c["col"] < len(v) and not clean._is_blank(v[c["col"]]) for v in index.values()):
                raise bad_request(f"第 {c['col'] + 1} 列包含数据，请先明确对应字段")
            c.update(field=None, label=None, method="空列")
            continue
        if key not in fields or key in by_field:
            raise bad_request("字段不存在或同一字段重复映射")
        if c["unit"] and fields[key]["type"] != "money":
            raise bad_request("带金额单位的列只能映射到金额字段")
        c.update(field=key, label=fields[key]["label"], method="本人核对", confidence=1)
        by_field[key] = c
    for edit in review["changes"]:
        key, number = edit["field"], edit["row"]
        if key not in fields or number not in index:
            raise bad_request("请核对原始行号与可编辑字段")
        if key not in by_field:
            column = {"col": len(canonical), "field": key, "label": fields[key]["label"],
                      "header": fields[key]["label"], "unit": None, "method": "本人补充", "added": True,
                      "confidence": 1}
            by_field[key] = column
            canonical.append(column)
            for values in index.values():
                values.extend([None] * (len(canonical) - len(values)))
        c = by_field[key]
        if c["col"] >= len(index[number]):
            raise bad_request(f"第 {number} 行列数不完整，请修正原件")
        edit["before"] = clean.display(index[number][c["col"]])
        index[number][c["col"]] = _as_cell(edit["value"], c, fields[key])
    missing = [field["label"] for k, field in fields.items() if field["required"] and k not in by_field]
    corrected = [(rows[0][0], [col["header"] for col in canonical]), *index.items()]
    if any(kb_privacy.sensitive(values) for _, values in corrected):
        raise forbidden("人事档案不进入台账整理")
    return corrected, canonical, (["缺少字段：" + "、".join(missing)] if missing else [])


def revise(db, p, batch_id, version, mapping, changes):
    from app.services import intake_agent as agent
    batch = agent._batch(db, batch_id, p, True)
    if not auto.enabled(batch) or batch.uploader_id != p.id:
        raise forbidden("仅能补充本人发起的智能导入")
    if not changes and mapping is None:
        raise bad_request("请先修改映射或补充字段")
    plan = dict(batch.suggestion.get("agent_plan") or {})
    if batch.status != "pending" or plan.get("state") != "draft" or plan.get("version") != version:
        raise conflict("该核对单已更新或已处理，请刷新后重试")
    if not plan.get("auto_import", {}).get("can_revise") or len(plan["steps"]) != 1:
        raise conflict("请先核对来源和授权，当前无法直接补充")
    step = dict(plan["steps"][0])
    if step["kind"] != "ledger" or not auto.allowed(p, step["target"]):
        raise forbidden("原台账写入权限已变化")
    record = auto._verify(batch, p)
    auto._check_source(batch, record)
    job = db.scalar(select(CleanJob).where(CleanJob.id == step["job_id"]).with_for_update())
    if (not job or job.status != "preview" or job.created_by != p.id or job.target != step["target"]
            or job.mapping.get("import_batch_id") != batch.id or auto._job_digest(job) != plan["digest"]):
        raise conflict("草稿已变化，请重新整理")
    original = auto._workbook(db, batch, record)
    previous = job.mapping.get("review") or {}
    before = {str(c["col"]): c["field"] for c in job.mapping["columns"] if not c.get("added") and c.get("field")}
    chosen = before if mapping is None else {i: key for i, key in mapping.items() if key}
    review = {"mapping": chosen, "changes": _changes(previous.get("changes", []), changes, before != chosen)}
    rows, columns_now, errors = apply_review(db, job, original, review)
    values, stats = auto._clean(db, job.target, rows, columns_now)
    if stats["skipped_rows"] or len(values) != len(rows) - 1:
        raise bad_request("表头、分组或行数有变化，请修正原表后重新上传")
    can_confirm = False
    reason = "已按补充内容重新核验，请确认后写入。"
    try:
        if errors:
            raise conflict(errors[0])
        auto._check_rows(db, p, job.target, rows, columns_now, values, stats)
        reason = auto._manual_reason(batch, p, job.target, values) or reason
        can_confirm = True
    except BizError as error:
        if error.http_status == 403:
            raise
        reason = error.message
    job.rows, job.stats = values, stats
    job.mapping = {**job.mapping, "columns": columns_now, "review": review}
    step.update(stats=stats, reason="已按本人补充的字段重新核验")
    plan.update(version=uuid4().hex, steps=[step], columns=columns(columns_now), digest=auto._job_digest(job))
    auto._hold(db, batch, reason, plan, can_confirm=can_confirm)
    log_op(db, p.id, "import.agent_revision", "import_batch", batch.id,
           after={"version": plan["version"], "changed_cells": len(changes), "mapping_changed": before != chosen})
    db.flush()
    return batch
