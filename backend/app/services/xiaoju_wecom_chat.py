"""企业微信端直接与小聚对话闭环（U19）。

核心能力：
1. 按 wecom_userid 安全映射工作台 SysUser，并强制校验 xiaoju_access.require_access(principal)
   （未绑定 / 已停用 / 未开通工作台权限账号返回友好中文提示，绝不越权）。
2. 按 msg_id 幂等去重，防止企微 5s 回调重试导致重复创建任务或重复回复。
3. 支持文本消息与企微语音转写文本（Recognition），先走零延迟确定性快路径，复杂任务创建绑定用户会话的小聚异步任务并推送结果。
4. 安全红线：任何涉及写入确认的任务（awaiting_confirmation / pending_actions），绝不在企微端直接确认写库！
   一律生成带一次性 HMAC 签名且直达工作台确认卡链接（{public_base_url}/xiaoju/{session_id}?action={action_id}）的企微卡片，
   引导员工在已鉴权的工作台页面核验字段后点击确认。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import mask_text
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import Principal, build_principal
from app.core.response import BizError
from app.core.timeutil import TZ, utcnow
from app.integration.wecom import get_wecom
from app.integration.wecom.base import MessageDto
from app.models import SysUser, SysWecomInbound
from app.services import kb_service, xiaoju_access
from app.services.assistant_service import SECRET_PATTERN

log = logging.getLogger("xiaoju.wecom_chat")

REPLY_TEXT_LIMIT = 600
CARD_DESC_LIMIT = 460
CONFIRM_LINK_TTL_SECONDS = 1800

HELP_WORDS = frozenset({"帮助", "help", "?", "？", "菜单", "你好", "您好", "在吗", "hi", "hello", "小聚"})
SEARCH_PREFIXES = ("搜索", "搜", "查知识库", "知识库", "kb ")
DIRECT_CONFIRM_ATTEMPT_RE = re.compile(
    r"(?:直接|帮我|跳过|免确认).{0,6}(?:确认|执行|提交|写库|入库).{0,16}(?:action|确认单|执行单|卡片)?",
    re.I,
)

HELP_TEXT = (
    "我是聚成工作台的小聚，已支持在企业微信内按您的账号权限直接查询和办理：\n"
    "1. 查权限与回款：如「我有哪些权限」「本月回款情况」；\n"
    "2. 查知识库：发送「搜 关键词」，如「搜 年休假」；\n"
    "3. 复杂业务查询与协作：直接发送文字或语音（需开启语音转文字），处理完成后自动回推结果；\n"
    "4. 安全说明：所有数据写入操作都不会在企微直接提交，我会发给您带签名的工作台确认卡链接，请在工作台核验字段后确认。"
)


def _abs_url(path: str, public_base_url: str | None = None) -> str:
    base = (public_base_url or settings.public_base_url).rstrip("/")
    return f"{base}{path if path.startswith('/') else '/' + path}"


def sign_confirmation_link(
    public_base_url: str | None,
    *,
    session_id: str,
    action_id: str,
    user_id: int | None = None,
    ttl_seconds: int = CONFIRM_LINK_TTL_SECONDS,
) -> str:
    """生成直达工作台小聚确认卡的带一次性 HMAC 签名链接。

    格式严格保留 `{public_base_url}/xiaoju/{session_id}?action={action_id}` 前缀，并附加 `exp` 与 `sig`。
    注意：该签名仅用于确认卡防篡改跳转与有效期校验，工作台执行写入时仍须完整校验用户登录态与账号权限。
    """
    base = (public_base_url or settings.public_base_url).rstrip("/")
    exp = int(time.time()) + max(60, int(ttl_seconds))
    uid_part = str(int(user_id)) if user_id is not None else "0"
    payload = f"wecom-confirm:{uid_part}:{session_id}:{action_id}:{exp}"
    sig = hmac.new(settings.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    query = urlencode({"action": action_id, "exp": exp, "sig": sig})
    return f"{base}/xiaoju/{session_id}?{query}"


def verify_confirmation_sig(
    *,
    session_id: str,
    action_id: str,
    user_id: int,
    exp: int,
    sig: str,
) -> bool:
    """校验确认卡跳转链接的 HMAC 签名与有效期。"""
    if not session_id or not action_id or not sig:
        return False
    if int(exp) < int(time.time()):
        return False
    payload = f"wecom-confirm:{int(user_id)}:{session_id}:{action_id}:{int(exp)}"
    expected = hmac.new(settings.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(expected, sig)


def _extract_pending_actions(task_view: dict[str, Any]) -> list[dict[str, Any]]:
    pending: list[dict[str, Any]] = []
    for item in task_view.get("pending_actions") or []:
        if isinstance(item, dict):
            pending.append(item)
    for item in task_view.get("business_actions") or []:
        if isinstance(item, dict) and item.get("state") == "pending":
            if not any(existing.get("id") == item.get("id") for existing in pending):
                pending.append(item)
    return pending


def format_wecom_reply_card(task_view: dict[str, Any], public_base_url: str | None = None) -> dict[str, Any]:
    """将小聚任务视图格式化为企业微信消息负载（安全强制拦截写入确认态）。

    规则：
    - 只要状态为 `awaiting_confirmation` 或存在 `pending_actions` / 待确认的 `business_actions`：
      一律生成引导前往工作台确认卡的 `textcard`，附带 HMAC 签名直达链接，绝不返回直接写库指令。
    - 跨部门只读结果（`shared_read_only=True`）不在企微正文透出受限内容，只发工作台直达卡片。
    """
    base = (public_base_url or settings.public_base_url).rstrip("/")
    state = str(task_view.get("state") or "succeeded")
    session_id = str(task_view.get("session_id") or "")
    user_id = task_view.get("user_id")
    pending_actions = _extract_pending_actions(task_view)
    needs_confirm = state == "awaiting_confirmation" or bool(pending_actions)

    if needs_confirm:
        primary = pending_actions[0] if pending_actions else {}
        action_id = str(primary.get("id") or task_view.get("action_id") or "")
        action_title = str(primary.get("title") or primary.get("operation_id") or "业务写入操作")
        if session_id and action_id:
            confirm_url = sign_confirmation_link(base, session_id=session_id, action_id=action_id, user_id=user_id)
        elif session_id:
            confirm_url = _abs_url(f"/xiaoju/{session_id}", base)
        else:
            confirm_url = _abs_url("/xiaoju", base)

        raw_msg = mask_text(str(task_view.get("message") or f"已准备「{action_title}」，等待您在工作台核验并确认。").strip())
        if len(raw_msg) > 280:
            raw_msg = raw_msg[:280] + "…"
        count_hint = f"（共 {len(pending_actions)} 项待确认）" if len(pending_actions) > 1 else ""
        desc = (
            f"{raw_msg}\n\n"
            f"安全提醒：写入操作绝不在企微端直接执行，请点击前往已鉴权的工作台核验字段后确认{count_hint}。"
        )[:CARD_DESC_LIMIT]

        return {
            "msg_type": "textcard",
            "title": f"待确认：{action_title}"[:64],
            "description": desc,
            "content": desc,
            "url": confirm_url,
            "btntxt": "前往工作台确认",
            "requires_confirmation": True,
            "direct_write_blocked": True,
            "session_id": session_id,
            "action_id": action_id,
            "pending_count": max(1, len(pending_actions)),
        }

    session_url = _abs_url(f"/xiaoju/{session_id}", base) if session_id else _abs_url("/xiaoju", base)

    if task_view.get("shared_read_only"):
        desc = "涉及跨部门受控资料，为确保数据边界安全，请点击回到工作台查阅完整内容。"
        return {
            "msg_type": "textcard",
            "title": "跨部门资料请前往工作台查阅",
            "description": desc,
            "content": desc,
            "url": session_url,
            "btntxt": "打开工作台",
            "requires_confirmation": False,
            "direct_write_blocked": False,
            "session_id": session_id,
        }

    message = mask_text(str(task_view.get("message") or "已处理完成。").strip())
    truncated = len(message) > REPLY_TEXT_LIMIT
    short_msg = (message[:REPLY_TEXT_LIMIT] + "…（完整内容请在工作台查看）") if truncated else message

    if state in {"failed", "cancelled"}:
        return {
            "msg_type": "textcard",
            "title": "小聚任务未完成" if state == "failed" else "小聚任务已取消",
            "description": short_msg[:CARD_DESC_LIMIT],
            "content": short_msg,
            "url": session_url,
            "btntxt": "前往工作台继续",
            "requires_confirmation": False,
            "direct_write_blocked": False,
            "session_id": session_id,
        }

    if state in {"waiting_input", "waiting_admin"}:
        return {
            "msg_type": "textcard",
            "title": "需要补充信息" if state == "waiting_input" else "等待管理员授权",
            "description": short_msg[:CARD_DESC_LIMIT],
            "content": short_msg,
            "url": session_url,
            "btntxt": "打开小聚",
            "requires_confirmation": False,
            "direct_write_blocked": False,
            "session_id": session_id,
        }

    has_rich = bool(task_view.get("links") or task_view.get("artifacts") or task_view.get("workspace_files") or truncated)
    if has_rich and session_id:
        return {
            "msg_type": "textcard",
            "title": "小聚回复",
            "description": short_msg[:CARD_DESC_LIMIT],
            "content": short_msg,
            "url": session_url,
            "btntxt": "在工作台查看详情",
            "requires_confirmation": False,
            "direct_write_blocked": False,
            "session_id": session_id,
        }

    return {
        "msg_type": "text",
        "title": "",
        "content": short_msg,
        "description": short_msg,
        "url": session_url if session_id else None,
        "requires_confirmation": False,
        "direct_write_blocked": False,
        "session_id": session_id,
    }


def dispatch_wecom_reply(wecom_userid: str, payload: dict[str, Any]) -> dict[str, Any]:
    """统一发送企微回复消息，自动兼容 mock 与 live 模式。"""
    msg_type = str(payload.get("msg_type") or "text")
    title = str(payload.get("title") or "")
    content = str(payload.get("description") or payload.get("content") or "")
    url = payload.get("url")
    mode = settings.source_mode("wecom")

    if msg_type == "textcard" and url:
        dto = MessageDto("textcard", title or "聚成小聚", content[:500], url)
    elif msg_type == "markdown":
        dto = MessageDto("markdown", title or "聚成小聚", content[:2000], url)
    else:
        body = content if not url else f'{content}\n<a href="{url}">{title or "打开工作台"}</a>'
        dto = MessageDto("text", "", body[:2000], None)

    try:
        res = get_wecom().send_app_message([wecom_userid], dto)
        return {
            "ok": bool(res.ok),
            "msgid": res.msgid,
            "invalid_users": list(res.invalid_users or []),
            "error": res.error,
            "mode": mode,
            "msg_type": dto.msg_type,
        }
    except Exception as exc:  # noqa: BLE001 外部网络或未配凭证时安全降级返回
        log.warning("dispatch_wecom_reply failed for %s: %s", wecom_userid, exc, exc_info=True)
        return {
            "ok": False,
            "msgid": None,
            "invalid_users": [],
            "error": str(exc)[:300],
            "mode": mode,
            "msg_type": dto.msg_type,
        }


def _resolve_wecom_principal(db: Session, wecom_userid: str) -> tuple[SysUser | None, Principal | None, str | None]:
    clean_uid = (wecom_userid or "").strip()
    if not clean_uid:
        return None, None, "无法识别企业微信成员身份，请确认已从企业微信「聚成工作台」应用内发起对话。"

    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == clean_uid))
    if user is None or user.is_deleted or user.status != 1:
        return None, None, "您的企业微信账号尚未绑定聚成工作台或已停用，请联系平台管理员核对账号状态。"

    if settings.source_mode("wecom") == "live":
        marker = (user.preferences or {}).get("company_directory")
        if not isinstance(marker, dict) or marker.get("corp_id") != settings.wecom_corp_id:
            return None, None, "您的企业微信账号尚未完成本企业通讯录绑定，请联系平台管理员同步通讯录后再使用小聚。"

    principal = build_principal(user)
    try:
        xiaoju_access.require_access(principal)
    except BizError as exc:
        return user, None, exc.message
    return user, principal, None


def _record_inbound_dedup(
    db: Session,
    *,
    msg_id: str,
    wecom_userid: str,
    user: SysUser | None,
    msg_type: str,
    preview: str,
) -> tuple[SysWecomInbound | None, bool]:
    """按 msg_id 幂等登记；若已存在则返回 (None, True) 表示重复回调。"""
    clean_msg_id = (msg_id or "").strip()[:96]
    if not clean_msg_id:
        return None, False

    row = SysWecomInbound(
        msg_id=clean_msg_id,
        wecom_userid=wecom_userid[:64],
        user_id=user.id if user else None,
        msg_type=(msg_type or "text")[:16],
        preview=(mask_text(preview or "")[:200] or None),
        status="received",
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
        db.commit()
        return row, False
    except IntegrityError:
        db.rollback()
        return None, True


def _finish_inbound(db: Session, row: SysWecomInbound | None, status: str, error: str | None = None, task_id: str | None = None) -> None:
    if row is None:
        return
    try:
        managed = db.get(SysWecomInbound, row.id)
        if managed is None:
            return
        managed.status = status
        managed.error = error[:300] if error else None
        if task_id:
            managed.task_id = task_id[:64]
        managed.replied_at = utcnow()
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        log.warning("update SysWecomInbound %s failed", row.id, exc_info=True)


def _safe_record_telemetry(
    db: Session,
    *,
    task: dict[str, Any],
    user_id: int,
    dept_name: str,
    fastpath: bool,
    fallback_used: bool,
) -> None:
    try:
        from app.services import xiaoju_telemetry
        with db.begin_nested():
            xiaoju_telemetry.record_task_telemetry(
                db,
                task,
                user_id=user_id,
                dept_name=dept_name,
                fastpath=fastpath,
                fallback_used=fallback_used,
            )
        db.commit()
    except Exception:  # noqa: BLE001 治理表尚未迁移或异常时不阻断企微回复
        db.rollback()


def _kb_quick_answer(db: Session, principal: Principal, query: str) -> tuple[str, str]:
    hits = kb_service.search(db, query, limit=3, viewer=principal)
    if not hits:
        return f"知识库中暂未找到与「{query}」相关的已发布内容，您可以换个关键词或前往知识库查看。", _abs_url("/kb")
    lines = []
    for idx, item in enumerate(hits, 1):
        snippet = item["snippet"].replace("<mark>", "").replace("</mark>", "")[:90]
        heading = f" § {item['heading']}" if item.get("heading") else ""
        lines.append(f"{idx}. 《{item['title']}》{heading}\n{snippet}")
    return "在知识库找到以下内容：\n" + "\n".join(lines), _abs_url(f"/kb?q={quote(query)}")


def _try_fastpath(db: Session, principal: Principal, text: str) -> dict[str, Any] | None:
    """零延迟确定性快路径（严格只读，绝不触发写库）。"""
    lowered = text.lower()
    if lowered in HELP_WORDS:
        return {"text": HELP_TEXT, "title": "小聚使用说明", "url": _abs_url("/xiaoju"), "operation": "wecom.help"}

    if xiaoju_access.account_question(text):
        access_info = xiaoju_access.summary(db, principal)
        return {
            "text": xiaoju_access.account_answer(access_info),
            "title": "我的工作台权限",
            "url": _abs_url("/xiaoju"),
            "operation": "xiaoju.account_permissions",
        }

    for prefix in SEARCH_PREFIXES:
        if lowered.startswith(prefix):
            q = text[len(prefix):].strip(" ：:")
            answer, url = _kb_quick_answer(db, principal, q or text)
            return {"text": answer, "title": "知识库检索结果", "url": url, "operation": "kb.search"}

    if xiaoju_access.monthly_question(text):
        if not principal.has_menu("collections"):
            return {
                "text": "当前账号没有开通「回款情况」权限，无法查询本月回款数据。请联系管理员核对菜单及负责人范围。",
                "title": "权限提示",
                "url": _abs_url("/xiaoju"),
                "operation": "collections.monthly_denied",
            }
        try:
            from app.services.xiaoju_business import BusinessExecutor
            executor = BusinessExecutor(principal.id, read_only=True, intent=text)
            answer = xiaoju_access.monthly_answer(principal, executor)
            return {
                "text": answer,
                "title": "本月回款情况",
                "url": _abs_url("/collections"),
                "operation": "collections.collection_board",
            }
        except Exception as exc:  # noqa: BLE001
            log.warning("fastpath monthly collections failed: %s", exc)
            return None

    return None


def _ensure_wecom_session(db: Session, user: SysUser) -> str:
    """获取或创建当前员工固定的企业微信对话会话；若账号权限变更使旧会话失效，自动新建。"""
    from app.services import xiaoju_sessions as sessions

    prefs = dict(user.preferences or {})
    sid = (prefs.get("wecom_chat") or {}).get("session_id")
    if sid:
        try:
            sessions.load(user.id, sid)
            return sid
        except BizError:
            pass
    sid = sessions.create(user.id, title="企业微信对话")["id"]
    prefs["wecom_chat"] = {"session_id": sid, "created_at": datetime.now(TZ).isoformat()}
    user.preferences = prefs
    db.commit()
    return sid


def _wait_and_push_result(
    *,
    inbound_id: int | None,
    user_id: int,
    dept_name: str,
    wecom_userid: str,
    task_id: str,
    session_id: str,
    poll_seconds: float = 1.5,
) -> dict[str, Any]:
    from app.services import xiaoju_service

    deadline = time.time() + settings.assistant_task_timeout_seconds + 60
    task_view: dict[str, Any] | None = None
    while time.time() < deadline:
        try:
            task_view = xiaoju_service.read(task_id, user_id)
        except Exception:  # noqa: BLE001
            log.exception("read xiaoju task %s failed", task_id)
            break
        if task_view.get("state") in xiaoju_service.TERMINAL:
            break
        time.sleep(poll_seconds)

    if task_view is None or task_view.get("state") not in xiaoju_service.TERMINAL:
        card = {
            "msg_type": "textcard",
            "title": "任务仍在处理中",
            "description": "该任务耗时较长，请点击前往工作台小聚对话页面查看实时进度与结果。",
            "content": "该任务耗时较长，请点击前往工作台小聚对话页面查看实时进度与结果。",
            "url": _abs_url(f"/xiaoju/{session_id}"),
            "btntxt": "打开小聚",
            "requires_confirmation": False,
            "direct_write_blocked": False,
            "session_id": session_id,
        }
        send_res = dispatch_wecom_reply(wecom_userid, card)
        status, err = "failed", "等待小聚任务超时"
    else:
        card = format_wecom_reply_card(task_view, settings.public_base_url)
        send_res = dispatch_wecom_reply(wecom_userid, card)
        status = "done" if send_res["ok"] else "failed"
        err = None if send_res["ok"] else (send_res.get("error") or "回复发送失败")

    with SessionLocal() as db:
        if inbound_id is not None:
            row = db.get(SysWecomInbound, inbound_id)
            _finish_inbound(db, row, status, err, task_id=task_id)
        if task_view is not None:
            _safe_record_telemetry(
                db,
                task=task_view,
                user_id=user_id,
                dept_name=dept_name,
                fastpath=False,
                fallback_used=False,
            )
    return {"card": card, "dispatch": send_res, "task": task_view}


def start_async_waiter(**kwargs: Any) -> None:
    """后台等待小聚任务结束并推送企微卡片（测试可通过 monkeypatch 或 wait_sync=True 控制）。"""
    task_id = str(kwargs.get("task_id") or "")
    threading.Thread(
        target=_wait_and_push_result,
        kwargs=kwargs,
        name=f"xiaoju-wecom-{task_id[:8]}",
        daemon=True,
    ).start()


def handle_wecom_agent_message(
    db: Session,
    *,
    wecom_userid: str,
    msg_type: str,
    content: str,
    media_id: str = "",
    msg_id: str = "",
    recognition: str = "",
    wait_sync: bool = False,
) -> dict[str, Any]:
    """处理企业微信成员发给「聚成工作台」自建应用的小聚对话消息。

    参数：
        db: SQLAlchemy Session
        wecom_userid: 企业微信成员 UserId
        msg_type: 消息类型（text / voice 等）
        content: 文本内容（voice 消息若调用方直接将转写文本传入 content 也可自动兼容）
        media_id: 媒体素材 ID（语音/图片等，可选）
        msg_id: 企微消息唯一 ID，用于幂等去重
        recognition: 企微语音消息的 Recognition 识别文本（可选）
        wait_sync: 是否同步等待异步任务结果（默认 False 走后台线程，测试场景可置 True）
    """
    started = time.monotonic()
    kind = (msg_type or "text").strip().lower()
    effective_text = (recognition or content or "").strip() if kind == "voice" else (content or "").strip()

    user, principal, denial_msg = _resolve_wecom_principal(db, wecom_userid)
    inbound_row, is_dup = _record_inbound_dedup(
        db,
        msg_id=msg_id,
        wecom_userid=wecom_userid,
        user=user,
        msg_type=kind,
        preview=effective_text or media_id,
    )
    if is_dup:
        return {
            "ok": True,
            "status": "duplicate",
            "duplicate": True,
            "msg_id": msg_id,
            "wecom_userid": wecom_userid,
        }

    if denial_msg or user is None or principal is None:
        payload = {"msg_type": "text", "title": "", "content": denial_msg or "当前账号暂无小聚使用权限。"}
        send_res = dispatch_wecom_reply(wecom_userid, payload)
        _finish_inbound(db, inbound_row, "ignored", denial_msg)
        return {
            "ok": False,
            "status": "denied",
            "message": denial_msg,
            "reply": payload,
            "dispatch": send_res,
        }

    dept_name = user.department.name if user.department else ""

    if kind not in {"text", "voice"}:
        tip = "小聚企微对话目前支持文字消息和已开启语音转文字的语音消息；上传表格或文档请点击底部菜单「上传资料」。"
        payload = {"msg_type": "text", "title": "", "content": tip}
        send_res = dispatch_wecom_reply(wecom_userid, payload)
        _finish_inbound(db, inbound_row, "ignored", f"unsupported:{kind}")
        return {"ok": True, "status": "ignored", "message": tip, "reply": payload, "dispatch": send_res}

    if kind == "voice" and not effective_text:
        tip = "已收到您的语音消息，但未能获取语音转写文本（Recognition）。请直接发送文字告诉我您的需求。"
        payload = {"msg_type": "text", "title": "", "content": tip}
        send_res = dispatch_wecom_reply(wecom_userid, payload)
        _finish_inbound(db, inbound_row, "ignored", "empty_voice_recognition")
        return {"ok": True, "status": "ignored", "message": tip, "reply": payload, "dispatch": send_res}

    if not effective_text:
        _finish_inbound(db, inbound_row, "ignored", "empty_content")
        return {"ok": True, "status": "ignored", "message": "消息内容为空"}

    # 安全红线 1：严禁聊天输入密钥凭证
    if SECRET_PATTERN.search(effective_text):
        warn = "安全提醒：聊天消息不接收或转发密钥/令牌凭证，请前往工作台「接入配置」安全录入。"
        payload = {"msg_type": "text", "title": "", "content": warn}
        send_res = dispatch_wecom_reply(wecom_userid, payload)
        _finish_inbound(db, inbound_row, "ignored", "secret_rejected")
        return {"ok": False, "status": "blocked", "message": warn, "reply": payload, "dispatch": send_res}

    # 安全红线 2：企微端严禁通过指令直接绕过确认单写库
    if DIRECT_CONFIRM_ATTEMPT_RE.search(effective_text):
        warn = "安全提醒：所有业务写入确认均须在已鉴权的工作台页面核验字段后手动点击确认，企业微信端不支持直接确认写库。"
        payload = {
            "msg_type": "textcard",
            "title": "请前往工作台核验确认",
            "description": warn,
            "content": warn,
            "url": _abs_url("/xiaoju"),
            "btntxt": "打开工作台",
            "requires_confirmation": True,
            "direct_write_blocked": True,
        }
        send_res = dispatch_wecom_reply(wecom_userid, payload)
        _finish_inbound(db, inbound_row, "done")
        return {
            "ok": True,
            "status": "blocked_direct_confirm",
            "direct_write_blocked": True,
            "reply": payload,
            "dispatch": send_res,
        }

    # 1. 确定性快路径（零延迟直接回复）
    fast = _try_fastpath(db, principal, effective_text)
    if fast is not None:
        latency_ms = max(1, int((time.monotonic() - started) * 1000))
        reply_payload = {
            "msg_type": "text" if len(fast["text"]) <= 280 and not fast.get("card") else "textcard",
            "title": fast.get("title") or "小聚回复",
            "content": fast["text"],
            "description": fast["text"][:CARD_DESC_LIMIT],
            "url": fast.get("url"),
            "requires_confirmation": False,
            "direct_write_blocked": False,
        }
        send_res = dispatch_wecom_reply(wecom_userid, reply_payload)
        _finish_inbound(db, inbound_row, "done" if send_res["ok"] else "failed", send_res.get("error"))
        _safe_record_telemetry(
            db,
            task={
                "id": f"wecom_fp_{uuid.uuid4().hex[:16]}",
                "session_id": None,
                "model": "fastpath/rule",
                "source_mode": "business",
                "state": "succeeded",
                "metrics": {"latency_ms": latency_ms, "turns": 1, "tool_calls_count": 1},
                "operations": [fast.get("operation") or "wecom.fastpath"],
            },
            user_id=user.id,
            dept_name=dept_name,
            fastpath=True,
            fallback_used=False,
        )
        return {
            "ok": True,
            "status": "fastpath",
            "fastpath": True,
            "user_id": user.id,
            "message": fast["text"],
            "reply": reply_payload,
            "dispatch": send_res,
        }

    # 2. 复杂任务：接入小聚会话与异步执行闭环
    from app.services import xiaoju_service

    if not xiaoju_service.runtime_info().get("available"):
        answer, kb_url = _kb_quick_answer(db, principal, effective_text)
        fallback_text = "小聚模型执行核心当前未就绪，已为您自动切换知识库检索：\n" + answer
        reply_payload = {
            "msg_type": "textcard",
            "title": "知识库兜底回复",
            "description": fallback_text[:CARD_DESC_LIMIT],
            "content": fallback_text,
            "url": kb_url,
            "btntxt": "在知识库查看",
            "requires_confirmation": False,
            "direct_write_blocked": False,
        }
        send_res = dispatch_wecom_reply(wecom_userid, reply_payload)
        _finish_inbound(db, inbound_row, "done" if send_res["ok"] else "failed", send_res.get("error"))
        _safe_record_telemetry(
            db,
            task={
                "id": f"wecom_fb_{uuid.uuid4().hex[:16]}",
                "session_id": None,
                "model": "fallback/kb",
                "source_mode": "business",
                "state": "succeeded",
                "metrics": {"latency_ms": max(1, int((time.monotonic() - started) * 1000)), "turns": 1, "tool_calls_count": 1},
                "operations": ["kb.search"],
            },
            user_id=user.id,
            dept_name=dept_name,
            fastpath=False,
            fallback_used=True,
        )
        return {
            "ok": True,
            "status": "fallback",
            "fastpath": False,
            "fallback_used": True,
            "user_id": user.id,
            "message": fallback_text,
            "reply": reply_payload,
            "dispatch": send_res,
        }

    try:
        session_id = _ensure_wecom_session(db, user)
        task = xiaoju_service.create(
            effective_text,
            [],
            user.id,
            session_id=session_id,
            current_page="企业微信应用对话（所有写入确认须引导至工作台确认卡）",
        )
    except BizError as exc:
        busy = "还在执行" in exc.message
        tip = "您上一条小聚任务仍在办理中，完成后我会第一时间推送结果，请稍候再发新指令。" if busy else f"暂无法启动处理：{exc.message}"
        reply_payload = {"msg_type": "text", "title": "", "content": tip}
        send_res = dispatch_wecom_reply(wecom_userid, reply_payload)
        _finish_inbound(db, inbound_row, "failed", exc.message)
        return {
            "ok": False,
            "status": "busy" if busy else "failed",
            "message": tip,
            "reply": reply_payload,
            "dispatch": send_res,
        }

    if inbound_row is not None:
        inbound_row.task_id = task["id"]
        db.commit()

    ack_payload = {"msg_type": "text", "title": "", "content": "收到，小聚正在为您处理，完成后会立即回复。"}
    ack_res = dispatch_wecom_reply(wecom_userid, ack_payload)

    waiter_kwargs = {
        "inbound_id": inbound_row.id if inbound_row else None,
        "user_id": user.id,
        "dept_name": dept_name,
        "wecom_userid": wecom_userid,
        "task_id": task["id"],
        "session_id": session_id,
    }
    if wait_sync:
        final = _wait_and_push_result(**waiter_kwargs, poll_seconds=0.05)
        return {
            "ok": True,
            "status": "completed",
            "fastpath": False,
            "user_id": user.id,
            "session_id": session_id,
            "task_id": task["id"],
            "ack_dispatch": ack_res,
            "reply": final["card"],
            "dispatch": final["dispatch"],
        }

    start_async_waiter(**waiter_kwargs)
    return {
        "ok": True,
        "status": "queued",
        "fastpath": False,
        "user_id": user.id,
        "session_id": session_id,
        "task_id": task["id"],
        "ack_dispatch": ack_res,
    }


def maybe_handle_wecom_xiaoju_message(db: Session, msg: dict[str, Any]) -> dict[str, Any] | None:
    """单行接驳钩子：供主架构师在 app/api/wecom.py 或 wecom_inbox_service.py 中一键接入文本/语音小聚对话。

    返回 None 表示非文本/语音对话消息（如图片、文件、菜单点击），交回原企微收件逻辑继续处理。
    """
    if not isinstance(msg, dict) or msg.get("event"):
        return None
    msg_type = str(msg.get("msg_type") or "").lower()
    if msg_type not in {"text", "voice"}:
        return None
    return handle_wecom_agent_message(
        db,
        wecom_userid=str(msg.get("from_user") or ""),
        msg_type=msg_type,
        content=str(msg.get("content") or ""),
        media_id=str(msg.get("media_id") or ""),
        msg_id=str(msg.get("msg_id") or ""),
        recognition=str(msg.get("recognition") or msg.get("Recognition") or ""),
    )
