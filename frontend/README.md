# frontend

RAG 项目的管理后台前端：React 19 + TypeScript + Vite + Tailwind CSS v4 + shadcn/ui（Radix）+ React Router 7。包管理器：**npm**。

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173 ，/api/* 代理到 http://localhost:8000
npm run lint
npm run typecheck
npm run build      # 产物在 dist/
```

## 约定

- UI 组件统一用 [shadcn/ui](https://ui.shadcn.com)：源码在 `src/components/ui/`，配置见 `components.json`；新增组件用 `npx shadcn@latest add <name>`（注意它会改 `pnpm-lock.yaml`，本仓库只用 npm，生成后 `git checkout pnpm-lock.yaml` 并跑 `npm install`）。
- 图标统一使用 [`lucide-react`](https://lucide.dev)，按需具名导入（如 `import { Copy } from "lucide-react"`），不要手写内联 SVG。
- 路径别名 `@/` 指向 `src/`；颜色用语义令牌（`bg-muted`、`text-destructive`、`text-success` 等，见 `src/index.css`），不要写死 `bg-black/10` 之类的值。
- 深浅色支持「亮色 / 暗色 / 跟随系统」（`ThemeToggle` + `src/lib/theme.ts`），通过切换 `<html class="dark">` 实现，选择存在 localStorage。

## 结构

- `public/logo.png`：系统标识，侧边栏、登录页和浏览器图标都用它
- `src/layouts/AdminLayout.tsx`：侧边栏 + 内容区布局
- `src/routes.tsx`：菜单与路由共用的配置，新增页面在此加一项
- `src/lib/api.ts`：对后端的唯一出口（Cookie 会话、内存 CSRF、登录代次）；`src/lib/auth.tsx`：登录页与身份状态
- `src/pages/`：概览、我的会话、文档管理、检索调试、账号管理、智能问答（精简 SSE：流式答案、按 `index` 的引用、本会话用量；管理员可按需加载本人轨迹）

## 联调

后端在 `backend/` 下启动：`uv run uvicorn api.admin.app:app --port 8000`（需要 `backend/.env`，见其 README）。先在 `backend/` 执行 `uv run python -m rag_agent.identity` 初始化首位管理员，再用登录名和密码进入。员工只能访问问答，管理员还可进入后台。

智能问答需要后端配置 chat 模型（`backend/.env` 的 `RAG_MODEL_CONFIG`），否则 `/chat` 返回 503。

「处理」由后端启动一个 worker 逐份处理，同一时刻全局只有一个；已有任务时再触发会提示 409。
