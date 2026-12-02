# 聚成数智工作台 · 开发仓库

本仓库以腾讯云广州工作台的运行版本 `a7d2c7bf084cf93f21e804a0dcc050ca8a55bee3` 为基准，包含前端、后端、数据库迁移、测试和演示配置。

## 启动开发环境

使用 Python 3.13、Node.js 22 和 PostgreSQL 17。每位开发者使用自己的数据库和工作目录。

在开发机或个人远程开发环境里，先创建开发数据库并启动 API。

```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
createdb jucheng_dev
.venv/bin/python -m scripts.seed
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8100 --reload
```

示例配置使用模拟数据，并停用定时任务。开发者可在 `backend/.env` 配自己的数据库连接。种子脚本会重建该配置指定的开发库，并生成演示文件。登录页可选择演示账号。

另开一个终端，从仓库根目录启动前端。

```sh
cd frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5180 --strictPort
```

浏览器访问 `http://127.0.0.1:5180`。使用 VS Code Remote – SSH 时，从「端口」面板转发远程端口 `5180`。

## 提交改动

从 `main` 建功能分支并提 PR。在广州开发环境验收后，由管理员将通过验收的业务改动合入生产仓库并发布。
