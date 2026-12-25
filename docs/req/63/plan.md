risk: low

# 需求 63 实现方案：大段响应打字机缓释输出与「执行过程」点击即加载

- 对应规格：[docs/req/63/spec.md](./spec.md)（Issue #63）
- 风险评估：`low`。全部改动仅限前端 `frontend/src/` 下的聊天交互与 API 透传，不触碰 `.devflow/project.yaml` 中任何 `approval_required_paths`，不涉及数据库迁移、鉴权/权限模型、后端公开 SSE 白名单或高风险语义校验门禁，不新增任何 npm 依赖。

---

## 1. 改动文件清单与实施顺序

保持最小改动与清晰职责拆分，按以下顺序实施：

1. **`frontend/src/lib/api.ts`**（修改）
   - 为 `api.chatTrace` 补充可选 `options?: { signal?: AbortSignal }` 参数并透传至 `request<TraceRecord>(...)`，与现有 `api.chatHistory` / `api.chatSessionUsage` 签名保持一致。
2. **`frontend/src/lib/typewriter.ts`**（新增，纯前端无依赖工具模块）
   - 封装大段 `token` 打字机缓释状态机 `createTypewriter` 与常量（`TYPEWRITER_TRIGGER_CHARS = 16`、`TYPEWRITER_INTERVAL_MS = 25`、`TYPEWRITER_MIN_STEP = 3`、`TYPEWRITER_MAX_FRAMES = 100`），将定时器、Unicode 码点队列、`pendingDone` 暂存与原子完成逻辑从 `ChatPage.tsx`（当前 673 行）中解耦，避免多处退出路径遗漏清理。
3. **`frontend/src/pages/ChatPage.tsx`**（修改）
   - 接入 `createTypewriter`，改造 `handleEvent`、`send`、`stop`、`leaveMissingSession`、`sessionId` 监听与卸载清理。
   - 移除 `TraceLoader`，新增内部受控组件 `MessageTrace`（挂在 `AssistantMessage` 中，沿用 `showTrace && message.traceId` 管理员门禁），实现 `<TraceCollapsible open={open} onOpenChange={handleOpenChange}>` 自动加载、组件实例级缓存、防竞态与失败手动重试。

> **依赖说明**：不新增任何 `dependencies` 或 `devDependencies`。

---

## 2. 详细设计与状态机

### 2.1 接口层：`frontend/src/lib/api.ts`

```ts
chatTrace: (traceId: string, options?: { signal?: AbortSignal }) =>
  request<TraceRecord>(`/chat/traces/${traceId}`, options),
```

- `send()` 内部已通过 `track(init.signal)` 将调用方 `AbortSignal` 与全局 `inflight` 集合联动；调用方 `abort()` 时抛出 `DOMException("AbortError")`，全局 `generation` 变更时抛出 `ApiError(0, "请求已取消。")`，`401` 时继续自动派发 `AUTH_EVENT`。

### 2.2 打字机缓释状态机：`frontend/src/lib/typewriter.ts` + `ChatPage.tsx`

#### 核心参数与 Unicode 切分

- `TYPEWRITER_TRIGGER_CHARS = 16`
- `TYPEWRITER_INTERVAL_MS = 25`
- `TYPEWRITER_MIN_STEP = 3`
- `TYPEWRITER_MAX_FRAMES = 100`
- 使用 `Array.from(text)` 按 Unicode 码点切分，避免截断代理对与 Emoji；入队时使用循环 `for (const ch of chars) queue.push(ch)`，避免超长文本 `push(...chars)` 触发调用栈溢出；配合读指针 `cursor` 消费队列，队列清空时重置 `queue = []`、`cursor = 0`，避免每帧 `shift`/`slice` 的 O(n²) 开销。

#### 自适应步长与 ≤ ~2.5s 时长上限保护

- 维护 `latchedStep`（当前缓释批次的步长下限，队列清空或取消时归 `0`）：
  - 每次有新字符入队时，计算当前待输出长度 `remaining = queue.length - cursor`，更新 `latchedStep = Math.max(latchedStep, TYPEWRITER_MIN_STEP, Math.ceil(remaining / TYPEWRITER_MAX_FRAMES))`。
  - 每帧实际吐字步长：`step = Math.max(TYPEWRITER_MIN_STEP, latchedStep, Math.ceil(remaining / TYPEWRITER_MAX_FRAMES))`。
