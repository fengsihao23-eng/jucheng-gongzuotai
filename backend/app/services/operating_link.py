"""副站全项目报表使用主站的同一份账。只接受两站均明确授权的同一在职账号。"""
from dataclasses import replace
import time
from uuid import uuid4

from fastapi import Response
import httpx
import jwt
from sqlalchemy import select, text

from app.core.audit import log_op
from app.core.config import settings
from app.core.deletion import NO_STORE
from app.core.deps import build_principal
from app.core.operation_audit import bind_actor
from app.core.response import BizError, conflict, forbidden
from app.models import LogOperation, SysUser
from app.services import operating_access as access

URL = "https://juchengcc.com/api/v1/reports/profit/operating/linked"
AUDIENCE = "profit-statements"
ISSUER = "profit-secondary"
WRITES = {"entry", "reconcile", "upload", "restore"}
REQUIRED = {"template": "review", "upload": "review", "reconcile": "review",
            "entry": "management", "restore": "management"}


def uses_primary(p):
    return settings.scheduler_sync_only and access.all_statements(p)


def _secret():
    key = settings.profit_statement_key.get_secret_value()
    if len(key) < 32 or key in {settings.secret_key, settings.profit_feed_key.get_secret_value(),
                                settings.sports_after_sales_feed_key.get_secret_value()}:
        raise forbidden("经营报表跨站连接未配置")
    return key


def request(p, action, **payload):
    if not uses_primary(p) or not p.user.wecom_userid or p.is_admin:
        raise forbidden()
    now = int(time.time())
    message = jwt.encode({
        "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 45, "jti": uuid4().hex,
        "sub": p.user.wecom_userid, "sections": [s for s in access.SECTIONS if p.has_section("profit", s)],
        "action": action, "payload": payload,
    }, _secret(), algorithm="HS256")
    try:
        response = httpx.post(URL, content=message.encode(), headers={"Content-Type": "application/jwt"},
                              trust_env=False, follow_redirects=False, timeout=40)
        if response.status_code in {400, 403, 404, 409, 422}:
            err = response.json()
            raise BizError(response.status_code * 100 + 1, err.get("message") or "请检查两站的经营报表授权")
        response.raise_for_status()
        ctype = response.headers.get("content-type", "")
        headers = {**NO_STORE}
        if action == "template" and ctype.startswith("application/vnd.openxmlformats-"):
            headers["Content-Disposition"] = response.headers["content-disposition"]
        elif not ctype.startswith("application/json") or response.json().get("code") != 0:
            raise ValueError()
        return Response(response.content, headers=headers, media_type=ctype)
    except (httpx.HTTPError, ValueError, KeyError, AttributeError):
        # Never retry a write or fall back to a second writable copy.
        raise BizError(50301, "经营报表主站暂时不可用，请刷新核实结果后再操作") from None


def authorize(db, token):
    if settings.scheduler_sync_only or len(token) > 4 * 1024 * 1024:
        raise forbidden()
    try:
        claims = jwt.decode(token, _secret(), algorithms=["HS256"], audience=AUDIENCE, issuer=ISSUER,
            options={"require": ["iat", "exp", "jti", "sub", "sections", "action", "payload"]})
    except (jwt.PyJWTError, ValueError, TypeError):
        raise forbidden() from None
    if claims["exp"] - claims["iat"] > 45 or not claims["sub"]:
        raise forbidden()
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == claims["sub"], SysUser.is_deleted.is_(False),
                                          SysUser.status == 1, SysUser.workbench_enabled.is_(True)))
    if not user:
        raise forbidden()
    p = build_principal(user)
    sections = [s for s in access.SECTIONS if s in claims["sections"] and p.has_section("profit", s)]
    action = claims["action"]
    if (not access.all_statements(p) or not sections or p.is_admin or
            (action not in ("projects", "statement") and REQUIRED.get(action) not in sections)):
        raise forbidden("两站需要为同一账号授权全部项目经营报表")
    bind_actor(db, user)
    if claims["action"] in WRITES:
        # The replay guard commits in the same transaction as the adjustment.
        nonce = claims["jti"]
        db.execute(text("SELECT pg_advisory_xact_lock(261231, hashtext(:nonce))"), {"nonce": nonce})
        if db.scalar(select(LogOperation.id).where(LogOperation.action == "operating.link",
                                                  LogOperation.target_id == nonce)):
            raise conflict("此请求已处理，请刷新报表核对")
        log_op(db, user.id, "operating.link", "profit", nonce, after={"action": claims["action"]})
    return (replace(p, menus={"profit"}, buttons={access.ALL}, sections={"profit": sections}, data_scope="self"),
            claims["action"], claims["payload"])
