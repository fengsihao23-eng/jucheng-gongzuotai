"""补足菜单与按钮没有表达的授权变化。仅返回摘要，不暴露项目或工具清单。"""
import hashlib
import json

from sqlalchemy import and_, select

from app.models import McpTool, OpsMember, OpsMemberView, OpsProject, OpsProjectFeatures


def grant_revision(db, p):
    from app.api.mcp_config import _can_call
    tools = sorted(t.tool_code for t in db.scalars(select(McpTool)) if _can_call(p, t))
    identity = [sorted(p.role_codes), p.dept_code, p.user.department_id, p.can_view_all_business,
                p.user.permission_override is not None, tools, project_memberships(db, p)]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def project_memberships(db, p):
    """只取本账号关联的范围字段，权限轮询不按项目逐个加载 ORM 对象。"""
    from app.services.operations_service import visible_projects
    from app.services.project_service import team_filter
    from app.models import BizProject
    projects = select(BizProject.id, BizProject.is_key, BizProject.in_general_workspace, BizProject.owner_id == p.id).where(
        BizProject.is_deleted.is_(False), team_filter(p.id)).order_by(BizProject.id)
    result = {"team": [tuple(row) for row in db.execute(projects)]}
    if p.has_menu("operations"):
        ops = (visible_projects(p).with_only_columns(OpsProject.id, OpsProject.owner_id == p.id, OpsMember.role,
                    OpsMemberView.revision, OpsProjectFeatures.revision)
               .select_from(OpsProject)
               .outerjoin(OpsMember, and_(OpsMember.project_id == OpsProject.id, OpsMember.user_id == p.id))
               .outerjoin(OpsMemberView, and_(OpsMemberView.project_id == OpsProject.id, OpsMemberView.user_id == p.id))
               .outerjoin(OpsProjectFeatures, OpsProjectFeatures.project_id == OpsProject.id)
               .order_by(OpsProject.id))
        result["operations"] = [tuple(row) for row in db.execute(ops)]
    return result