- **为何必须锁定 `latchedStep`**：若每帧仅按不断缩小的 `remaining` 重新计算 `Math.ceil(remaining / 100)`，则剩余长度呈 `0.99^k` 指数衰减，1500 字需要约 260 帧（6.5s），会违反 spec 与 AC-1 的 2.5s–3s 上限。锁定 `latchedStep` 后：
  - 23 字兜底：`step = 3`，8 帧 ≈ `0.20s`；
  - 100 字：`step = 3`，34 帧 ≈ `0.85s`；
  - 300 字：`step = 3`，100 帧 ≈ `2.50s`；
  - 1500+ 字：`step = Math.ceil(N / 100)`，稳定在 `100` 帧 ≈ `2.50s` 内平滑完成；中途若追加大段新文本，`latchedStep` 自动上调，确保剩余部分仍在 `100` 帧内完成。

#### 状态流转与回调契约

`createTypewriter<DoneData>({ onEmit, onComplete })` 暴露：
- `isDraining(): boolean`：`timerId !== null || cursor < queue.length`
- `hasPendingDone(): boolean`：`pendingDone !== null`
- `pushToken(text: string): void`
  - 空串直接返回。
  - 若 `!isDraining() && chars.length < TYPEWRITER_TRIGGER_CHARS`：直接同步调用 `onEmit(text)`，不启动定时器（普通逐 token 问答零额外延迟）。
  - 否则（单帧 `>= 16` 码点，或当前已在缓释队列中）：按到达顺序追加到队列尾部并更新 `latchedStep`；若 `timerId === null`，启动 `window.setInterval(tick, 25)`。
- `deferDone(data: DoneData): boolean`
  - 若 `!isDraining()`：返回 `false`，由调用方立即完成消息。
  - 若 `isDraining()`：暂存 `pendingDone = data` 并返回 `true`，不立即覆盖 `content`、不退出 `busy`、不展示引用/徽标/「执行过程」。
- `tick()`（每 25ms 触发）：
  - 从 `queue` 取出 `step` 个码点拼成 `chunk`，推进 `cursor`。
  - 若 `cursor >= queue.length`（最后一帧）：
    - 清除定时器，重置 `queue = []`、`cursor = 0`、`latchedStep = 0`。
    - 若存在 `pendingDone`：取出并清空 `pendingDone`，**仅调用 `onComplete(doneData)`**（在一次原子 `patchLast` 中将 `content` 对齐为 `doneData.response.answer`、置 `status = "done"`、写入 `citations`/`traceId`/`response`/`latencyMs`，随后 `setBusy(false)` 并刷新会话列表与用量）。
    - 若无 `pendingDone`（SSE 仍开放等待后续事件）：调用 `onEmit(chunk)`，定时器停止并保持 `status = "streaming"`、`busy = true`。
  - 否则：调用 `onEmit(chunk)`。
- `cancel(): void`
  - 幂等清理：`window.clearInterval(timerId)`、`timerId = null`、`queue = []`、`cursor = 0`、`latchedStep = 0`、`pendingDone = null`。

#### `ChatPage.tsx` 中的生命周期与边界处理

引入 `turnIdRef = useRef(0)` 作为每轮对话的代次令牌，在 `send()` 开始时自增 `const turnId = ++turnIdRef.current`：

