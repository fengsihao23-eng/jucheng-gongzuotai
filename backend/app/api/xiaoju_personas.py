"""小聚岗位角色预设、`/` 快捷模板与主动早报订阅 API（U15 / U17）。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.api.assistant import assistant_access
from app.core.audit import log_op
from app.core.db import get_db
from app.core.deps import Principal, client_ip, get_principal, require_section
from app.core.response import ok
from app.services import xiaoju_personas, xiaoju_proactive

NO_STORE = {"Cache-Control": "private, no-store"}

personas_router = APIRouter(
    prefix="/assistant/personas",
    tags=["小聚角色与模板"],
    dependencies=[Depends(assistant_access)],
)

proactive_router = APIRouter(
    prefix="/assistant/proactive",
    tags=["小聚主动早报"],
    dependencies=[Depends(assistant_access), Depends(require_section("workspace", "xiaoju_governance"))],
)


class TemplateCreateBody(BaseModel):
    command: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=200)
    prompt: str = Field(min_length=1, max_length=4000)
    category: str = Field(default="custom", max_length=32)
    scope: Literal["personal", "team"] = "personal"
    persona_id: str | None = Field(default=None, max_length=48)


@personas_router.get("")
def list_personas_and_templates(
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """返回按当前用户菜单智能排序的 10 个角色预设与可用 `/` 斜杠快捷指令模板。"""
    return ok(
        {
            "personas": xiaoju_personas.list_personas(db, p),
            "slash_templates": xiaoju_personas.list_templates(db, p),
        },
        headers=NO_STORE,
    )


@personas_router.post("/templates")
def create_slash_template(
    body: TemplateCreateBody,
    request: Request,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """新建个人模板；创建团队公共模板（scope == 'team'）需平台管理员权限。"""
    created = xiaoju_personas.create_template(
        db,
        p,
        command=body.command,
        title=body.title,
        description=body.description,
        prompt=body.prompt,
        category=body.category,
        scope=body.scope,
        persona_id=body.persona_id,
    )
    log_op(
        db,
        p.id,
        "xiaoju.template.create",
        "xiaoju_prompt_template",
        created["id"],
        after={"command": created["command"], "scope": created["scope"], "title": created["title"]},
        ip=client_ip(request),
    )
    db.commit()
    return ok(created, headers=NO_STORE)


@personas_router.delete("/templates/{template_id}")
def delete_slash_template(
    template_id: int,
    request: Request,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """本人删除个人模板，平台管理员删除团队公共模板。"""
    result = xiaoju_personas.delete_template(db, p, template_id)
    log_op(
        db,
        p.id,
        "xiaoju.template.delete",
        "xiaoju_prompt_template",
        template_id,
        before=result.get("before"),
        after={"deleted": True},
        ip=client_ip(request),
    )
    db.commit()
    return ok({"deleted": True, "id": template_id}, headers=NO_STORE)


class ProactiveSubscriptionBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    daily_brief_enabled: bool = False
    daily_brief_hour: int = Field(default=8, ge=0, le=23)
    daily_brief_time: str | None = Field(default=None, max_length=16)
    weekly_risk_enabled: bool = False
    weekly_risk_weekday: int = Field(
        default=1,
        ge=1,
        le=7,
        validation_alias=AliasChoices("weekly_risk_weekday", "weekly_risk_day"),
    )
    anomaly_alert_enabled: bool = False
    channel_workbench: bool | None = None
    channel_wecom: bool | None = None
    channels: list[str] | None = None

    def normalized_payload(self) -> dict:
        hour = self.daily_brief_hour
        if self.daily_brief_time and ":" in self.daily_brief_time:
            try:
                parsed_h = int(self.daily_brief_time.split(":", 1)[0])
                if 0 <= parsed_h <= 23:
                    hour = parsed_h
            except ValueError:
                pass
        if self.channel_workbench is not None or self.channel_wecom is not None:
            ch_wb = True if self.channel_workbench is None else bool(self.channel_workbench)
            ch_wc = False if self.channel_wecom is None else bool(self.channel_wecom)
        elif self.channels is not None:
            ch_set = {str(c).strip().lower() for c in self.channels}
            ch_wb = "workbench" in ch_set
            ch_wc = "wecom" in ch_set
        else:
            ch_wb, ch_wc = True, False
        return {
            "daily_brief_enabled": self.daily_brief_enabled,
            "daily_brief_hour": hour,
            "weekly_risk_enabled": self.weekly_risk_enabled,
            "weekly_risk_weekday": self.weekly_risk_weekday,
            "anomaly_alert_enabled": self.anomaly_alert_enabled,
            "channel_workbench": ch_wb,
            "channel_wecom": ch_wc,
        }


class ProactiveTriggerBody(BaseModel):
    kind: Literal["daily", "weekly"] = "daily"
    deliver: bool = False

    @field_validator("kind", mode="before")
    @classmethod
    def _normalize_kind(cls, v):
        mapping = {"daily_brief": "daily", "weekly_risk": "weekly"}
        return mapping.get(str(v or "").strip().lower(), v)


@proactive_router.get("/subscriptions")
def get_proactive_subscription(
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """查询本人主动早报与周度风险巡检订阅设置。"""
    return ok(xiaoju_proactive.get_subscription(db, p.id), headers=NO_STORE)


@proactive_router.put("/subscriptions")
def put_proactive_subscription(
    body: ProactiveSubscriptionBody,
    request: Request,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """更新本人主动早报与周度风险巡检订阅设置。"""
    before = xiaoju_proactive.get_subscription(db, p.id)
    updated = xiaoju_proactive.update_subscription(db, p.id, body.normalized_payload())
    log_op(
        db,
        p.id,
        "xiaoju.proactive.subscribe",
        "xiaoju_proactive_subscription",
        p.id,
        before={k: before[k] for k in ("daily_brief_enabled", "daily_brief_hour", "weekly_risk_enabled", "weekly_risk_weekday", "channel_workbench", "channel_wecom")},
        after={k: updated[k] for k in ("daily_brief_enabled", "daily_brief_hour", "weekly_risk_enabled", "weekly_risk_weekday", "channel_workbench", "channel_wecom")},
        ip=client_ip(request),
    )
    db.commit()
    return ok(updated, headers=NO_STORE)


@proactive_router.post("/trigger")
def trigger_proactive_preview(
    body: ProactiveTriggerBody,
    request: Request,
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """以当前账号权限手动只读试跑一次本人每日早报或周度风险巡检；可选发送一条试跑通知。"""
    if body.kind == "daily":
        report = xiaoju_proactive.generate_daily_brief(db, p)
    else:
        report = xiaoju_proactive.generate_weekly_risk_review(db, p)

    delivery = None
    if body.deliver:
        sub = xiaoju_proactive.get_subscription(db, p.id)
        use_wb = bool(sub["channel_workbench"]) or not bool(sub["channel_wecom"])
        use_wecom = bool(sub["channel_wecom"])
        delivery = xiaoju_proactive.deliver_report_to_user(
            db,
            p.user,
            report,
            channel_workbench=use_wb,
            channel_wecom=use_wecom,
            ref_id=f"manual:{body.kind}:{p.id}",
        )
        log_op(
            db,
            p.id,
            "xiaoju.proactive.trigger",
            "xiaoju_proactive",
            p.id,
            after={"kind": body.kind, "deliver": True, "delivery": delivery},
            ip=client_ip(request),
        )
        db.commit()

    return ok(
        {
            "report": report,
            "title": report.get("title", ""),
            "markdown": report.get("markdown", ""),
            "content": report.get("markdown", ""),
            "generated_at": report.get("generated_at"),
            "delivered": bool(body.deliver),
            "delivery": delivery,
        },
        headers=NO_STORE,
    )
