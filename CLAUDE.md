# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目：素问 suwen

家人健康管理 Web 应用，**仅本人及家人自用**（不对外提供服务）。定位为家庭健康管家：健康档案、体征记录、诊断分析、用药方案。产品决策、视觉规范、人格提示词全文见 `docs/设计.md`。


## 架构

单文件前端 + FastAPI 后端 + LLM 适配器 + 每成员独立 workspace：

```
frontend/index.html        单文件 SPA（无构建，手机优先）；菜单含 对话/记录/档案/人员
backend/app/main.py        FastAPI 入口：登录(HMAC cookie)/members CRUD/chat SSE/文件上传
backend/app/llm.py         LLM 适配器：DeepSeekAdapter(默认,OpenAI 兼容流式)/Mock/DshAdapter(占位)
backend/app/safety.py      红旗正则表 → SSE red_flag 事件 → 前端红卡
backend/app/workspace.py   每成员目录 workspace/members/<id>-<name>/：CLAUDE.md 人格 + 健康档案.md + 数据/上传等
backend/app/db.py          SQLite（members/messages/logs，WAL）
backend/app/config.py      .env 加载：SUWEN_PASSWORD / SUWEN_DEEPSEEK_KEY / SUWEN_LLM_ADAPTER
```

- 密码与 API key 在 `backend/.env`（.gitignore 已排除），不进 git、不写进代码。
- 对话流：POST /api/chat → SSE（event: red_flag/notice/delta/done），prompt 注入 [当前成员]+[健康档案]+[用户提问]。
- 档案基本信息通过 `save_basic_info` 正则整节替换 `健康档案.md` 的 `## 基本信息（已登记）`。

## 本地开发

```bash
cd backend
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
.venv/Scripts/python -m uvicorn app.main:app --port 8000
```

## 部署

腾讯云轻量服务器（IP 见私有部署文档，不入库），systemd 服务 `suwen`（gunicorn -w 1 -t 600 -b 0.0.0.0:37822，WorkingDirectory=/home/ubuntu/suwen/backend）。部署方式：tar 打包（exclude .venv/data/.env/workspace）→ scp → 解压到 ~/suwen → `sudo systemctl restart suwen`。服务器密码和 .env 内容见服务器 `~/suwen/backend/.env`，不要写入本仓库。

注意：SSH 连接会间歇性挂起（exit 255），重试或加 `-o ControlMaster=no -o ControlPath=none`。

## 已否决的方向（2026-12-23）

曾短暂决定用 dsh（DeepSeek Harness）官方 Web UI 为底座，用户看过实际 UI 后放弃，**最终架构维持自研 SPA + FastAPI**。dsh 源码当时构建在 `/tmp/dsh-preview`（临时目录，可能已清理）；机器上的 `~/.dsh` 是用户工作用 dsh 的数据，与本项目无关，不要动。llm.py 中的 DshAdapter 仅是占位。
