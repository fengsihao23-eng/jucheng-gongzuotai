"""Expose team feedback and existing workbench modules as independent grants."""

from alembic import op

revision = "f3e261209f18"
down_revision = "f2d261208f17"
branch_labels = None
depends_on = None

# Keep every historic menu/button. The new menu grants mirror the routes
# available before the split. All eligible project users start with feedback.
MENU_EXTENSION = """
COALESCE((
    SELECT jsonb_agg(entry.key ORDER BY entry.ord)
    FROM (VALUES
        ('collections', 1, old_menus ? 'contracts' OR old_menus ? 'receivables'),
        ('approvals', 2, old_menus ? 'contracts')
    ) AS entry(key, ord, available)
    WHERE entry.available AND NOT old_menus ? entry.key
), '[]'::jsonb)
"""
FEEDBACK_EXTENSION = """
CASE WHEN old_buttons ? 'operations:feedback' OR old_buttons ? '*' THEN '[]'::jsonb
     ELSE '["operations:feedback"]'::jsonb END
"""
NEW_MENUS = "ARRAY['collections', 'approvals']"


def upgrade():
    op.execute(f"""
        UPDATE sys_user_permission
        SET menus = menus || (
                SELECT {MENU_EXTENSION} FROM (SELECT menus AS old_menus) AS existing
            ),
            buttons = buttons || (
                SELECT {FEEDBACK_EXTENSION} FROM (SELECT buttons AS old_buttons) AS existing
            )
    """)
    op.execute(f"""
        UPDATE sys_role
        SET permissions = permissions ||
            CASE WHEN permissions ? 'menus' THEN jsonb_build_object(
                'menus', (permissions -> 'menus') || (
                    SELECT {MENU_EXTENSION} FROM (SELECT permissions -> 'menus' AS old_menus) AS existing
                )
            ) ELSE '{{}}'::jsonb END ||
            CASE WHEN permissions ? 'buttons' THEN jsonb_build_object(
                'buttons', (permissions -> 'buttons') || (
                    SELECT {FEEDBACK_EXTENSION} FROM (SELECT permissions -> 'buttons' AS old_buttons) AS existing
                )
            ) ELSE '{{}}'::jsonb END
        WHERE permissions ?| ARRAY['menus', 'buttons']
    """)


def downgrade():
    op.execute(f"""
        UPDATE sys_user_permission
        SET menus = menus - {NEW_MENUS}, buttons = buttons - 'operations:feedback'
    """)
    op.execute(f"""
        UPDATE sys_role
        SET permissions = permissions ||
            CASE WHEN permissions ? 'menus' THEN jsonb_build_object(
                'menus', (permissions -> 'menus') - {NEW_MENUS}
            ) ELSE '{{}}'::jsonb END ||
            CASE WHEN permissions ? 'buttons' THEN jsonb_build_object(
                'buttons', (permissions -> 'buttons') - 'operations:feedback'
            ) ELSE '{{}}'::jsonb END
        WHERE permissions ?| ARRAY['menus', 'buttons']
    """)
