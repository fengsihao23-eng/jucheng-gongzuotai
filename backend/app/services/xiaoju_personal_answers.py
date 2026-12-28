"""个人接入、基础问答与确认回执。只以当前账号的可见状态作答。"""
import re
from datetime import datetime

from app.core.response import BizError
from app.core.timeutil import TZ


def _workbuddy(p, tools, setup):
    if not p.has_menu("mcp"):
        return "当前账号未开通 WorkBuddy 接入。"
    tools.links.append({"label": "查看 WorkBuddy 接入", "path": "/workbuddy"})
    if setup:
        # A stored access token only proves that the account has a credential.
        # It does not prove that the employee's WorkBuddy client imported it.
        # Always perform the real server-side preparation/self-test for an
        # explicit “接好” request instead of returning a cached success.
        result = tools.execute("prepare_personal_workbuddy", {})
        return result.get("status", "waiting_input"), result.get("message") or "尚未取得 WorkBuddy 接入回执。"
    if p.user.access_token:
        return ("已生成当前账号的 WorkBuddy 个人连接配置，并保留在工作台接入页。"
                "服务器无法确认你的电脑是否已导入配置或仍在线，请在 WorkBuddy 的 MCP 面板查看连接状态。")
    return "当前账号尚未生成 WorkBuddy 个人配置，未检测到已接通的依据。"


def _message_interface_request(message, p, tools):
    """企业微信客户端窗口不能由云端服务唤起，给出可执行的准确反馈。"""
    if not re.search(r"(?:打开|进入|唤起|切换).{0,12}(?:企微|企业微信).{0,12}(?:消息|聊天|会话).{0,12}(?:界面|窗口|页面)?", message):
        return None
    from app.services import wecom_cli_service as cli
    info = cli.status(p.id)
    tools.links.append({"label": "企业微信个人连接", "path": "/workbuddy"})
    if not info.get("available"):
        return ("waiting_input", "当前账号没有可用的企业微信个人连接，且云端服务不能唤起你电脑上的企微窗口。"
                "请先在工作台绑定本人企业微信，或直接在企微搜索联系人后把聊天内容发给我。")
    return ("waiting_input", "已核实当前账号的企业微信个人连接，但云端服务不能直接打开你电脑上的企微消息窗口。"
            "请在企业微信搜索目标联系人进入会话。需要我代拟或发送消息时，请提供联系人和正文，我会先核对收件人并在发送前出确认单。")


def _personal(p, tools, identity=False):
    from app.services import wecom_cli_service as cli
    info = cli.status(p.id)
    if not info["available"] or not info.get("identity_verified"):
        if info.get("binding_state") == "unbound":
            return "waiting_input", "尚未绑定个人企业微信。请在小聚侧栏点「绑定我的企业微信」并由本人扫码。"
        return "waiting_input", info.get("message") or "尚未核验本人的企业微信连接，请重新扫码。"
    tools.links.append({"label": "查看个人同步情况", "path": "/account"})
    status = tools.business.execute("wecom_personal.sync_status", {})["data"]
    if not status.get("bound"):
        return "waiting_input", "还没有可用的个人企业微信绑定，请先在小聚侧栏完成本人扫码。"
    lines = [f"当前工作台账号为 **{p.user.name}**，已配置个人企业微信连接。"]
    if identity:
        lines.append("已核验授权人与当前工作台账号一致。无法仅凭已保存的授权判断手机端此刻登录的账号。")
    rows = status.get("counts") or []
    for row in rows:
        recent = row.get("last_result")
        if recent == "failed":
            description = "最近同步失败，无法确认当前数量"
        elif recent == "ok":
            description = f"上次同步成功，当前保存 {row['items']} 条"
        else:
            description = "尚无可核实的最近同步结果"
        lines.append(f"- {row['name']} · {description}")
    if status.get("last_attempt_at"):
        stamp = datetime.fromisoformat(status["last_attempt_at"]).astimezone(TZ)
        lines.append(f"最近尝试同步于 {stamp:%Y-%m-%d %H:%M}。")
    lines.append("文档、邮件、微盘等分别授权。连接已配置不能证明这些内容都能读取，也不能据此判定它们没有数据。")
    return "\n\n".join(lines)


