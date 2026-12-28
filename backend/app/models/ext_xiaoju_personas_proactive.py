"""小聚岗位角色模板与主动数字员工订阅表（U15 / U17）。"""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin


class XiaojuPromptTemplate(TimestampMixin, Base):
    """用户个人或团队公共 `/` 斜杠快捷指令模板。"""

    __tablename__ = "xiaoju_prompt_templates"

    command: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(200), default="", server_default="")
    prompt: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(32), default="custom", server_default="custom")
    scope: Mapped[str] = mapped_column(String(16), default="personal", server_default="personal", index=True)
    owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("sys_user.id", ondelete="CASCADE"), nullable=True, index=True
    )
    persona_id: Mapped[str | None] = mapped_column(String(48), nullable=True)

    __table_args__ = (
        CheckConstraint("scope IN ('personal', 'team')", name="ck_xiaoju_prompt_templates_scope"),
    )


class XiaojuProactiveSubscription(Base):
    """小聚主动数字员工订阅与防重复派发记录（按员工独立隔离）。"""

    __tablename__ = "xiaoju_proactive_subscriptions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("sys_user.id", ondelete="CASCADE"), unique=True, index=True
    )
    daily_brief_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    daily_brief_hour: Mapped[int] = mapped_column(Integer, default=8, server_default="8")
    weekly_risk_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    weekly_risk_weekday: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    anomaly_alert_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    channel_workbench: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    channel_wecom: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    last_daily_sent_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_weekly_sent_week: Mapped[str | None] = mapped_column(String(16), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("daily_brief_hour >= 0 AND daily_brief_hour <= 23", name="ck_xiaoju_proactive_daily_hour"),
        CheckConstraint("weekly_risk_weekday >= 1 AND weekly_risk_weekday <= 7", name="ck_xiaoju_proactive_weekly_day"),
    )