| 场景 | 处理方式 |
| --- | --- |
| `meta` 事件 | 沿用现有逻辑：设置 `localSessionRef` 并 `navigate(/chat/${id})`，`sessionId` 的 `useEffect` 命中 `sessionId === localSessionRef.current` 早退，不中断在途 SSE 与打字机。 |
| `token` 事件 | 调用 `typewriterRef.current.pushToken(ev.data.text)`；`onEmit` 内校验 `turnId` 后 `patchLast((m) => ({ content: m.content + chunk }))`。 |
| `done` 事件 | 若 `typewriterRef.current.deferDone(ev.data)` 返回 `false`（队列空），立即执行 `finalizeDone(ev.data)`（不含 `setBusy(false)`，交由 `finally` 统一收尾）；若返回 `true`，等待 `onComplete` 原子落地并执行 `setBusy(false)`、`refreshSessions()`、`refreshUsage()`。 |
| `chatStream` 正常返回后 | 仅在 `!typewriterRef.current.hasPendingDone()` 时检查 `m.status === "streaming"` 并补写 `"连接意外中断。"`；若 `hasPendingDone()` 为真（SSE 已先关闭、打字机仍在缓释），不误报中断，且 `finally` 仅清理 `abortRef.current = null`，**保持 `busy = true`** 直至 `onComplete` 或 `stop()`。 |
| `reset` 事件 | `typewriterRef.current.cancel()`，随后 `patchLast(() => ({ content: "" }))` 回到「思考中…」等待态。 |
| `error` 事件 / `chatStream` 异常 | `typewriterRef.current.cancel()`，保留已展示 `content`，置 `status = "error"` 与错误信息；因 `hasPendingDone()` 为假，`finally` 立即 `setBusy(false)` 并刷新会话与用量。 |
| 点击「停止」(`stop()`) | `turnIdRef.current += 1`、`abortRef.current?.abort()`、`abortRef.current = null`、`typewriterRef.current.cancel()`、`setBusy(false)`、`patchLast` 保留当前已展示前缀（为空则显示 `（已停止生成）`）并置 `status = "done"`，不再补写 `pendingDone` 元信息；随后 `refreshSessions()` 与 `refreshUsage()`。 |
| 切换会话 / 点击「新对话」 / `leaveMissingSession` | `turnIdRef.current += 1`、`abortRef.current?.abort()`、`abortRef.current = null`、`typewriterRef.current.cancel()`，禁止旧会话写入新会话。 |
| 组件卸载 & React `<StrictMode>` | `useEffect(() => () => { turnIdRef.current += 1; abortRef.current?.abort(); typewriterRef.current.cancel(); }, [])`；`cancel()` 幂等且不销毁实例本身，兼容开发模式下 `StrictMode` 的双次 mount/unmount。 |
| 历史消息加载 (`api.chatHistory`) | 直接写入 `status: "done"` 的完整 `content`，完全绕过打字机队列，静态渲染。 |

---

### 2.3 管理员「执行过程」受控展开与自动加载：`ChatPage.tsx`

在 `ChatPage.tsx` 中用 `MessageTrace` 替换 `TraceLoader`，仅在 `AssistantMessage` 满足 `showTrace && message.traceId`（其中 `showTrace={isAdmin}`）时渲染，并传 `key={message.traceId}` 确保 `traceId` 变化时自动卸载旧实例并清理在途请求。

#### 状态机定义

- `open: boolean`（默认 `false`）
- `status: "idle" | "loading" | "loaded" | "error"`（若 `initialSteps.length > 0` 则初始为 `"loaded"`，否则 `"idle"`）
- `steps: TraceStep[]`（初始为 `initialSteps`）
- `error: string | null`（初始为 `null`）
- `abortRef = useRef<AbortController | null>(null)`
- `requestSeqRef = useRef(0)`

#### 状态转移与交互细节

1. **初始态 `idle`（`open = false`）**：不发起任何请求；页面不再存在「加载详情」按钮。
2. **首次展开 `idle → loading`**：`onOpenChange(true)` 设置 `open = true`，检测到 `status === "idle"` 时调用 `loadTrace()`：
   - 并发去重：若 `abortRef.current` 已存在（在途请求中），直接返回不重复发请求。
   - 生成 `const seq = ++requestSeqRef.current` 与新 `AbortController`，存入 `abortRef.current`，置 `status = "loading"`、`error = null`。
   - 展开区复用现有 `Spinner` 展示：`加载中…`。
3. **加载中折叠再展开**：`onOpenChange(false)` 仅更新 `open = false`，**不**调用 `abortRef.current.abort()`；用户再次展开时若仍在请求中则继续显示加载态，若已返回则直接显示缓存结果，绝不重复发起请求。
4. **加载成功 `loading → loaded`**：
   - 校验 `!controller.signal.aborted && seq === requestSeqRef.current` 后写入 `steps = record.steps`、`status = "loaded"`。
   - 展开区直接渲染 `<StepTimeline steps={steps} />`（若 `steps.length === 0`，展示轻量提示 `暂无执行步骤记录。`）。
   - 同会话内多次折叠/展开，组件实例保持挂载，`status === "loaded"`，直接复用 `steps` 缓存不再请求。
5. **加载失败 `loading → error`**：
   - 忽略 `controller.signal.aborted`、`seq !== requestSeqRef.current`、`DOMException("AbortError")`、`ApiError("请求已取消。")` 以及 `ApiError(401)`（`401` 交由 `api.ts` 派发 `AUTH_EVENT` 跳转登录）。
   - 其余错误置 `status = "error"`、`error = errorText(e)`。
   - 展开区展示错误文案（`text-destructive`）与「重试」按钮（复用 `<Button variant="link" size="xs" className="h-auto px-0">`）。
   - **折叠再展开不自动重试**：`onOpenChange(true)` 仅在 `status === "idle"` 时触发 `loadTrace()`，`status === "error"` 时保持错误提示与「重试」按钮；仅点击「重试」时调用 `loadTrace()` 重新进入 `loading`。
