"""Give the project workspaces independent menu grants."""
import sqlalchemy as sa
from alembic import op

revision = "c9e261201f11"
down_revision = "b8e261201f10"
branch_labels = None
depends_on = None

NEW_MENUS = ("general_projects", "history_projects", "tender_projects")
ALL_PROJECTS = ("operations", "market", "projects", *NEW_MENUS)

metadata = sa.MetaData()
roles = sa.Table("sys_role", metadata, sa.Column("id", sa.BigInteger), sa.Column("permissions", sa.JSON))
users = sa.Table("sys_user", metadata, sa.Column("id", sa.BigInteger), sa.Column("all_project_access", sa.Boolean))
grants = sa.Table("sys_user_permission", metadata, sa.Column("user_id", sa.BigInteger), sa.Column("menus", sa.JSON))


def _update(transform_role, transform_grant):
    connection = op.get_bind()
    for role in connection.execute(sa.select(roles)).mappings():
        permissions = role["permissions"] or {}
        old = permissions.get("menus")
        if old is None:
            continue
        menus = transform_role(old)
        if menus != old:
            connection.execute(roles.update().where(roles.c.id == role["id"]).values(permissions={**permissions, "menus": menus}))
    query = sa.select(grants, users.c.all_project_access).join(users, users.c.id == grants.c.user_id)
    for row in connection.execute(query).mappings():
        old = row["menus"]
        menus = transform_grant(old, row["all_project_access"])
        if menus != old:
            connection.execute(grants.update().where(grants.c.user_id == row["user_id"]).values(menus=menus))


def upgrade():
    def expand(menus, all_projects=False):
        extra = ALL_PROJECTS if all_projects else NEW_MENUS if "projects" in menus else ()
        return list(dict.fromkeys([*menus, *extra]))

    _update(expand, expand)


def downgrade():
    def merge(menus, _all_projects=False):
        return [key for key in menus if key not in NEW_MENUS]

    _update(merge, merge)
