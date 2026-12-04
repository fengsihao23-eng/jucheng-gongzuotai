"""欠款维护领域模型（只新增，不改既有模型）。

- ``ArrearsLedger``：欠费明细台账行。A/B/C/D 三卡与列表的唯一数据来源，
  由「微盘目录最新一期 Excel 的『全量』sheet」整份覆盖生成（只读快照）。
  ``values`` 保存改动前欠费维护列表那 17 列的原始值，按列 key 存储。
- ``ArrearsLedgerSource``：欠费概况数据源目录配置、目录内期次清单与刷新状态。
  与催收任务绑定的 ``ContractWorkbook`` 完全独立，互不读写。
- ``ArrearsTask``：催收任务，电信/移动共用一套集合，仅靠 ``operator`` 标记过滤。
- 不新建催收快照表；E/G/F 的只读快照复用既有 ``ContractWorkbook.sheets``。
"""
from decimal import Decimal

from sqlalchemy import BigInteger, Boolean, Index, Integer, Numeric, String, Text  # noqa: F401
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSON, TimestampMixin  # noqa: F401


class ArrearsLedger(TimestampMixin, Base):
    """一条欠费明细。金额 BA 列「应补缴金额」使用 Decimal，统一响应序列化为字符串。"""

    __tablename__ = "arrears_ledger"
    __table_args__ = (
        Index("ix_al_op_region_group", "operator", "region", "group_name"),
    )

    operator: Mapped[str] = mapped_column(String(16), index=True, default="telecom")
    school: Mapped[str] = mapped_column(String(200), index=True, default="")
    region: Mapped[str] = mapped_column(String(80), index=True, default="")
    group_name: Mapped[str] = mapped_column(String(80), index=True, default="")
    project_or_contract: Mapped[str] = mapped_column(String(200), default="")
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    bill_period: Mapped[str] = mapped_column(String(32), default="")
    overdue_days: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(40), index=True, default="")
    # 改动前欠费维护列表 17 列的原始值（只读投影，键见 arrears_ledger.LEDGER_COLUMNS）
    values: Mapped[dict] = mapped_column(JSON, default=dict)
    # 来源期次（文件名中的 YYMMDD，便于追溯当前快照来自哪一期）
    source_period: Mapped[str] = mapped_column(String(32), default="", index=True)


class ArrearsLedgerSource(TimestampMixin, Base):
    """欠费概况数据源：企微微盘「目录」+ 目录内期次清单 + 刷新状态。

    目录每一期上传一个新的 Excel，本表记录已发现的期次并始终以最新一期为准。
    系统侧只读，不写回企微；刷新仅由每天 08:30 定时任务或手动触发。
    """

    __tablename__ = "arrears_ledger_source"

    source_key: Mapped[str] = mapped_column(String(48), unique=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    revision: Mapped[str | None] = mapped_column(String(128))
    active_file_id: Mapped[str | None] = mapped_column(String(200))
    active_period: Mapped[str | None] = mapped_column(String(32))
    active_file_name: Mapped[str | None] = mapped_column(String(300))
    files: Mapped[list] = mapped_column(JSON, default=list)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    checked_at: Mapped[str | None] = mapped_column(String(40))
    synced_at: Mapped[str | None] = mapped_column(String(40))
    last_error: Mapped[str | None] = mapped_column(Text)


class ArrearsTask(TimestampMixin, Base):
    """催收任务。``subtitle`` 为用户自定义文本，无任何业务含义。"""

    __tablename__ = "arrears_task"
    __table_args__ = (
        Index("ix_at_op_deleted", "operator", "is_deleted"),
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    subtitle: Mapped[str] = mapped_column(String(200), default="")
    operator: Mapped[str] = mapped_column(String(16), index=True, default="telecom")
    source_url: Mapped[str] = mapped_column(String(500), nullable=False)
    source_key: Mapped[str] = mapped_column(String(48), index=True, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
