"""小聚 U13 知识图谱 Wiki 与 U14 个人长期工作记忆独立 API 路由模块。

导出两个独立 APIRouter 供集成分支挂载：
- wiki_router: /kb-wiki/*（要求具备知识库菜单权限 require_menu("kb")）
- memory_router: /assistant/memory/*（挂载 assistant_access 权限依赖，强制绑定当前登录用户）
"""
from fastapi import APIRouter, Body, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.assistant import assistant_access
from app.core.audit import log_op
from app.core.db import get_db
from app.core.deps import Principal, client_ip, get_principal, require_menu
from app.core.response import ok
from app.services import kb_wiki, xiaoju_memory

wiki_router = APIRouter(prefix="/kb-wiki", tags=["知识图谱 Wiki"])
memory_router = APIRouter(
    prefix="/assistant/memory",
    tags=["小聚记忆"],
    dependencies=[Depends(assistant_access)],
)

KbUser = Depends(require_menu("kb"))
_PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}


# ============================================================ 请求体模型
_MEMORY_CAT_ALIASES = {
    "project": "focus_project",
    "projects": "focus_project",
    "focus": "focus_project",
    "reporting": "report_style",
    "report": "report_style",
    "style": "preference",
    "habit": "preference",
    "term": "terminology",
    "glossary": "terminology",
    "process": "workflow",
}


def _normalize_memory_category(raw: str | None) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    return _MEMORY_CAT_ALIASES.get(s.lower(), s)


def _derive_memory_key(content: str, category: str) -> str:
    first_line = next((ln.strip() for ln in str(content or "").splitlines() if ln.strip()), "")
    clean = first_line.lstrip("-*#•· ").strip()
    if clean:
        for sep in ("：", ":", "。", "；", ";", "，", ","):
            if sep in clean[:28]:
                head = clean.split(sep, 1)[0].strip()
                if 2 <= len(head) <= 28:
                    return head[: xiaoju_memory.MAX_KEY_LENGTH]
        return clean[:24].rstrip("，,。；;：:") or "个人工作偏好"
    return xiaoju_memory.MEMORY_CATEGORY_LABELS.get(category, "个人工作偏好")


class WikiCompileIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    title: str = Field(default="", max_length=200)
    category: str = Field(default="", max_length=32)
    raw_text: str = Field(
        default="",
        max_length=100_000,
        validation_alias=AliasChoices("raw_text", "content"),
    )
    source_session_id: str | None = Field(
        default="",
        max_length=64,
        validation_alias=AliasChoices("source_session_id", "session_id"),
    )
    source_task_id: str | None = Field(
        default="",
        max_length=64,
        validation_alias=AliasChoices("source_task_id", "task_id"),
    )


class WikiLintIn(BaseModel):
    stale_days: int = Field(default=180, ge=1, le=3650)


class MemoryUpsertIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    mem_key: str | None = Field(
        default=None,
        max_length=xiaoju_memory.MAX_KEY_LENGTH,
        validation_alias=AliasChoices("mem_key", "key", "title"),
    )
    content: str = Field(..., min_length=1, max_length=xiaoju_memory.MAX_CONTENT_LENGTH)
    category: str = Field(default="preference", max_length=32)
    pinned: bool = Field(default=False, validation_alias=AliasChoices("pinned", "is_pinned"))
    source: str = Field(default="manual", max_length=32)


class MemoryPatchIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    mem_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=xiaoju_memory.MAX_KEY_LENGTH,
        validation_alias=AliasChoices("mem_key", "key", "title"),
    )
    content: str | None = Field(default=None, min_length=1, max_length=xiaoju_memory.MAX_CONTENT_LENGTH)
    category: str | None = Field(default=None, max_length=32)
    pinned: bool | None = Field(default=None, validation_alias=AliasChoices("pinned", "is_pinned"))


# ============================================================ U13 知识图谱 Wiki 端点
@wiki_router.get("/graph")
def get_wiki_graph(
    category: str | None = Query(default=None, max_length=32),
    dept_code: str | None = Query(default=None, max_length=16),
    p: Principal = KbUser,
    db: Session = Depends(get_db),
):
    """获取当前用户有权可见的知识库双向链接图谱与统计信息。"""
    result = kb_wiki.build_wiki_graph(
        db,
        p,
        category=category or None,
        dept_code=dept_code or None,
    )
    return ok(result, headers=_PRIVATE_HEADERS)


@wiki_router.get("/doc/{doc_id}/links")
def get_doc_links(
    doc_id: str,
    p: Principal = KbUser,
    db: Session = Depends(get_db),
):
    """获取指定知识文档的出链与当前用户有权可见的反向链接。"""
    result = kb_wiki.get_doc_wiki_links(db, p, doc_id)
    return ok(result, headers=_PRIVATE_HEADERS)


