"""小聚全方位升级数据表：个人记忆、Wiki链接缓存、岗位模板、主动订阅、SHA-256审计链与AI治理遥测。"""
import sqlalchemy as sa
from alembic import op

revision = "c8f926122530"
down_revision = "bc8c26122530"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "xiaoju_user_memories",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("mem_key", sa.String(length=80), nullable=False),
        sa.Column("category", sa.String(length=32), server_default="preference", nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("pinned", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("source", sa.String(length=32), server_default="manual", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["sys_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "mem_key", name="uq_xiaoju_user_memories_user_key"),
    )
    op.create_index("ix_xiaoju_user_memories_user_id", "xiaoju_user_memories", ["user_id"])
    op.create_index(
        "ix_xiaoju_user_memories_user_pinned_updated",
        "xiaoju_user_memories",
        ["user_id", "pinned", "updated_at"],
    )

    op.create_table(
        "kb_wiki_link_cache",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("doc_id", sa.BigInteger(), nullable=False),
        sa.Column("target_title", sa.String(length=200), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["doc_id"], ["kb_document.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("doc_id", "target_title", name="uq_kb_wiki_link_cache_doc_target"),
    )
    op.create_index("ix_kb_wiki_link_cache_doc_id", "kb_wiki_link_cache", ["doc_id"])
    op.create_index("ix_kb_wiki_link_cache_target", "kb_wiki_link_cache", ["target_title"])

    op.create_table(
        "xiaoju_prompt_templates",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("command", sa.String(length=40), nullable=False),
        sa.Column("title", sa.String(length=80), nullable=False),
        sa.Column("description", sa.String(length=200), server_default="", nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=32), server_default="custom", nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="personal", nullable=False),
        sa.Column("owner_user_id", sa.BigInteger(), nullable=True),
        sa.Column("persona_id", sa.String(length=48), nullable=True),
        sa.CheckConstraint("scope IN ('personal', 'team')", name="ck_xiaoju_prompt_templates_scope"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["sys_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_xiaoju_prompt_templates_command", "xiaoju_prompt_templates", ["command"])
    op.create_index("ix_xiaoju_prompt_templates_scope", "xiaoju_prompt_templates", ["scope"])
    op.create_index("ix_xiaoju_prompt_templates_owner_user_id", "xiaoju_prompt_templates", ["owner_user_id"])

    op.create_table(
        "xiaoju_proactive_subscriptions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("daily_brief_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("daily_brief_hour", sa.Integer(), server_default="8", nullable=False),
        sa.Column("weekly_risk_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("weekly_risk_weekday", sa.Integer(), server_default="1", nullable=False),
        sa.Column("anomaly_alert_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("channel_workbench", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("channel_wecom", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("last_daily_sent_date", sa.String(length=16), nullable=True),
        sa.Column("last_weekly_sent_week", sa.String(length=16), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.CheckConstraint("daily_brief_hour >= 0 AND daily_brief_hour <= 23", name="ck_xiaoju_proactive_daily_hour"),
        sa.CheckConstraint("weekly_risk_weekday >= 1 AND weekly_risk_weekday <= 7", name="ck_xiaoju_proactive_weekly_day"),
        sa.ForeignKeyConstraint(["user_id"], ["sys_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_index("ix_xiaoju_proactive_subscriptions_user_id", "xiaoju_proactive_subscriptions", ["user_id"])

    op.create_table(
        "audit_hash_chain",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("log_operation_id", sa.BigInteger(), nullable=True),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("target_type", sa.String(length=64), nullable=True),
        sa.Column("target_id", sa.String(length=128), nullable=True),
        sa.Column("payload_digest", sa.String(length=64), nullable=False),
        sa.Column("prev_hash", sa.String(length=64), nullable=False),
        sa.Column("entry_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("seq"),
        sa.UniqueConstraint("entry_hash"),
    )
    op.create_index("ix_audit_hash_chain_seq", "audit_hash_chain", ["seq"], unique=True)
    op.create_index("ix_audit_hash_chain_log_operation_id", "audit_hash_chain", ["log_operation_id"])
    op.create_index("ix_audit_hash_chain_created_at", "audit_hash_chain", ["created_at"])

    op.create_table(
        "xiaoju_telemetry_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("dept_name", sa.String(length=64), nullable=True),
        sa.Column("model", sa.String(length=80), nullable=True),
        sa.Column("mode", sa.String(length=24), nullable=False, server_default="business"),
        sa.Column("persona_id", sa.String(length=48), nullable=True),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("fastpath", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("fallback_used", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("latency_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("turns", sa.Integer(), server_default="0", nullable=False),
        sa.Column("tool_calls_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("operations_json", sa.Text(), server_default="[]", nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("est_cost_cny", sa.Float(), server_default="0", nullable=False),
        sa.Column("confirm_outcome", sa.String(length=24), nullable=True),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_xiaoju_telemetry_events_task_id", "xiaoju_telemetry_events", ["task_id"])
    op.create_index("ix_xiaoju_telemetry_events_user_id", "xiaoju_telemetry_events", ["user_id"])
    op.create_index("ix_xiaoju_telemetry_events_created_at", "xiaoju_telemetry_events", ["created_at"])


def downgrade():
    op.drop_table("xiaoju_telemetry_events")
    op.drop_table("audit_hash_chain")
    op.drop_table("xiaoju_proactive_subscriptions")
    op.drop_table("xiaoju_prompt_templates")
    op.drop_table("kb_wiki_link_cache")
    op.drop_table("xiaoju_user_memories")
