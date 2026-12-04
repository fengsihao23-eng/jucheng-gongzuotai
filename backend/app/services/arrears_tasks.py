"""催收任务 CRUD、企微地址规范化、``source_key`` 派生、``ensure_source()`` 与审计编排。

设计要点（Q2 方案）：
- 地址规范化正则在本模块内复制一份，**不修改** ``contract_workbook_sync.configure()``。
- ``source_key`` 由规范化地址稳定派生，多个任务绑定同一文件会复用同一 ``ContractWorkbook`` 行。
- ``ensure_source()`` 只登记元数据：不调 ``configure()``、不调企微 CLI、不写 ``log_op``；
  ``presentation_only=True`` 保证现有 1 分钟定时任务只做版本检查并整份覆盖 ``sheets``，零业务写入。
"""
from __future__ import annotations

import re
from hashlib import sha256
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.audit import log_op, snapshot
from app.core.deletion import DeletionIn, verify_deletion
from app.core.response import bad_request, not_found
from app.models import ArrearsTask, ContractWorkbook
from app.services import wecom_authorization

OPS: tuple[str, ...] = ("telecom", "mobile")
TASK_FIELDS: list[str] = ["id", "title", "subtitle", "operator", "source_url", "source_key", "sort_order"]

# 与 contract_workbook_sync.configure() 相同的合法地址形态，复制到本模块以免改动既有源码。
_DOC_URL = re.compile(r"https://doc\.weixin\.qq\.com/sheet/([A-Za-z0-9_-]{5,200})(?:\?[^\s#]*)?(?:#[^\s]*)?")
_WEDRIVE_URL = re.compile(r"wedrive:([A-Za-z0-9_-]{1,200})")
_BARE_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
_INVALID_SOURCE = "企微文件地址格式无效"
_INVALID_PASSWORD = "删除密码不正确，请重新输入"


def normalize_source_url(url: str) -> tuple[str, str, str]:
    """返回 ``(规范化地址, format, docid|file_id)``；格式非法抛 ``bad_request``。

    支持：企微在线表格链接、``wedrive:<file_id>``、裸 ``file_id``（统一补成 ``wedrive:``）。
    """
    raw = (url or "").strip()
    if not raw:
        raise bad_request(_INVALID_SOURCE)
    doc = _DOC_URL.fullmatch(raw)
    if doc:
        docid = doc.group(1)
        return f"https://doc.weixin.qq.com/sheet/{docid}", "workbook", docid
    wedrive = _WEDRIVE_URL.fullmatch(raw)
    if wedrive:
        file_id = wedrive.group(1)
        return f"wedrive:{file_id}", "xlsx", file_id
    if _BARE_ID.fullmatch(raw):
        return f"wedrive:{raw}", "xlsx", raw
    raise bad_request(_INVALID_SOURCE)


def source_key_for(url: str) -> str:
    """由规范化地址派生稳定 key（长度 23，落在 ``String(48)`` 内）。"""
    normalized, _, _ = normalize_source_url(url)
    return "ar-" + sha256(normalized.encode("utf-8")).hexdigest()[:20]


def ensure_source(db: Session, url: str, title: str = "欠款催收共享表") -> ContractWorkbook:
    """登记/复用固定来源元数据行，随后提交。绝不调用 configure() 或企微 CLI。"""
    normalized, fmt, ident = normalize_source_url(url)
    key = source_key_for(url)
    wb = db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == key))
    if wb is None:
        g = wecom_authorization.global_binding(db)
        # g 只作只读探测：全局 reader_id / binding_id 由 check() 在拉取时注入临时 cfg，
        # 不写入 config，避免物理第二份授权信息。
        config: dict[str, Any] = {
            "title": (title or "欠款催收共享表").strip()[:160],
            "format": fmt,
            "url": normalized,
            "enabled": True,
            "auto_apply": False,
            "auto_receipts": False,
            "presentation_only": True,
            # 非空占位使 business_workbook.sheets_for() 不会自动按 sheet 名匹配业务 profile，
            # profile 恒为 None → validate_snapshot() 不抛异常、零业务写入。
            "profiles": {"__arrears_source_only__": None},
            "view_department_ids": [],
            "view_user_ids": [],
        }
        config["docid" if fmt == "workbook" else "file_id"] = ident
        wb = ContractWorkbook(source_key=key, config=config, sheets=[], summary={})
        db.add(wb)
    db.commit()
    return wb


def task_public(task: ArrearsTask) -> dict[str, Any]:
    """任务对外结构（E 页与 verify-edit 预填共用）。"""
    return {
        "id": task.id,
        "title": task.title,
        "subtitle": task.subtitle or "",
        "operator": task.operator,
        "source_url": task.source_url,
        "source_key": task.source_key,
        "sort_order": task.sort_order,
    }