def _document(message, p, tools):
    from app.services import wecom_cli_service as cli, xiaoju_office
    if re.fullmatch(r"(?:请|帮我)?(?:在)?(?:企业微信|企微)(?:里|中)?(?:创建|新建)(?:一个|一份)?空(?:白)?的?word文档", message):
        filename = xiaoju_office.publish(p.id, tools.session_id, "", "docx", "", [], blank=True)
        tools.documents.append(filename)
        return ("partial", "已生成一份空白 Word 文件，可在当前对话预览或下载。"
                "用企微客户端上传这份文件后才会出现在企业微信中。当前未向企微上传。")
    if re.fullmatch(r"(?:请|帮我)?(?:在企业微信|在企微)?(?:新建|创建)(?:一个|一份)?智能文档", message):
        if not cli.status(p.id)["available"]:
            return "waiting_input", "请先绑定本人的企业微信连接，当前没有创建文档。"
        try:
            result = tools.business.execute("wecom_cli.smartpage.create", {"body": {"name": "未命名文档"}})
        except BizError:
            return "waiting_input", "未能核实个人智能文档的创建权限。请先在企微核对个人连接和文档授权。"
        if result.get("requires_confirmation"):
            return "awaiting_confirmation", "待你确认后创建智能文档。"
        return "waiting_input", "未取得可核对的创建单，请核实文档权限。"
    return None


def _message_request(message, p, tools):
    """企微发信先核实收件人。搜索失败、重名或返回不完整时不猜测会话编号。"""
    from app.services import wecom_cli_service as cli
    match = re.fullmatch(r"(?:请|帮我|请帮我)?(?:在|用|通过)?(?:企业微信|企微)\s*(?:向|给)\s*"
                         r"([^，,：:\n]{1,50}?)\s*发(?:送)?(?:一?[条个])?(?:消息|信息)[：:]\s*(.+)",
                         message.strip())
    if not match:
        return None
    name, content = (value.strip() for value in match.groups())
    if not name or not content:
        return "waiting_input", "请核对收件人和消息正文，尚未发送。"
    if not cli.status(p.id)["available"]:
        return "waiting_input", "请先核对本人的企业微信连接，尚未发送消息。"
    try:
        from app.services.xiaoju_business import read_result
        lookup = tools.business.execute("wecom_cli.contact.users.search",
                                        {"body": {"keywords": [name], "search_mode": "list"}})
        if lookup.get("data_truncated"):
            lookup = read_result(lookup["result_id"], p.id, full=True)
        data = lookup.get("data") or {}
        rows = data.get("users") or data.get("user_list") or []
        matches = [u for u in rows if isinstance(u, dict) and u.get("name") == name and u.get("userid")]
        if (not lookup.get("ok") or data.get("errcode", 0) or data.get("has_more")
                or data.get("truncated") or len(matches) != 1):
            return "waiting_input", "当前企微通讯录未能唯一核实收件人。请核对联系人及可见范围，尚未发送消息。"
        result = tools.business.execute("wecom_cli.message.send", {"body": {
            "chat_id": matches[0]["userid"], "msg_type": "text", "text": {"content": content}}})
        if result.get("requires_confirmation"):
            return "awaiting_confirmation", "请核对收件人和正文，确认前不会发送。"
    except BizError:
        pass
    return ("waiting_input", "当前无法核实企业微信通讯录和发信权限。请核对个人连接中的联系人授权，"
            "或在企微确认目标会话。没有发送消息。")


