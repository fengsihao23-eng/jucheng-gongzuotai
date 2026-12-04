"""欠款维护标签页 A–G 的 12 个接口。

- 全部 ``Depends(require_menu("operations"))``、全部 ``Cache-Control: no-store``。
- 成功 ``ok(data, headers=HEADERS)``；失败 ``raise not_found / bad_request / forbidden``。
- 所有 GET 只读；``check`` 用全局绑定只读拉取源表快照。
"""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.db import get_db
from app.core.deletion import DeletionIn, verify_deletion
from app.core.deps import Principal, client_ip, require_menu
from app.core.response import forbidden, ok
from app.services import arrears_ledger as ledger_svc
from app.services import arrears_ledger_source as source_svc
from app.services import arrears_tasks as tasks_svc
from app.services import arrears_workbook as workbook_svc

router = APIRouter(prefix="/arrears", tags=["欠款维护"])
HEADERS = {"Cache-Control": "no-store"}
Menu = Depends(require_menu("operations"))


class TaskCreateIn(BaseModel):
    """新建任务请求体；``extra="forbid"`` 拒绝多余字段。

    ``operator`` 不再由用户选择：由当前业务上下文 ``op`` 在服务端强制固定。
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    subtitle: str = ""
    operator: str = ""
    source_url: str = Field(min_length=1, max_length=500)


class TaskUpdateIn(TaskCreateIn):
    """编辑保存请求体：表单字段 + password。

    PRD §5.5 第 2 条要求编辑接口也调用 ``verify_deletion``；因必须携带表单字段，
    这里采用「表单 + password」并在服务层内部构造 ``DeletionIn`` 做**二次验证**，
    安全性更强且无法绕过（DELETE 与 verify-edit 仍严格只用 ``DeletionIn``）。
    """

    password: str = ""


class WorkbookCheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: int


class LedgerDirectoryIn(BaseModel):
    """欠费概况数据源目录配置（人工改配置，需审计）。"""

    model_config = ConfigDict(extra="forbid")

    space_keywords: str = ""
    keywords: str = ""
    sheet_name: str = "全量"
    enabled: bool = True


class LedgerRefreshIn(BaseModel):
    """手动刷新；可指定查看目录内某一历史期次。"""

    model_config = ConfigDict(extra="forbid")

    file_id: str = ""


# ---------------------------------------------------------------- A / B / C / D

@router.get("/overview")
def arrears_overview(p: Principal = Menu, db: Session = Depends(get_db)):
    """三卡金额：total = telecom + mobile，只在 arrears_ledger 内聚合。"""
    return ok(ledger_svc.overview(db), headers=HEADERS)


@router.get("/ledger/options")
def arrears_options(p: Principal = Menu, db: Session = Depends(get_db)):
    """欠费状态 / 区域 / 分组：DISTINCT 实际值 + sorted，零硬编码枚举。"""
    return ok(ledger_svc.options(db), headers=HEADERS)


@router.get("/ledger")
def arrears_ledger(op: str = "all", keyword: str = "", status: str = "", region: str = "",
                   group: str = "", page: int = 1, size: int = 20, sort_key: str = "",
                   sort_dir: str = "", p: Principal = Menu, db: Session = Depends(get_db)):
    """过滤 → 全量结果集排序 → 再分页；size 上限 100；C/D 由后端按 op 锁定运营商。"""
    return ok(ledger_svc.query(db, op=op, keyword=keyword, status=status, region=region,
                               group=group, page=page, size=size, sort_key=sort_key,
                               sort_dir=sort_dir), headers=HEADERS)


# ------------------------------------------------- A/B/C/D 数据源目录（独立于催收任务 Excel）

@router.get("/ledger/source")
def arrears_ledger_source(p: Principal = Menu, db: Session = Depends(get_db)):
    """目录配置 + 已发现期次清单 + 当前生效期次 + 刷新状态。"""
    return ok(source_svc.status(db), headers=HEADERS)


@router.put("/ledger/source")
def configure_arrears_ledger_source(body: LedgerDirectoryIn, request: Request, p: Principal = Menu,
                                    db: Session = Depends(get_db)):
    """人工配置微盘目录；仅保存配置，不触发读取，写审计。"""
    if not p.can("operations:configure") and not p.can("*"):
        raise forbidden("当前账号无权配置欠费概况数据来源")
    before = source_svc.status(db)
    source_svc.configure(db, body.model_dump())
    log_op(db, p.id, "arrears.ledger_source.configure", "arrears_ledger_source", 1,
           before={"directory": before["directory"], "keywords": before["keywords"]},
           after=body.model_dump(), ip=client_ip(request))
    db.commit()
    return ok(source_svc.status(db), headers=HEADERS)


@router.post("/ledger/refresh")
def refresh_arrears_ledger(body: LedgerRefreshIn, p: Principal = Menu,
                           db: Session = Depends(get_db)):
    """手动刷新：整份覆盖只读快照；可指定 file_id 查看目录内某一历史期次。"""
    result = source_svc.refresh(db, force=True, file_id=body.file_id or None)
    return ok(result, headers=HEADERS)


# ---------------------------------------------------------------------- E 任务

@router.get("/tasks")
def arrears_tasks(op: str = "telecom", p: Principal = Menu, db: Session = Depends(get_db)):
    """同一套任务集合按 operator 过滤、is_deleted=False、sort_order,id 排序。"""
    return ok({"items": tasks_svc.list_tasks(db, op)}, headers=HEADERS)


@router.post("/tasks")
def create_arrears_task(body: TaskCreateIn, request: Request, op: str = "", p: Principal = Menu,
                        db: Session = Depends(get_db)):
    """运营商标记由当前业务 ``op`` 固定产生，不由用户选择，也不采信请求体里的 operator。"""
    payload = tasks_svc.apply_business_op(body.model_dump(), op)
    task = tasks_svc.create_task(db, p, payload, client_ip(request))
    return ok({"task": tasks_svc.task_public(task)}, headers=HEADERS)


@router.post("/tasks/{task_id}/verify-edit")
def verify_arrears_edit(task_id: int, body: DeletionIn, p: Principal = Menu,
                        db: Session = Depends(get_db)):
    """仅 ``{"password":"..."}``；首行验证，不改数据库、不写审计。"""
    verify_deletion(db, body)
    task = tasks_svc.load_task(db, task_id)
    return ok({"verified": True, "task": tasks_svc.edit_prefill(task)}, headers=HEADERS)


@router.put("/tasks/{task_id}")
def update_arrears_task(task_id: int, body: TaskUpdateIn, request: Request, op: str = "",
                        p: Principal = Menu, db: Session = Depends(get_db)):
    """编辑同样不允许切换运营商：由业务 ``op`` 固定，忽略请求体里的 operator。"""
    payload = tasks_svc.apply_business_op(body.model_dump(), op)
    task = tasks_svc.update_task(db, p, task_id, payload, client_ip(request))
    return ok({"task": tasks_svc.task_public(task)}, headers=HEADERS)


@router.delete("/tasks/{task_id}")
def delete_arrears_task(task_id: int, body: DeletionIn, request: Request, p: Principal = Menu,
                        db: Session = Depends(get_db)):
    """仅 ``{"password":"..."}``；首行验证，软删且不级联删除 ContractWorkbook。"""
    verify_deletion(db, body)
    tasks_svc.delete_task(db, p, task_id, client_ip(request))
    return ok(headers=HEADERS)


# ------------------------------------------------------------------ G / F 快照

@router.get("/workbook/sheets")
def arrears_workbook_sheets(task_id: int, op: str, p: Principal = Menu,
                            db: Session = Depends(get_db)):
    """严格前缀筛选；index 是原始 0-based 下标；空 sheet 也生成卡片。"""
    task = tasks_svc.load_task(db, task_id)
    return ok(workbook_svc.list_sheets(db, task, op), headers=HEADERS)


@router.get("/workbook/sheet")
def arrears_workbook_sheet(task_id: int, sheet_index: int, op: str, keyword: str = "",
                           p: Principal = Menu, db: Session = Depends(get_db)):
    """全量不分页；越界 → not_found；sheet 名前缀与 op 不一致 → forbidden。"""
    task = tasks_svc.load_task(db, task_id)
    return ok(workbook_svc.sheet_view(db, task, sheet_index, op, keyword), headers=HEADERS)


@router.post("/workbook/check")
def arrears_workbook_check(body: WorkbookCheckIn, p: Principal = Menu,
                           db: Session = Depends(get_db)):
    """立即检查表格更新：用全局绑定只读拉取源表；同 key 30 秒节流。"""
    task = tasks_svc.load_task(db, body.task_id)
    return ok(workbook_svc.check(db, task), headers=HEADERS)


@router.get("/workbook/status")
def arrears_workbook_status(task_id: int, p: Principal = Menu,
                            db: Session = Depends(get_db)):
    """五状态用：revision / checked_at / synced_at / last_error / stale / 全局授权状态。"""
    task = tasks_svc.load_task(db, task_id)
    return ok(workbook_svc.status(db, task), headers=HEADERS)
