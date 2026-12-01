"""Keep access to the competitor ledger when splitting it from market intelligence."""
import sqlalchemy as sa
from alembic import op

revision = "b8e261201f10"
down_revision = "a7e261130f09"
branch_labels = None
depends_on = None

MENU = "competitor_projects"
EDITOR_BUTTONS = (f"{MENU}:write", f"{MENU}:feedback")
BUTTONS = (*EDITOR_BUTTONS, f"{MENU}:delete")
DEFAULT_READ_ROLES = {"ZB-01", "SC-01", "SC-02", "ADMIN-01"}

metadata = sa.MetaData()
roles = sa.Table("sys_role", metadata, sa.Column("id", sa.BigInteger), sa.Column("role_code", sa.String),
                 sa.Column("permissions", sa.JSON))
users = sa.Table("sys_user", metadata, sa.Column("id", sa.BigInteger), sa.Column("all_project_access", sa.Boolean))
grants = sa.Table("sys_user_permission", metadata, sa.Column("user_id", sa.BigInteger),
                  sa.Column("menus", sa.JSON), sa.Column("buttons", sa.JSON))


def _extend(current, values):
    return list(dict.fromkeys([*current, *values]))


def upgrade():
    connection = op.get_bind()
    for role in connection.execute(sa.select(roles)).mappings():
        permissions = role["permissions"] or {}
        menus = permissions.get("menus")
        visible = ({"projects", "intel"}.issubset(menus) if menus is not None
                   else role["role_code"] in DEFAULT_READ_ROLES)
        if not visible:
            continue
        new = dict(permissions)
        if menus is not None:
            new["menus"] = _extend(menus, [MENU])
        if "intel:write" in permissions.get("buttons", []):
            new["buttons"] = _extend(permissions["buttons"], EDITOR_BUTTONS)
        if new != permissions:
            connection.execute(roles.update().where(roles.c.id == role["id"]).values(permissions=new))
    query = sa.select(grants, users.c.all_project_access).join(users, users.c.id == grants.c.user_id)
    for grant in connection.execute(query).mappings():
        menus, buttons = grant["menus"], grant["buttons"]
        if "intel" not in menus or ("projects" not in menus and not grant["all_project_access"]):
            continue
        extra = EDITOR_BUTTONS if "intel:write" in buttons else ()
        connection.execute(grants.update().where(grants.c.user_id == grant["user_id"]).values(
            menus=_extend(menus, [MENU]), buttons=_extend(buttons, extra)))


def downgrade():
    connection = op.get_bind()
    for role in connection.execute(sa.select(roles)).mappings():
        permissions = role["permissions"] or {}
        new = {**permissions}
        if MENU in permissions.get("menus", []):
            new["menus"] = [key for key in permissions["menus"] if key != MENU]
        if any(key in BUTTONS for key in permissions.get("buttons", [])):
            new["buttons"] = [key for key in permissions["buttons"] if key not in BUTTONS]
        if new != permissions:
            connection.execute(roles.update().where(roles.c.id == role["id"]).values(permissions=new))
    for grant in connection.execute(sa.select(grants)).mappings():
        if MENU in grant["menus"] or any(key in BUTTONS for key in grant["buttons"]):
            connection.execute(grants.update().where(grants.c.user_id == grant["user_id"]).values(
                menus=[key for key in grant["menus"] if key != MENU],
                buttons=[key for key in grant["buttons"] if key not in BUTTONS]))
