"""客服部工作模块领域模型（只新增，不改既有模型）。

- ``CsConsultRecord``：日常咨询记录表。一条咨询占一行，由同步服务从企业微信
  共享盘在线表格的「当年」工作表整体替换写入（只读，不写回企微）。
  C1 日常咨询记录页面与 C3 客服绩效页面共用这一张表，保证数字一致（PRD 2.3）。
- ``CsConsultSource``：数据来源与同步状态。咨询记录、校付通咨询各存一行，
  用 ``source_key`` 区分：在线表格/共享 Excel 链接、版本号、最近读取的工作表、
  同步时间与错误原因。
- ``CsXftConsult``：校付通咨询表。列与原型明细表 12 列一一对应；由同步服务从
  企业微信共享盘共享 Excel 文件（一年一个工作表）的「当年」工作表整体替换写入
  （只读，不写回企微）（PRD 4.2/5.4）。
- ``CsPerformanceMonthly``：客服绩效月度结果表。每月结束后由同步服务把
  上个月每位负责人的绩效结果保存固化，之后不再重算（PRD 4.3）。
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSON, TimestampMixin


class CsConsultRecord(TimestampMixin, Base):
    """一条日常咨询记录。``filled_at`` 为空表示填写时间无法识别，不计入按时间的统计。"""

    __tablename__ = "cs_consult_record"
    __table_args__ = (
        Index("ix_csr_year_filled", "year", "filled_at"),
        Index("ix_csr_owner", "owner_name"),
        Index("ix_csr_project", "project_name"),
        Index("ix_csr_resolved", "resolved"),
    )

    year: Mapped[int] = mapped_column(Integer, default=0)
    customer_name: Mapped[str] = mapped_column(String(100), default="")
    # 咨询来源原文（例如「企业微信-智威清阳校园电话卡」）
    source_text: Mapped[str] = mapped_column(String(200), default="")
    # 渠道 = 咨询来源第一个短横线前的文字；渠道构成图按它分组
    source_prefix: Mapped[str] = mapped_column(String(60), default="")
    project_name: Mapped[str] = mapped_column(String(100), default="")
    problem_type: Mapped[str] = mapped_column(String(60), default="")
    # 填写时间（东八区）；识别不出时为 None，原文保存在 filled_raw
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    filled_raw: Mapped[str] = mapped_column(String(40), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    owner_name: Mapped[str] = mapped_column(String(60), default="")
    progress: Mapped[str] = mapped_column(String(30), default="")
    # 进度情况等于「已解决」时为 True；其余（含空）均为 False
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    sheet_name: Mapped[str] = mapped_column(String(40), default="")
    source_row: Mapped[int] = mapped_column(Integer, default=0)


class CsConsultSource(TimestampMixin, Base):
    """数据来源与同步状态。咨询记录、校付通咨询各一行，用 ``source_key`` 区分。"""

    __tablename__ = "cs_consult_source"

    source_key: Mapped[str] = mapped_column(String(48), unique=True)
    # {url, docid, enabled}
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    revision: Mapped[str | None] = mapped_column(String(128))
    sheet_name: Mapped[str | None] = mapped_column(String(40))
    data_year: Mapped[int | None] = mapped_column(Integer)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class CsXftConsult(TimestampMixin, Base):
    """一条校付通咨询。业务时间列命名为 ``created_on``，与表的 ``created_at``（入库时间）区分。

    ``created_on`` 为空表示创建时间无法识别（原文存 ``created_raw``），不计入按时间的统计。
    """

    __tablename__ = "cs_xft_consult"
    __table_args__ = (
        Index("ix_cxft_year_created", "year", "created_on"),
        Index("ix_cxft_created", "created_on"),
        Index("ix_cxft_resolved", "resolved"),
    )

    # 记录所属年份（取同步的工作表年份）；同步按它整体替换当年数据
    year: Mapped[int] = mapped_column(Integer, default=0)
    complaint_type: Mapped[str] = mapped_column(String(40), default="")
    customer_account: Mapped[str] = mapped_column(String(64), default="")
    order_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    problem_type: Mapped[str] = mapped_column(String(60), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    contact: Mapped[str] = mapped_column(String(40), default="")
    complaint_count: Mapped[int] = mapped_column(Integer, default=0)
    escalated: Mapped[str] = mapped_column(String(10), default="")
    created_on: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 创建时间无法识别时保留的原文（例如「上周三」）
    created_raw: Mapped[str] = mapped_column(String(40), default="")
    handled_on: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    channel: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(30), default="")
    # 处理状态等于「已解决」时为 True；其余（含空）均为 False
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    sheet_name: Mapped[str] = mapped_column(String(40), default="")
    source_row: Mapped[int] = mapped_column(Integer, default=0)


class CsPerformanceMonthly(TimestampMixin, Base):
    """已固化的客服绩效月度结果：每个月每位负责人一行，保存后不再重算。"""

    __tablename__ = "cs_performance_monthly"
    __table_args__ = (
        UniqueConstraint("year", "month", "agent_name", name="uq_cs_perf_year_month_agent"),
        Index("ix_cs_perf_year_month", "year", "month"),
    )

    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    agent_name: Mapped[str] = mapped_column(String(60))
    dept_total: Mapped[int] = mapped_column(Integer, default=0)
    agent_count: Mapped[int] = mapped_column(Integer, default=0)
    dept_avg: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0"))
    handled: Mapped[int] = mapped_column(Integer, default=0)
    resolved: Mapped[int] = mapped_column(Integer, default=0)
    resolve_rate: Mapped[Decimal] = mapped_column(Numeric(10, 6), default=Decimal("0"))
    volume_score: Mapped[Decimal] = mapped_column(Numeric(6, 1), default=Decimal("0"))
    resolve_score: Mapped[Decimal] = mapped_column(Numeric(6, 1), default=Decimal("0"))
    score: Mapped[Decimal] = mapped_column(Numeric(6, 1), default=Decimal("0"))
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
