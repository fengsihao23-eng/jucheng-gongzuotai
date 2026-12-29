# Anarlog 本地 MCP 与小聚

小聚通过 Anarlog 官方 CLI 的 JSON 接口读取本机会议数据。后端不会直接读取 SQLite，也不会把会议音频上传到工作台。

## 工作边界

- 只在本机开发实例启用 `ASSISTANT_HOST_ACCESS=true` 时访问本地 Anarlog。
- 生产服务器保持 `ASSISTANT_HOST_ACCESS=false`，不能读取员工电脑上的会议库。
- CLI 路径可由 `ANARLOG_BIN` 指定，否则依次查找 `anarlog`、`anarlog-cli`、`~/.local/bin/anarlog` 和 `~/.cargo/bin/anarlog`。
- 小聚先用 `anarlog_status` 检查 CLI 与本地数据库，再用 `anarlog_list_meetings` 获取真实 `meeting_id`。
- 转写必须分页读取。没有匹配会议时，小聚明确说明本机没有匹配，不猜测会议标题或 ID。
- `anarlog_propose_summary` 只暂存本地摘要提案，不直接应用。用户需要在 Anarlog 桌面端审核并应用或拒绝。

## 本机配置

1. 在 Anarlog 桌面端安装 CLI & MCP，确保 `anarlog --json doctor` 可以运行。
2. 启动本机小聚服务，并在 `backend/.env` 设置

```dotenv
ASSISTANT_HOST_ACCESS=true
ASSISTANT_HOST_HOME=/Users/你的账号
ANARLOG_BIN=/Users/你的账号/.local/bin/anarlog
```

3. 在小聚中使用以下自然语言

- “检查我的 Anarlog 本地连接”
- “找最近关于客户项目的会议”
- “读取这场会议的摘要和行动项”
- “继续读取这场会议的转写”
- “把这场会议摘要改成以下版本，先暂存提案，不要应用”

## 数据来源标注

小聚回答时应标明“来源：本机 Anarlog”。本地结果不能代表 Anarlog Cloud 已同步，空结果也不能说明其他设备没有会议。

## 生产部署

不要把 `ASSISTANT_HOST_ACCESS` 打开到正式服务器来读取员工个人电脑。正式环境若要远程会议数据，应另行评估 Anarlog Cloud API 的用户授权、Pro 条件、数据留存和合规范围。
