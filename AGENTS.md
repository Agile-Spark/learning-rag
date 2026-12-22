# AGENTS.md

learning-rag：RAG 学习工作区（Python 后端 + React 前端）。详细说明见各目录 README，这里只写容易踩坑的事。

## 结构

- `backend/`：**后端项目根**（uv，Python 3.12，ruff 配置在 `pyproject.toml`）
  - `libs/` 公共库（provider / format / helpers）；`app/` FastAPI；`tests/` 离线 pytest
  - `src/` 下四个独立示例子项目：`rag_embedding`、`rag_recall`、`rag_rerank`、`rag_enterprise_knowledge`
- `frontend/`：Vite + React + TS + Tailwind + HeroUI，npm

## 命令（均已实测可跑）

```bash
# 后端：必须在 backend/ 下
uv sync && uv run ruff check . && uv run ruff format --check . && uv run pytest
uv run uvicorn app.main:app --reload --port 8000

# 前端：在 frontend/ 下
npm ci && npm run lint && npm run typecheck && npm run build
npm run dev                                 # /api 代理到 localhost:8000

# Streamlit / enterprise CLI：在 backend/src/rag_enterprise_knowledge/ 下
uv run streamlit run app/streamlit_ui.py
uv run python cli.py --help
```

## 易踩的坑

- 所有 uv / pytest / ruff 命令只在 `backend/` 下运行；仓库根没有 Python 项目。
- enterprise 的 `pyprojroot.here()` 因 `pyproject.toml` 解析为 `backend/`；但 CLI 以 `Path.cwd()` 为数据根，须在 `rag_enterprise_knowledge/` 下运行。
- 密钥走 `.env`，参考 `backend/.env.example` 与 `rag_enterprise_knowledge/env.example`；本地模型放 `backend/src/rag_recall/models`。两者都已 gitignore，不要提交。
- 换行 CRLF/LF 混用（后端多数为 CRLF，前端为 LF）：编辑时保持原文件换行，避免整文件 diff。
- `src/**` 示例入口里的 `sys.path` 后置 import 是有意为之（ruff 已配置忽略 E402），不要“修正”。

## 硬性约束

- 不提交任何密钥、`.env`、模型权重；默认分支 `main`。
- 不处理 `learning-agent` 仓库。
- 后端改动前后各跑一遍 ruff 与 pytest；前端改动必须跑 lint / typecheck / build。

## 已知但暂不处理

见根 `README.md`「已知问题」：enterprise 未用 `libs.provider`、硬编码模型名 `deepseek-v4-1-flash-economy-261017`、`rag_rerank` 写死 `/root/autodl-tmp`、无 mypy 配置。
