"""企业微信个人连接与个人数据同步接口。

与公司级通讯录分开：这里的每个接口都只作用于当前登录账号，
个人数据按账号隔离，管理员也无法通过接口读取他人内容。
"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.db import get_db
from app.core.deps import Principal, client_ip, get_principal
from app.core.response import ok

router = APIRouter(prefix="/wecom-personal", tags=["企业微信个人数据"])


@router.post("/bind")
def bind_start(request: Request, replace: bool = False, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """为当前账号起一次官方 CLI 扫码会话，返回二维码有效期与状态查询标识。"""
    from app.services import wecom_cli_bind as bind
    from app.services.wecom_cli_service import account_stamp
    result = bind.start(p.id, replace=replace, account_stamp=account_stamp(p.user))
    log_op(db, p.id, "wecom_cli.bind_start", "integration", "wecom-cli", after={"state": result["state"], "replace": replace},
           ip=client_ip(request))
    db.commit()
    return ok(result, headers={"Cache-Control": "private, no-store"})


@router.get("/bind/{session_id}")
def bind_status(session_id: str, p: Principal = Depends(get_principal)):
    from app.services import wecom_cli_bind as bind
    return ok(bind.status(p.id, session_id), headers={"Cache-Control": "private, no-store"})


@router.get("/bind/{session_id}/qr")
def bind_qr(session_id: str, p: Principal = Depends(get_principal)):
    from fastapi.responses import Response
    from app.services import wecom_cli_bind as bind
    return Response(bind.qr_bytes(p.id, session_id), media_type="image/png",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.delete("/bind/{session_id}")
def bind_cancel(session_id: str, p: Principal = Depends(get_principal)):
    from app.services import wecom_cli_bind as bind
    return ok(bind.cancel(p.id, session_id))


@router.delete("/binding")
def unbind(request: Request, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """解除本人绑定，只清理该账号自己的凭证目录。"""
    from app.services import wecom_cli_bind as bind
    result = bind.unbind(p.id)
    log_op(db, p.id, "wecom_cli.unbind", "integration", "wecom-cli", ip=client_ip(request))
    db.commit()
    return ok(result)


@router.get("/sync")
def sync_status(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from app.services import wecom_sync_service
    return ok(wecom_sync_service.status(db, p.id), headers={"Cache-Control": "private, no-store"})


@router.post("/sync/run")
def sync_run(request: Request, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """立即同步当前账号的待办和日程，返回本次完成情况。"""
    from app.services import wecom_sync_service
    result = wecom_sync_service.sync_user(db, p.id)
    log_op(db, p.id, "wecom.sync", "integration", "wecom-cli",
           after={key: value for key, value in result.items() if isinstance(value, dict)}, ip=client_ip(request))
    db.commit()
    return ok({**result, "outcome": wecom_sync_service.sync_outcome(result)})


@router.get("/sync/items")
def sync_items(service: str = "", limit: int = 50, p: Principal = Depends(get_principal),
               db: Session = Depends(get_db)):
    """只返回当前账号自己的数据；管理员也不能通过此接口读取他人内容。"""
    from app.services import wecom_sync_service
    return ok({"items": wecom_sync_service.items(db, p.id, service, limit),
               "status": wecom_sync_service.status(db, p.id)}, headers={"Cache-Control": "private, no-store"})
