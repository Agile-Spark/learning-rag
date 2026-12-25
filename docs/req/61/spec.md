ui: true

# 需求 61：修复问答生成期间切窗/重挂载触发 GET /messages 409 并中断流

- Issue：[Agile-Spark/nexa-agent#61](https://github.com/Agile-Spark/nexa-agent/issues/61)
- 基准分支：`main`
- 需求分级：`high`
- 界面标记说明：`ui: true`。虽然本需求不新增页面或重构布局，但会改动用户可见的聊天页加载/等待与超限重试界面及交互状态（`ChatPage` 收到 `409` 时从空白/错误态改为展示「回答生成中」等待状态及超限后的手动重试提示；`AuthProvider` 回焦遇 `503`/断网时由全屏错误页改为保留当前页面并 toast 提示）。按 `devflow-spec` 规范，涉及用户可见组件状态与交互改动须标记为 `ui: true`。

## 背景与目标

在问答生成期间（尤其是本地首次加载 BGE-M3 权重或较长推理窗口内），存在两处串联故障导致用户回答中断或页面卡在空白态：

1. **切窗打断 SSE 流**：`frontend/src/lib/auth.tsx` 在窗口触发 `focus` / `pageshow` 时，对已登录状态先调用 `hideUi()`（中止在途请求、清空 `user` 并递增 `generation`）再置 `status="loading"`，导致 `App.tsx` 的 `<ChatLayout key={generation}>` 整树卸载重挂载，直接中断正在生成的 SSE 流；且若回焦复核遇 `503` 或网络错误，会切至全屏「认证服务暂不可用」重试页，同样卸载聊天树并打断 SSE。
2. **重挂载或直达运行中会话卡死**：`ChatPage` 挂载后请求 `GET /chat/sessions/{id}/messages`，此时后端会话仍处于 `running` 状态，按既有并发状态机返回 `409 Conflict`（开发环境 `<StrictMode>` 下会成对发出两次请求）；前端当前仅弹出一次性错误 toast 后结束加载，页面回落到空对话欢迎页或空白态，用户只能手动刷新恢复。

**目标**：在不修改后端并发状态机、不移除 `<StrictMode>`、不回退鉴权安全边界的前提下：
- 将已登录态窗口回焦改为静默复核 `/auth/me`，同用户同角色不卸载、不中断 SSE，身份/角色变化或 `401` 仍立即遮蔽并重建；
- 为聊天历史拉取增加 `409 Conflict` 优雅等待与有上限轮询恢复机制，会话就绪返回 `200` 后自动加载历史与用量；
- 同步更新身份架构文档与验收记录，保持设计与实现一致。

## 范围 / 不做什么

### 范围

允许改动的路径：
- `frontend/src/lib/auth.tsx`：窗口 `focus`/`pageshow` 静默复核逻辑、同身份不卸载、换人/变角色/`401` 立即遮蔽重建、已登录回焦遇 `503`/断网保留当前页面并 toast 提示。
- `frontend/src/lib/api.ts`：为 `api.chatHistory`（及按需 `api.chatSessionUsage`）透传 `signal` 与 `poll`（`X-Nexa-Poll: 1`）选项。
- `frontend/src/pages/ChatPage.tsx`：历史加载遇到 `409` 时展示「回答生成中」等待态并进行有上限轮询、返回 `200` 自动渲染历史与用量、超限提示与手动重试入口、组件卸载与 `sessionId` 切换时的 abort 与定时器清理。
- `docs/architecture/identity-access/README.md`：更新 §7.2 中「回焦先遮蔽」约定为已确认的静默复核规则。
- `docs/requirements/identity-access/acceptance.md`：补充本次回焦复核规则变更的验收说明记录。

### 不做什么

- 不修改后端 `chat_sessions` 状态机（`backend/src/rag_agent/agent/chat_sessions.py`、`backend/src/api/admin/routers/chat.py` 等）：保持 `state == "running"` 时 `GET /chat/sessions/{id}/messages` 返回 `409 Conflict`、`GET /chat/sessions/{id}/usage` 返回 `200` 的既有语义。
- 不处理新建会话在首个 SSE 事件发出前刷新/断开导致后端标记 `deleted` 并返回 `404` 跳转的情况（按既有 `404` 逻辑返回 `/chat`）。
- 不移除前端 React `<StrictMode>`。
- 不新增前端测试框架或 `devDependencies`（如 Vitest / Testing Library），以既有 `npm run lint`、`npm run typecheck`、`npm run build` 及浏览器场景复核为准。
- 不改变退出登录/退出失败锁屏（`logoutLock` / `nexa_logout_pending`）、登录串行锁（`loginLock`）、跨标签退出广播（`BroadcastChannel` + `storage`）、未登录态不挂载业务页、`AUTH_EVENT`（`401`）与 `FORBIDDEN_EVENT`（`403`）等既有安全边界。

## 已确认结论与默认假设

以下为 Intake 澄清阶段经用户确认的结论与既定假设，后续设计与实现须严格遵守：

1. **回焦复核与架构约定**：将 `docs/architecture/identity-access/README.md` §7.2 中的「回焦先遮蔽」调整为「`/auth/me` 返回同一用户且角色未变时静默复核、不卸载；返回不同用户/角色或 `401` 时才遮蔽/重建」，并同步更新架构文档与 `docs/requirements/identity-access/acceptance.md`。
2. **回焦复核遇 `503`/断网**：已登录状态下回焦静默复核遇 `503` 或网络错误（`status === 503 || status === 0`）时，保留当前业务/聊天页不卸载（可 toast 提示，等下次事件再复核），不打断进行中的 SSE；仅首次加载（尚未进入 `authenticated` 状态，或处于 `loading`/`unavailable` 重试态）维持「认证服务暂不可用」全屏重试页。
3. **安全边界不变**：退出登录/退出失败锁屏、`loginLock` 分支、跨标签退出广播、未登录态的保护行为保持现有实现不变；已登录态回焦复核仍遵守既有 `generation` 与 `refreshSeq` 防乱序/防迟到响应规则。
4. **前端测试设施**：本次不新增前端 `devDependencies`，以 `npm run lint`、`npm run typecheck`、`npm run build` 与浏览器复核场景为准。
5. **后端行为假设**：`409` 仅来自 `GET /chat/sessions/{id}/messages`；运行中 `GET /chat/sessions/{id}/usage` 返回 `200`，因此轮询阶段仅重试 `/messages`，待 `/messages` 返回 `200` 后再一并获取并更新 `/usage`。
6. **409 轮询请求头假设**：首次进入会话页拉取历史属于用户主动操作，不携带 `X-Nexa-Poll: 1`；因 `409` 触发的自动重试属于后台轮询，必须携带 `X-Nexa-Poll: 1`（`poll: true`），避免自动等待期间续期 30 分钟空闲会话超时。

## 功能与行为规格

### 1. 窗口回焦静默复核（`frontend/src/lib/auth.tsx`）

1. **触发条件**：`window` 收到 `focus` 或 `pageshow` 且 `document.visibilityState === "visible"`。
2. **锁与非已登录分支不变**：
   - `loginLock.current === true`：直接返回，不发起 `/auth/me`。
   - `logoutLock.current || readLogoutPending()`：保持现状，立即置锁、调用 `hideUi()` 遮蔽页面、置 `status="logout-failed"` 并复核 `/auth/me`。
   - 非 `authenticated` 状态（如 `loading`、`anonymous`、`unavailable`）：按既有非静默 `refresh()` 执行。
3. **已登录态静默复核**：
   - 当 `status === "authenticated"` 且存在当前 `user` 时，触发静默复核：调用 `fetchMe()` 前**不**调用 `hideUi()`、**不**递增 `generation`、**不**将 `status` 切为 `"loading"`，确保 `<ChatLayout key={generation}>` / `<AdminLayout key={generation}>` 不卸载、进行中的 SSE 不中断。
   - **返回同一用户且角色未变**（`me.id === currentUser.id && me.role === currentUser.role`）：在代次 `generation` 与序号 `refreshSeq` 仍为最新且无登录/退出锁的前提下，更新内存 `csrfToken` 与 `user`（不递增 `generation`，不卸载页面）。
   - **返回不同用户或角色变化**（`me.id !== currentUser.id || me.role !== currentUser.role`）：在代次与序号校验通过后，立即调用 `hideUi()`（中止所有在途请求与 SSE、递增 `generation`、清空旧 `user`），再写入新 `csrfToken` 与新 `user`、保持 `status="authenticated"`，触发业务布局以新 `generation` 完整重建。
   - **返回 `401` 或其他非 `503`/断网认证失败**：立即调用 `resetUi()`（中止在途请求、清空 `csrfToken`、递增 `generation`、清空 `user`）并置 `status="anonymous"`，切回登录页。
   - **返回 `503` 或网络错误（`status === 503 || status === 0`）**：静默复核下**不**调用 `hideUi()`/`resetUi()`、**不**切换 `status` 为 `"unavailable"`，保留当前页面与在途 SSE，通过 `notifyError` 给出 toast 提示，等待下一次 `focus`/`pageshow` 或业务请求再复核。
   - **首次加载（非静默）遇 `503`/网络错误**：维持现状，置 `status="unavailable"` 并展示「认证服务暂不可用」重试页。

### 2. 聊天历史 `409 Conflict` 自动轮询与状态提示（`frontend/src/pages/ChatPage.tsx`、`frontend/src/lib/api.ts`）

1. **接口能力扩展（`api.ts`）**：
   - `api.chatHistory(sessionId, options?: { poll?: boolean; signal?: AbortSignal })` 支持透传 `poll`（设置 `X-Nexa-Poll: 1`）与 `signal`。
   - `api.chatSessionUsage(sessionId, options?: { poll?: boolean; signal?: AbortSignal })` 支持透传 `signal`（及可选 `poll`）。
2. **首次加载与 `409` 进入等待态**：
   - 进入 `/chat/:sessionId` 时，先以普通请求（`poll: false`，携带本次 effect 的 `AbortController.signal`）请求 `GET /chat/sessions/{id}/messages`。
   - 若直接返回 `200`，紧接着（或并行）获取并渲染消息历史与 `GET /chat/sessions/{id}/usage`（用量请求失败不阻塞历史消息渲染）。
   - 若 `GET /chat/sessions/{id}/messages` 返回 `409 Conflict`：
     - **不**弹出错误 toast，**不**回落到空对话欢迎页；
     - 进入「等待生成中」状态，在聊天消息区域展示明确状态提示（例如加载图标 + 文案「该会话正在生成回答，完成后将自动加载历史…」）；
     - 启动有上限的自动轮询，仅重试 `GET /chat/sessions/{id}/messages`。
3. **轮询参数与终止条件**：
   - **轮询间隔**：固定 `1000ms`（1 秒，使用 `setTimeout` 串行调度，上一轮请求结束后再排下一次，避免慢请求重叠堆积）。
   - **总上限**：最多轮询 `60` 次（约 `60` 秒；超过 `60` 次仍为 `409` 即判定超限）。
   - **请求头**：所有 `409` 触发的重试请求均携带 `X-Nexa-Poll: 1`（`poll: true`）与当前 `AbortController.signal`。
   - **就绪恢复（`200`）**：任一次重试返回 `200` 后，立即停止轮询，渲染完整消息历史，并重取 `GET /chat/sessions/{id}/usage` 更新用量展示；整个过程无需用户手动刷新。
   - **超限处理**：达到上限后停止轮询并清除定时器，退出加载图标，在页面内展示明确超限提示（如「回答仍在生成中，自动等待已超时，请稍后重试」）并提供手动「重新加载」按钮，点击后重新发起历史拉取（若仍 `409` 可重新进入一轮有上限等待）。
   - **其他状态码处理**：
     - `404`：立即停止轮询并调用既有 `leaveMissingSession()`（提示并跳转 `/chat`）。
     - `401`：立即停止轮询，交由 `api.ts` 派发 `AUTH_EVENT` 回到登录页。
     - 其他非 `409` 错误（如 `500`/网络错误）：停止轮询、退出等待态并弹出错误提示（`notifyError`）。
4. **生命周期清理与 `<StrictMode>` 兼容**：
   - 在 `useEffect` cleanup（组件卸载、`sessionId` 切换或 `<StrictMode>` 双挂载清理）时，必须 `clearTimeout` 清除待触发定时器并调用 `controller.abort()` 中止在途请求。
   - 所有异步回调在更新 React 状态前检查 `controller.signal.aborted`，确保旧会话或已卸载实例的迟到响应不会污染当前页面，不产生内存泄漏或残留轮询。

### 3. 文档同步

- 更新 `docs/architecture/identity-access/README.md` §7.2，将「回焦先遮蔽」表述修订为上述静默复核与分级处理规则（同人同角色不卸载、换人/变角色/`401` 遮蔽重建、已登录回焦 `503`/断网保留页面不卸载）。
- 更新 `docs/requirements/identity-access/acceptance.md`，记录因 Issue #61 调整回焦复核策略的变更说明与对应验证结论。

## 验收标准

- **AC-1（切窗不卸载、SSE 不中断）**：本地启动前后端服务，登录并进入 `/chat` 发起一个耗时问答（流式生成期间）；在回答尚未完成时切换浏览器标签页/窗口再切回（触发 `focus` / `pageshow`），通过 DevTools Network 与页面观察确认：`/auth/me` 静默返回 `200`（同用户同角色），`<ChatLayout>` 未卸载重挂载，正在进行的 `POST /chat` SSE 连接未中断，回答完整输出并正常渲染引用与用量。
- **AC-2（运行中会话刷新/直达 `409` 自动等待与恢复）**：在同一账号的问答生成期间（`state == "running"`），通过新标签页直达或刷新 `/chat/<sessionId>`，触发 `GET /chat/sessions/{id}/messages` 返回 `409 Conflict`；页面不显示空对话欢迎页且不重复弹出错误 toast，而是展示「正在生成回答」等待状态；Network 中后续重试请求以约 `1s` 间隔发出且仅重试 `/messages`、均携带 `X-Nexa-Poll: 1`；待后端生成结束 `release` 并返回 `200` 后，页面自动加载并渲染完整消息历史与最新会话用量，无需手动刷新。
- **AC-3（`409` 轮询上限与手动重试）**：使用浏览器 DevTools 路由拦截（或模拟 `GET /chat/sessions/{id}/messages` 持续返回 `409`）验证：自动轮询达到上限（60 次 / 约 60 秒）后立即停止，不再继续发起网络请求；页面退出加载动画并展示明确的超时提示及手动「重新加载」入口；撤除拦截并点击「重新加载」后可正常拉取并渲染历史消息。
- **AC-4（卸载与切换会话清理、`404` 终止）**：在 `409` 轮询等待期间执行以下操作并检查 Network 面板：(1) 切换到另一会话 `/chat/<otherId>` 或点击「新对话」返回 `/chat`，原会话的在途 `/messages` 请求被中止且不再有后续定时轮询；(2) 若轮询期间后端返回 `404`，立即停止轮询并按既有行为提示后跳转 `/chat`；(3) 保留 `<StrictMode>` 不移除，开发环境无无限轮询或卸载后状态污染。
- **AC-5（换人/变角色/`401` 安全边界不回退）**：在浏览器中验证以下身份安全场景：(1) 已登录状态回焦时 `/auth/me` 返回 `401`（如服务端已撤销会话或超时），页面立即中止在途请求/SSE、遮蔽旧内容并跳转登录页；(2) 已登录状态回焦时 `/auth/me` 返回不同用户 `id` 或变化后的 `role`（如跨标签换人或被降权），页面立即中止在途请求/SSE、递增代次并按新身份/角色重建业务页面（降权后管理入口消失）；(3) 退出登录/退出失败锁屏（`logout-failed`）、`loginLock` 期间回焦、跨标签退出广播与未登录访问 `/chat` 均保持既有保护行为不变。
- **AC-6（回焦遇 `503`/断网与首次加载行为区分）**：使用浏览器网络拦截模拟 `/auth/me` 返回 `503` 或断网：(1) 已登录状态下触发 `focus` / `pageshow` 回焦复核遇 `503` 或断网时，当前聊天页面保持挂载不卸载、进行中的 SSE 不被中断，并弹出错误 toast 提示，撤除拦截后再次回焦可静默恢复正常复核；(2) 首次打开页面（尚未进入已登录状态）请求 `/auth/me` 遇 `503` 或断网时，仍显示既有「认证服务暂不可用」重试页。
- **AC-7（文档同步与无多余依赖）**：检查 `docs/architecture/identity-access/README.md` §7.2 与 `docs/requirements/identity-access/acceptance.md` 已同步更新回焦复核约定与记录；检查 `git diff` 确认未修改后端 `chat_sessions` 状态机、未移除 `<StrictMode>`、未在 `frontend/package.json` 新增 `devDependencies`。
- **AC-8（前端构建与代码检查全绿）**：在 `frontend/` 目录下执行 `npm run lint && npm run typecheck && npm run build`，全部命令退出码为 `0`（不引入新的 lint 错误或类型错误）。

## 待确认问题

无。Intake 阶段的全部 3 项澄清点（回焦复核架构约定调整、回焦 `503`/断网处理策略、前端测试设施范围）均已由用户确认，409 轮询参数与界面标记判定均已在本 spec 中明确落地。
