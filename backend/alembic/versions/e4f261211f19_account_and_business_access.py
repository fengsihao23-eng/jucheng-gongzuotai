"""Open existing staff accounts with starter menus and grant full business visibility."""

import sqlalchemy as sa
from alembic import op

revision = "e4f261211f19"
down_revision = "a5ffa2e369d7"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sys_user", sa.Column("all_business_access", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("""
        CREATE TEMPORARY TABLE workbench_starter_accounts ON COMMIT DROP AS
        SELECT id FROM sys_user
        WHERE status = 1 AND NOT is_deleted AND NOT workbench_enabled
          AND NOT (COALESCE(preferences, '{}'::jsonb) ?| ARRAY['verified_account_link', 'archived_demo_userid'])
    """)
    op.execute("""
        INSERT INTO sys_role (role_code, name, dept_code, permissions)
        VALUES ('WB-STARTER', '工作台基础使用', '*', '{}'::jsonb)
        ON CONFLICT (role_code) DO NOTHING
    """)
    op.execute("DELETE FROM sys_user_permission WHERE user_id IN (SELECT id FROM workbench_starter_accounts)")
    op.execute("DELETE FROM sys_user_role WHERE user_id IN (SELECT id FROM workbench_starter_accounts)")
    op.execute("""
        INSERT INTO sys_user_role (user_id, role_id)
        SELECT account.id, role.id
        FROM workbench_starter_accounts AS account
        JOIN sys_role AS role ON role.role_code = 'WB-STARTER'
    """)
    op.execute("""
        UPDATE sys_user SET workbench_enabled = TRUE, all_project_access = FALSE
        WHERE id IN (SELECT id FROM workbench_starter_accounts)
    """)
    op.execute("""
        UPDATE sys_user SET all_business_access = TRUE
        WHERE status = 1 AND NOT is_deleted
          AND wecom_userid IN ('SZGLY', 'FengSiHao', 'ken')
    """)


def downgrade():
    op.drop_column("sys_user", "all_business_access")