6. **卸载 / 切换会话清理**：
   - `useEffect(() => () => { requestSeqRef.current += 1; abortRef.current?.abort(); abortRef.current = null; }, [])`：组件卸载或 `key={message.traceId}` 切换时立即中止在途 `chatTrace` 请求并失效旧回调，避免控制台报错与状态串台。
   - 切换会话后切回或刷新页面时组件重新挂载，缓存自然重置，首次展开重新请求。

---

## 3. 验证计划（覆盖 AC-1 ~ AC-7）

### 3.1 静态检查与构建（AC-6、AC-7）

1. 在 `frontend/` 目录运行：
   ```bash
   npm run lint && npm run typecheck && npm run build
   ```
   确认全部命令退出码为 `0`（AC-7）。
2. 检查 `git diff --stat` 与 `git diff`：
   - 确认仅修改 `frontend/src/lib/api.ts`、`frontend/src/lib/typewriter.ts`、`frontend/src/pages/ChatPage.tsx`（及文档）；
   - 确认未修改 `backend/` 下高风险校验门禁、`public.py` SSE 白名单及 `/chat/traces/{traceId}` 鉴权逻辑；
   - 确认 `frontend/package.json` 无新增依赖（AC-6）。

### 3.2 浏览器端到端场景复核（AC-1 ~ AC-5）

本地启动后端（`cd backend && uv run uvicorn api.admin.app:app --port 8000`）与前端（`cd frontend && npm run dev`），在浏览器与 DevTools（Network + Console）逐项验证：

| AC | 验证场景与判定标准 |
| --- | --- |
| **AC-1** | 登录后在 `/chat` 触发命中高风险关键词的问题（如含「请假」「报销」「金额」）及固定/兜底回复（单帧 `token >= 16` 字）：<br>1. 观察文字以平滑打字机节奏逐段展开，长文本总缓释耗时 ≤ ~3 秒；<br>2. 缓释进行中底部保持「停止」按钮且不可发送新问题，引用来源、耗时/用量徽标、「执行过程」入口均在缓释结束后统一出现；<br>3. 缓释中途点击「停止」，输出立即中止、保留已展示前缀、不补全剩余文本与引用，按钮恢复为「发送」。 |
| **AC-2** | 1. 发送非高风险普通问题或寒暄（单帧 `token < 16` 字），确认实时逐 token 渲染无额外卡顿/延迟；<br>2. 刷新页面或切换回历史会话，确认历史消息全量静态展示、不重放打字机动画；<br>3. 构造/模拟流式 `reset` 事件（清空已展示与待缓释内容回到「思考中…」）与 `error` 事件（立即停止缓释、保留已展示前缀并展示错误提示）。 |
| **AC-3** | 1. 管理员登录 `/chat`，对刚生成的新回答与刷新后的历史回答首次点击「执行过程」：确认无「加载详情」按钮，立即自动发出 `GET /chat/traces/{traceId}`，加载中显示 `Spinner` + `加载中…`，成功后直接展示 `<StepTimeline>`；<br>2. 切换员工账号登录 `/chat`，确认不显示「执行过程」入口，Network 中无 `/chat/traces/` 请求。 |
| **AC-4** | 管理员 `/chat` 打开 Network 面板：<br>1. 某条消息展开加载成功后，同会话内多次折叠再展开，确认不再发出新的 `GET /chat/traces/{traceId}`；切到其他会话再切回（或刷新页面）后首次展开，重新发起 1 次请求；<br>2. 用 DevTools 拦截/阻断 `GET /chat/traces/{traceId}` 返回 500 或断网，展开后显示错误提示与「重试」按钮；折叠再展开仍停留在错误态且无新请求；解除拦截并点击「重试」后成功展示 `<StepTimeline>`。 |
| **AC-5** | 在打字机缓释进行中及 `chatTrace` 限速/延迟加载中，分别执行切换会话、点击「新对话」、离开 `/chat` 页面：<br>1. Network 中在途 SSE 与 `chatTrace` 请求显示 `canceled`（已中止），打字机定时器已清除；<br>2. Console 无未捕获异常或卸载后更新告警，目标会话无旧会话内容串台。 |