@wiki_router.post("/compile")
def compile_draft(
    body: WikiCompileIn,
    p: Principal = KbUser,
    db: Session = Depends(get_db),
):
    """将原始素材/本人对话或任务洞察编译为带 [[双向链接]] 的待确认词条草稿（绝不直接写库）。"""
    result = kb_wiki.compile_wiki_draft(
        db,
        p,
        title=body.title,
        category=body.category,
        raw_text=body.raw_text,
        source_session_id=body.source_session_id or "",
        source_task_id=body.source_task_id or "",
    )
    return ok(result, headers=_PRIVATE_HEADERS)


@wiki_router.post("/lint")
def run_wiki_lint(
    body: WikiLintIn = Body(default_factory=WikiLintIn),
    p: Principal = KbUser,
    db: Session = Depends(get_db),
):
    """对当前用户有权查看的知识库文档进行全面健康体检。"""
    result = kb_wiki.lint_wiki(db, p, stale_days=body.stale_days)
    return ok(result, headers=_PRIVATE_HEADERS)


# ============================================================ U14 小聚个人长期记忆端点
@memory_router.get("")
def list_user_memories(
    category: str | None = Query(default=None, max_length=32),
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """列出当前登录用户本人的全部长期工作记忆。"""
    items = xiaoju_memory.list_memories(db, p.id, category=category or None)
    return ok(
        {
            "items": items,
            "total": len(items),
            "max_limit": xiaoju_memory.MAX_MEMORIES_PER_USER,
            "categories": xiaoju_memory.CATEGORY_OPTIONS,
        },
        headers=_PRIVATE_HEADERS,
    )


@memory_router.post("")
def save_user_memory(
    request: Request,
    body: MemoryUpsertIn,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """新增或按 mem_key 更新当前登录用户的一条长期工作记忆。"""
    norm_cat = _normalize_memory_category(body.category) or "preference"
    resolved_key = (body.mem_key or "").strip() or _derive_memory_key(body.content, norm_cat)
    item = xiaoju_memory.upsert_memory(
        db,
        p.id,
        key=resolved_key,
        content=body.content,
        category=norm_cat,
        pinned=body.pinned,
        source=body.source,
    )
    # 审计仅记录元数据，绝不落盘正文内容
    log_op(
        db,
        p.id,
        "assistant.memory.upsert",
        "xiaoju_user_memory",
        item["id"],
        after={"mem_key": item["mem_key"], "category": item["category"], "pinned": item["pinned"]},
        ip=client_ip(request),
    )
    db.commit()
    return ok(item, headers=_PRIVATE_HEADERS)


@memory_router.patch("/{memory_id}")
def patch_user_memory(
    memory_id: int,
    request: Request,
    body: MemoryPatchIn,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """按记忆 ID 局部更新当前登录用户本人的记忆（名称/正文/分类/置顶）。"""
    from app.core.response import not_found
    from app.models.ext_xiaoju_wiki_memory import XiaoJuUserMemory

    row = db.get(XiaoJuUserMemory, memory_id)
    if row is None or row.user_id != p.id:
        raise not_found("工作记忆")
    norm_cat = _normalize_memory_category(body.category) if body.category is not None else row.category
    item = xiaoju_memory.upsert_memory(
        db,
        p.id,
        key=body.mem_key if body.mem_key is not None else row.mem_key,
        content=body.content if body.content is not None else row.content,
        category=norm_cat or "preference",
        pinned=body.pinned if body.pinned is not None else row.pinned,
        source=row.source or "manual",
    )
    if body.mem_key is not None and body.mem_key.strip() != row.mem_key:
        db.delete(row)
    log_op(
        db,
        p.id,
        "assistant.memory.patch",
        "xiaoju_user_memory",
        item["id"],
        after={"mem_key": item["mem_key"], "category": item["category"], "pinned": item["pinned"]},
        ip=client_ip(request),
    )
    db.commit()
    return ok(item, headers=_PRIVATE_HEADERS)


@memory_router.delete("/{memory_id}")
def delete_user_memory(
    memory_id: int,
    request: Request,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """删除当前登录用户本人的指定记忆（无权或不存在均返回 404）。"""
    result = xiaoju_memory.delete_memory(db, p.id, memory_id)
    log_op(
        db,
        p.id,
        "assistant.memory.delete",
        "xiaoju_user_memory",
        memory_id,
        ip=client_ip(request),
    )
    db.commit()
    return ok(result, headers=_PRIVATE_HEADERS)


@memory_router.delete("")
def clear_user_memories(
    request: Request,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """清空当前登录用户本人的全部长期工作记忆。"""
    result = xiaoju_memory.clear_memories(db, p.id)
    log_op(
        db,
        p.id,
        "assistant.memory.clear",
        "xiaoju_user_memory",
        p.id,
        after=result,
        ip=client_ip(request),
    )
    db.commit()
    return ok(result, headers=_PRIVATE_HEADERS)


__all__ = ["wiki_router", "memory_router"]
