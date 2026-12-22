# frontend

React 19 + TypeScript + Vite + Tailwind CSS v4 + HeroUI v3 的最小前端。包管理器：**npm**（锁文件 `package-lock.json`）。

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173 ，/api/* 代理到 http://localhost:8000
npm run lint       # ESLint
npm run typecheck  # tsc -b --noEmit
npm run build      # tsc -b && vite build，产物在 dist/
```

首页会请求 `/api/health`（由 Vite 代理到 `backend/` 的 FastAPI `/health`），因此联调时需要先启动后端：

```bash
cd backend
uv run uvicorn app.main:app --reload --port 8000
```
