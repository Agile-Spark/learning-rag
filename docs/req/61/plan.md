risk: high

# 需求 61 实现方案：修复问答生成期间切窗/重挂载触发 GET /messages 409 并中断流

- 对应规格：[docs/req/61/spec.md](spec.md)（严格对齐 AC-1 ~ AC-8，不修改 `spec.md`）
- 对应 Issue：[Agile-Spark/nexa-agent#61](https://github.com/Agile-Spark/nexa-agent/issues/61)
- 基准分支：`main`
- 风险等级说明：`risk: high`（涉及 `frontend/src/lib/auth.tsx` 鉴权回焦复核逻辑及身份安全边界，且需求分级已定为 `high`）
- 依赖变更：无新增依赖（不修改 `frontend/package.json` 或 `backend/pyproject.toml`）

---

## 1. 改动文件与实施顺序

按依赖关系由底层到上层、先代码后文档的顺序实施，共修改 5 个文件：

| 顺序 | 文件路径 | 改动目标 |
|---|---|---|
| 1 | `frontend/src/lib/api.ts` | 为 `api.chatHistory`、`api.chatSessionUsage` 扩展可选 `options?: { poll?: boolean; signal?: AbortSignal }` 透传 |
| 2 | `frontend/src/lib/auth.tsx` | 将已登录态窗口 `focus`/`pageshow` 改为静默复核 `/auth/me`，按同人同角色 / 换人或变角色 / `401` / `503` 或断网分级处理 |
| 3 | `frontend/src/pages/ChatPage.tsx` | 历史加载引入 `HistoryState` 状态机，处理 `409 Conflict` 有上限串行轮询（`1000ms` × 最多 `60` 次、`X-Nexa-Poll: 1`）、就绪恢复、超限手动重试与清理 |
| 4 | `docs/architecture/identity-access/README.md` | 修订 §7.2 回焦复核与历史加载 `409` 约定，与实现保持一致 |
| 5 | `docs/requirements/identity-access/acceptance.md` | 补充 Issue #61 回焦复核策略变更说明与对应验收项记录 |

**明确不改动**：
- 后端 `chat_sessions` 状态机及相关路由（`backend/src/rag_agent/agent/chat_sessions.py`、`backend/src/api/admin/routers/chat.py` 等）；
- `frontend/src/main.tsx`（保留 `<StrictMode>`）；
- `frontend/package.json`（不新增测试框架或 `devDependencies`）；
- `docs/req/61/spec.md`。

---

## 2. 逐文件详细设计

### 2.1 `frontend/src/lib/api.ts`

1. **接口签名扩展**（保持向后兼容）：
   - `api.chatHistory(sessionId: string, options?: { poll?: boolean; signal?: AbortSignal })`：透传 `{ poll: options?.poll, signal: options?.signal }` 给内部 `request(...)`。
   - `api.chatSessionUsage(sessionId: string, options?: { poll?: boolean; signal?: AbortSignal })`：透传 `{ poll: options?.poll, signal: options?.signal }` 给内部 `request(...)`。
2. **既有能力复用**：
   - `send()` 已支持 `init.poll`（设置请求头 `X-Nexa-Poll: 1`）与 `init.signal`（经 `track()` 关联到请求级 `AbortController`，调用方 `abort()` 时抛出 `DOMException("AbortError")`，全局 `generation` 递增时抛出 `ApiError(0, "请求已取消。")`）。
   - `401` 自动派发 `AUTH_EVENT`、`403` 自动派发 `FORBIDDEN_EVENT` 的既有行为不变。
   - 现有无参调用（如 `ChatPage.tsx` 在流结束/停止后调用 `api.chatSessionUsage(sessionRef.current)`）保持完全兼容。

### 2.2 `frontend/src/lib/auth.tsx`

1. **新增引用同步当前身份**：
   - 新增 `userRef = useRef<AuthUser | null>(user)`，与 `statusRef` 保持同等同步策略（`useEffect` 兜底 + 在 `setUser` / `hideUi` / `resetUi` / `signIn` / `applyCurrentMe` 处同步更新 `userRef.current`），确保 `onVisible` 与 `refresh` 始终读取到最新用户，且不将 `user` 加入事件监听 `useEffect` 的依赖数组（避免频繁重建 `BroadcastChannel` 与重复绑定监听器）。
2. **区分静默复核与非静默刷新**：
   - `refresh` 扩展为 `refresh(options?: { silent?: boolean })`（或内部提取 `verifyAuth(silent: boolean)`，`AuthContextValue.refresh` 仍暴露无参 `() => Promise<void>` 以保持对外契约兼容）。
   - `onVisible`（监听 `focus` 与 `pageshow`）执行顺序：
     1. 若 `document.visibilityState !== "visible"`，直接返回；
     2. 若 `loginLock.current` 为真，直接返回（不发起 `/auth/me`）；
     3. 若 `logoutLock.current || readLogoutPending()` 为真，保持现有逻辑：`logoutLock.current = true` → `hideUi()` → `setStatus("logout-failed")` → `void refresh()`；
     4. 若 `statusRef.current === "authenticated" && userRef.current`：调用 `void refresh({ silent: true })`，**不**提前调用 `hideUi()`、**不**递增 `generation`、**不**置 `status = "loading"`；
     5. 其他非已登录态（`loading` / `anonymous` / `unavailable`）：按既有逻辑调用 `void refresh()`（非静默）。
3. **响应与错误分支状态流转**（所有分支均先校验 `logoutLock.current || loginLock.current || started !== getGeneration() || seq !== refreshSeq.current`，不通过则丢弃迟到响应）：

| 触发模式 | `/auth/me` 结果 | 状态流转与副作用 |
|---|---|---|
| 静默（已登录回焦） | `200` 且 `me.id === current.id && me.role === current.role` | 仅更新 `setCsrfToken(me.csrf_token)`、`setUser(me)`（同步 `userRef.current`）、`setError(null)`；**不递增 `generation`**，不卸载 `<ChatLayout>` / `<AdminLayout>`，不中断 SSE |
| 静默（已登录回焦） | `200` 且 `me.id !== current.id \|\| me.role !== current.role` | 先调用 `hideUi()`（中止所有在途请求与 SSE、递增 `generation`、清空旧 `user`），再 `setCsrfToken(me.csrf_token)`、`setUser(me)`、`setStatus("authenticated")`、`setError(null)`，触发业务布局按新 `generation` 完整重建（降权后管理路由随之移除） |
| 静默（已登录回焦） | `401` 或其他非 `503`/断网错误 | 调用 `resetUi()`（中止在途请求与 SSE、清空 `csrfToken`、递增 `generation`、清空 `user`），置 `status = "anonymous"`，切回登录页 |
| 静默（已登录回焦） | `503` 或网络错误（`status === 503 \|\| status === 0`） | **不**调用 `hideUi()`/`resetUi()`、**不**切 `status = "unavailable"`，保留当前页面与在途 SSE，调用 `notifyError(message)` 弹出 toast，等待下次事件复核 |
| 非静默（首次加载 / 重试 / `403`） | `200` | 若当前已存在 `userRef.current` 且身份或角色变更，同样先 `hideUi()` 再应用新身份；否则直接更新 `csrfToken`、`user` 并置 `status = "authenticated"` |
| 非静默（首次加载 / 重试） | `503` 或网络错误（`status === 503 \|\| status === 0`） | 维持现状：置 `status = "unavailable"`、`setError(message)`、`notifyError(message)`，展示「认证服务暂不可用」全屏重试页 |
| 非静默（首次加载 / 重试） | `401` 或其他错误 | 维持现状：`resetUi()` + `setStatus("anonymous")` |

4. **边界条件保护**：
   - `focus` 与 `pageshow` 短时间连续触发：依靠 `refreshSeq.current` 递增自动丢弃前一次在途响应，避免乱序覆盖。
   - 静默复核期间发生主动登出（`signOut`）、跨标签 `logout-pending` 广播、或业务请求触发 `401`（`AUTH_EVENT`）：均会递增 `generation`（及/或置 `logoutLock`、`refreshSeq`），迟到的静默 `/auth/me` 响应必然被丢弃。
   - `e instanceof ApiError && e.message === "请求已取消。"`：静默忽略，不弹错、不改状态。
   - `fetchMe()` 在断网时抛出的 `TypeError` 无 `status` 字段，`statusCode` 归为 `0`，统一走 `statusCode === 503 || statusCode === 0` 分支，文案兜底 `"认证服务暂不可用，请稍后重试。"`。
   - `signIn`、`signOut`、`lockForLogout`、`unlockAfterLogout`、`BroadcastChannel`、`storage` 事件逻辑保持不变。

### 2.3 `frontend/src/pages/ChatPage.tsx`

1. **状态设计与常量**：
   - 常量：`HISTORY_POLL_INTERVAL_MS = 1000`、`HISTORY_POLL_MAX_ATTEMPTS = 60`。
   - 用显式状态机替换原 `loadingHistory: boolean`：
     ```ts
     type HistoryState = "idle" | "loading" | "generating" | "poll-timeout";
     ```
   - 新增 `historyReloadSeq`（`useState(0)`），供超时态「重新加载」按钮触发重新拉取。
2. **历史加载与 `409` 串行轮询流程**（在 `useEffect([sessionId, historyReloadSeq, leaveMissingSession])` 内执行）：
   - 保留 `sessionId && sessionId === localSessionRef.current` 短路：新建会话收到 `meta` 导航至 `/chat/<newId>` 时不中断流、不发 `GET /messages`。
   - 进入新 `sessionId` 时：中止旧 `abortRef`、重置 `busy` / `messages` / `sessionUsage`；若无 `sessionId`，置 `historyState = "idle"` 并返回。
   - 创建本次 effect 专属 `controller = new AbortController()` 与 `let timerId: number | undefined`，定义串行函数 `loadHistory(attempt: number)`：
     - `attempt === 0`（首次请求）：置 `historyState = "loading"`，调用 `api.chatHistory(sessionId, { poll: false, signal: controller.signal })`（用户主动进入，**不带** `X-Nexa-Poll: 1`）。
     - `attempt >= 1`（409 触发的自动轮询）：调用 `api.chatHistory(sessionId, { poll: true, signal: controller.signal })`（**必须携带** `X-Nexa-Poll: 1`）。
     - **返回 `200`**：
       - 检查 `controller.signal.aborted`，未中止则映射渲染 `messages` 并置 `historyState = "idle"`；
       - 随后异步请求 `api.chatSessionUsage(sessionId, { poll: attempt > 0, signal: controller.signal })`，成功后若未中止则 `setSessionUsage(usage)`，失败则静默忽略（不阻塞历史消息渲染）。
     - **返回 `409 Conflict`**：
       - **不**调用 `notifyError`；
       - 若 `attempt >= HISTORY_POLL_MAX_ATTEMPTS`（已轮询满 60 次仍为 `409`）：停止调度，置 `historyState = "poll-timeout"`；
       - 否则：置 `historyState = "generating"`，通过 `timerId = window.setTimeout(() => { void loadHistory(attempt + 1); }, HISTORY_POLL_INTERVAL_MS)` 串行预约下一次轮询（确保上一轮请求结束后再计时，避免慢请求重叠堆积）。
     - **返回 `404`**：停止轮询，置 `historyState = "idle"`，调用 `leaveMissingSession()`（提示并跳转 `/chat`）。
     - **返回 `401`**：停止轮询，置 `historyState = "idle"`；`api.ts` 已派发 `AUTH_EVENT`，此处不再重复弹窗或重试。
     - **请求被中止**（`controller.signal.aborted`、`DOMException("AbortError")` 或 `ApiError` `"请求已取消。"`）：静默返回，不改状态。
     - **其他错误（如 `500` / 断网）**：停止轮询，置 `historyState = "idle"`，调用 `notifyError(e)`。
   - **cleanup 清理**：
     ```ts
     return () => {
       if (timerId !== undefined) window.clearTimeout(timerId);
       controller.abort();
     };
     ```
     保证组件卸载、`sessionId` 切换、点击「新对话」或 `<StrictMode>` 双挂载清理时立即清除定时器并中止在途请求，无残留轮询、无内存泄漏、无旧会话迟到响应污染。
3. **视图渲染与交互边界**：
   - 空对话欢迎页条件收紧为 `messages.length === 0 && historyState === "idle"`，确保 `loading` / `generating` / `poll-timeout` 均不会回落到空对话欢迎页。
   - 在消息区域（`MessageScrollerContent`）按 `historyState` 展示：
     - `loading`：居中 `<Spinner className="size-6" />`（保持现有体验）；
     - `generating`：加载图标（`<Spinner className="size-5" />`）+ 明确状态文案「该会话正在生成回答，完成后将自动加载历史…」；
     - `poll-timeout`：无加载图标，展示明确超限提示「回答仍在生成中，自动等待已超时，请稍后重试。」+ 手动「重新加载」`<Button>`（点击触发 `setHistoryReloadSeq((n) => n + 1)`，重新进入一次完整加载与有上限等待）。
   - 输入框发送按钮在 `historyState === "loading" || historyState === "generating"` 时禁用（或 `send()` 开头拦截），避免会话等待期间误触发额外 `POST /chat` 409。
   - `leaveMissingSession` 同步重置 `setHistoryState("idle")`。

### 2.4 `docs/architecture/identity-access/README.md`

- 修订 §7.2 末尾段落中「页面重新获得焦点或从浏览器历史缓存恢复时先遮蔽并复核 `/auth/me`，身份或角色变化则重建页面」：
  - 明确区分已登录态回焦静默复核规则：同用户同角色不卸载、不递增代次、不中断在途 SSE；换人或角色变化时立即遮蔽、中止在途请求并按新代次重建；`401` 立即中止并退回登录页；已登录回焦遇 `503`/断网保留当前页面与在途 SSE 并 toast 提示（首次加载等非已登录态仍展示重试页）；退出锁屏、`loginLock` 与跨标签退出广播边界不变。
- 同步微调 §7.2 表格中 `ChatPage` 一行的 `409` 描述：区分发送冲突提示与历史加载 `409` 进入有上限轮询等待并在就绪后自动加载。

### 2.5 `docs/requirements/identity-access/acceptance.md`

- 在文档末尾追加「变更记录：Issue #61 回焦复核策略调整」小节，记录调整原因、修订后的回焦复核与错误处理规则，以及对应的验证要点（对应 Issue #61 的 AC-1、AC-5、AC-6），保留既有历史验收记录不被篡改。

---

## 3. 验收标准与验证映射（AC-1 ~ AC-8）

因本次不新增前端测试框架/依赖，静态与构建校验通过命令行执行，行为验证在本地前后端联调环境通过浏览器与 DevTools Network / 路由拦截完成：

| AC | 验证方式与具体步骤 | 通过判定 |
|---|---|---|
| **AC-1**（切窗不卸载、SSE 不中断） | 启动前后端，登录进入 `/chat` 发起耗时问答；在流式输出未完成时切换浏览器标签页/窗口再切回（触发 `focus` / `pageshow`），观察页面与 DevTools Network。 | `/auth/me` 返回 `200`（同用户同角色）；`<ChatLayout>` 无卸载闪烁；`POST /chat` SSE 未中断，完整输出回答、引用与用量。 |
| **AC-2**（运行中会话刷新/直达 `409` 自动等待与恢复） | 问答生成期间（`state == "running"`），新标签直达或刷新 `/chat/<sessionId>`，观察页面与 DevTools Network。 | 首请求 `GET /messages` 无 `X-Nexa-Poll` 返回 `409`；页面不回落欢迎页、无错误 toast，显示「正在生成回答」等待态；后续约 `1s` 间隔仅重试 `/messages` 且携带 `X-Nexa-Poll: 1`；后端释放返回 `200` 后自动渲染完整历史并更新 `/usage`。 |
| **AC-3**（`409` 轮询上限与手动重试） | 在 DevTools 拦截 `GET /chat/sessions/*/messages` 持续返回 `409`，观察请求次数与页面状态；达上限后撤除拦截并点击「重新加载」。 | 首次请求后自动轮询满 `60` 次（约 `60s`）即停止，无后续网络请求；加载图标消失，展示超时提示与「重新加载」按钮；撤除拦截点击后正常加载渲染历史。 |
| **AC-4**（卸载与切换清理、`404` 终止、`<StrictMode>`） | 在 `409` 轮询期间：(1) 切换另一会话或点击「新对话」；(2) 用拦截返回 `404`；(3) 在 `npm run dev`（保留 `<StrictMode>`）下重复刷新运行中会话。 | (1) 原会话在途请求被 `canceled` 且无残留定时请求；(2) `404` 后立即停轮询、提示并跳转 `/chat`；(3) 开发模式仅单条有效轮询，无无限轮询或状态污染。 |
| **AC-5**（换人/变角色/`401` 安全边界不回退） | 浏览器实测/拦截：(1) 已登录回焦 `/auth/me` 返回 `401`；(2) 回焦 `/auth/me` 返回不同 `id` 或降权后 `role`；(3) 回归退出登录、退出 `503` 锁屏（`logout-failed`）、`loginLock` 登录中回焦、跨标签退出广播、未登录访问 `/chat`。 | (1) 立即中止 SSE/请求并回登录页；(2) 立即中止 SSE/请求、递增 `generation` 重建页面（降权后管理入口消失）；(3) 所有既有安全保护行为与改动前一致。 |
| **AC-6**（回焦 `503`/断网与首次加载区分） | 用 DevTools 拦截 `/auth/me` 返回 `503` 或 Offline：(1) 已登录聊天流进行中切窗回焦；(2) 新开未登录页面首次访问。 | (1) 聊天页保持挂载、SSE 不中断、弹出错误 toast，恢复网络后再次回焦静默恢复；(2) 首次加载仍展示「认证服务暂不可用」全屏重试页。 |
| **AC-7**（文档同步与范围约束） | 检查 `docs/architecture/identity-access/README.md` §7.2 与 `docs/requirements/identity-access/acceptance.md` 内容，执行 `git diff --stat`。 | 两份文档已准确同步；未改动后端状态机、未移除 `<StrictMode>`、未在 `frontend/package.json` 新增依赖、未修改 `docs/req/61/spec.md`。 |
| **AC-8**（前端检查与构建全绿） | 在 `frontend/` 执行 `npm run lint && npm run typecheck && npm run build`。 | 全部命令退出码为 `0`，无新增 lint 或类型错误。 |