def edit_prefill(task: ArrearsTask) -> dict[str, Any]:
    """verify-edit 通过后的表单预填数据。"""
    return task_public(task)


def load_task(db: Session, task_id: int) -> ArrearsTask:
    """按 id 取未软删的任务；不存在抛 ``not_found("任务不存在")``。"""
    task = db.get(ArrearsTask, task_id)
    if task is None or task.is_deleted:
        raise not_found("任务不存在")
    return task


def list_tasks(db: Session, op: str) -> list[dict[str, Any]]:
    """同一套任务集合按 operator 过滤，按 ``sort_order, id`` 排序。"""
    if op not in OPS:
        raise bad_request("运营商标记无效")
    stmt = (select(ArrearsTask)
            .where(ArrearsTask.is_deleted.is_(False), ArrearsTask.operator == op)
            .order_by(ArrearsTask.sort_order, ArrearsTask.id))
    return [task_public(row) for row in db.scalars(stmt).all()]


def apply_business_op(payload: dict[str, Any], op: str) -> dict[str, Any]:
    """运营商标记由当前业务上下文固定产生，不由用户选择。

    - 传入 ``op``（电信/移动催收进度入口）时**强制覆盖**请求体里的 ``operator``；
    - 未传 ``op`` 时回退到请求体中的既有标记（兼容直接 API 调用与既有测试）；
    - 任何情况下都不允许把运营商写成第三个值。
    """
    result = dict(payload)
    business_op = str(op or "").strip()
    if business_op:
        if business_op not in OPS:
            raise bad_request("运营商标记无效")
        result["operator"] = business_op
    elif not str(result.get("operator") or "").strip():
        raise bad_request("运营商标记无效")
    return result


def _validate(payload: dict[str, Any]) -> tuple[str, str, str, str]:
    """校验并返回 ``(title, subtitle, operator, source_url)``。"""
    title = str(payload.get("title") or "").strip()
    subtitle = str(payload.get("subtitle") or "").strip()
    operator = str(payload.get("operator") or "").strip()
    source_url = str(payload.get("source_url") or "").strip()
    if not title:
        raise bad_request("请填写任务名称")
    if len(title) > 200:
        raise bad_request("任务名称过长")
    if len(subtitle) > 200:
        raise bad_request("副标题过长")
    if not source_url:
        raise bad_request("请填写企微文件地址")
    if operator not in OPS:
        raise bad_request("运营商标记无效")
    normalize_source_url(source_url)
    return title, subtitle, operator, source_url


def _next_sort_order(db: Session, operator: str) -> int:
    current = db.scalar(select(func.coalesce(func.max(ArrearsTask.sort_order), 0))
                        .where(ArrearsTask.operator == operator))
    return int(current or 0) + 1


def create_task(db: Session, p, payload: dict[str, Any], ip: str | None = None) -> ArrearsTask:
    """新建任务：登记来源 + 写审计 + 提交。"""
    title, subtitle, operator, url = _validate(payload)
    ensure_source(db, url, title)
    task = ArrearsTask(title=title, subtitle=subtitle, operator=operator,
                       source_url=url, source_key=source_key_for(url),
                       sort_order=_next_sort_order(db, operator))
    db.add(task)
    db.flush()
    log_op(db, p.id, "arrears.task.create", "arrears_task", task.id,
           after=snapshot(task, TASK_FIELDS), ip=ip)
    db.commit()
    return task


def update_task(db: Session, p, task_id: int, payload: dict[str, Any], ip: str | None = None) -> ArrearsTask:
    """编辑任务：内部构造 ``DeletionIn`` 二次验证（不可绕过）+ before/after 审计 + 提交。"""
    secret = str(payload.get("password") or "")
    if not secret:
        raise bad_request(_INVALID_PASSWORD)
    verify_deletion(db, DeletionIn(password=secret))
    task = load_task(db, task_id)
    before = snapshot(task, TASK_FIELDS)
    title, subtitle, _ignored_operator, url = _validate(payload)
    ensure_source(db, url, title)
    # 运营商标记属于任务的业务归属，编辑不可切换（只保留原值），只能改标题/副标题/文件地址。
    task.title, task.subtitle = title, subtitle
    task.source_url, task.source_key = url, source_key_for(url)
    db.flush()
    log_op(db, p.id, "arrears.task.edit", "arrears_task", task.id,
           before=before, after=snapshot(task, TASK_FIELDS), ip=ip)
    db.commit()
    return task


def delete_task(db: Session, p, task_id: int, ip: str | None = None) -> ArrearsTask:
    """软删任务并写审计；**不级联删除** ``ContractWorkbook``（多任务共用同一文件）。"""
    task = load_task(db, task_id)
    before = snapshot(task, TASK_FIELDS)
    task.is_deleted = True
    db.flush()
    log_op(db, p.id, "arrears.task.delete", "arrears_task", task.id, before=before, ip=ip)
    db.commit()
    return task