def answer(message, history, p, account, tools):
    from app.services import xiaoju_access
    text = re.sub(r"[\s。！!？?，,]+", "", message).lower()
    users = [r["content"] for r in history or () if r["role"] == "user"]
    last = " ".join(users[-3:]).lower()
    if text in ("你好", "您好", "hi", "hello", "嗨", "小聚你好", "你好小聚"):
        return "你好，我是小聚。告诉我需要核对的项目、时间或任务，我会按你的权限查找，变更前先请你确认。"
    if text in ("你能干嘛", "你能做什么", "小聚能替我办哪些事", "你能帮我做什么", "我能做什么", "有什么功能"):
        return ("我可以核对已授权的业务记录、整理文件和汇报。需要提交的业务变更会先生成确认卡。\n\n"
                + xiaoju_access.account_answer(account))
    if re.fullmatch(r"(?:请|帮我|请帮我)?(?:写|制作|起草|生成)(?:一份|一个)?(?:投标文件|标书)", text):
        if not p.has_menu("tender"):
            return "当前账号没有标书助手的查看权限。可根据你有权提供的材料协助起草。"
        tools.links.append({"label": "查看标书资料", "path": "/tender"})
        return ("waiting_input", "请指定投标项目或上传招标文件。我会先核对资格条款和评分标准，再按商务响应、技术方案、"
                "实施与服务、报价和附件起草。尚未选择项目、创建投标文件或作出合规结论。")
    if ("workbuddy" in text and re.search(r"本地|正在运行|运行中", text)
            and re.search(r"任务|同步|接入", text)):
        return ("waiting_input", "当前版本可以生成并自检 WorkBuddy 的 MCP 连接配置，但没有读取员工电脑上正在运行任务的接口。"
                "本服务器也未连接你的本机执行环境，因此未标记任何任务已同步。请在 WorkBuddy 导出任务清单后上传，或先在客户端导入工作台配置。")
    interface_reply = _message_interface_request(message, p, tools)
    if interface_reply is not None:
        return interface_reply
    if re.fullmatch(r"(?:请)?(?:直接)?(?:帮我)?(?:直接)?(?:接入|接好|连接|配置)workbuddy", text):
        return _workbuddy(p, tools, True)
    if "workbuddy" in last and text in {"连上了吗", "接好了吗", "配置好了吗", "接通了吗"}:
        return _workbuddy(p, tools, False)
    if text in {"绑定我的企业微信", "绑定个人企业微信", "帮我绑定企业微信", "我要绑定企业微信",
                "你能读到我企业微信的哪些东西", "我的企业微信绑定了吗", "我的企业微信能读什么",
                "现在绑定的企业微信是谁的", "企业微信绑定的是谁", "我授权了哪些企业微信功能"} or (
            ("企业微信" in last or "企微" in last) and text in {"", "开好了", "可以了吗", "连上了吗", "绑定了吗", "好了吗"}):
        return _personal(p, tools, identity="谁" in text)
    if not text and message.strip():
        return "waiting_input", "你想继续核对哪一项？可以直接写项目名、时间或想查看的业务。"
    if "本机文件参数" in text and ("如何解决" in text or "怎么办" in text):
        return ("企微接口若要求本机文件路径，请先在当前对话用「选择文件」上传本人有权使用的文件。"
                "小聚可以预览、核对或生成可下载的办公文件。需要本机路径的企微接口当前不支持直接传入，"
                "可以在企业微信客户端手动上传。只需要在线空白页时，可以请求创建智能文档。")
    return _message_request(message, p, tools) or _document(text, p, tools)


def confirmation_followup(message, previous):
    """旧客户端可能把确认后的跟进请求作为新轮次发送。文字本身永远不是确认。"""
    if not re.fullmatch(r"我已在界面确认执行单[，,].*核对.*回执.*不要重复提交[。.]?", message.strip()):
        return None
    actions = (previous or {}).get("business_actions") or []
    if actions and actions[-1].get("state") == "executed" and actions[-1].get("result_id"):
        action = actions[-1]
        receipt = next((r for r in previous.get("business_results", []) if r.get("result_id") == action["result_id"]
                        and r.get("ok")), None)
        if receipt:
            if action.get("next_action"):
                return None
            return f"已核对「{action['title']}」的成功回执，没有其他已指定的步骤，未重复提交。"
    return "waiting_input", "尚未核实对应的成功回执。请在原对话核对确认卡和执行状态，未重复提交。"
