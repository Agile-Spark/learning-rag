risk: low

# 需求 63 实现方案：大段响应打字机缓释输出与「执行过程」受控展开自动加载

- 对应 Issue：[Agile-Spark/nexa-agent#63](https://github.com/Agile-Spark/nexa-agent/issues/63)
- 依据文档：[spec.md](spec.md)、[design.md](design.md)、[prototype.html](design/prototype.html)
- 风险评估：`risk: low`
  - 仅修改 `frontend/` 下 3 个文件，不触碰 `.devflow/project.yaml` 中任何 `approval_required_paths`。
  - 不改动 `backend/` 任何代码，不涉及数据库迁移、鉴权/权限边界或对外 API 协议变更。
  - 不新增任何运行时或开发依赖（`frontend/package.json` 保持不变）。

---

## 一、改动文件清单与实施顺序

按依赖顺序分 3 步实施，严格限定在 Spec 允许的前端路径内：

| 顺序 | 文件路径 | 改动性质 | 核心内容 |
| --- | --- | --- | --- |
| 1 | `frontend/src/lib/api.ts` | 修改 | 为 `api.chatTrace` 增加可选参数 `options?: { signal?: AbortSignal }` 并透传给 `request`。 |
| 2 | `frontend/src/lib/typewriter.ts` | 新增 | 抽离纯前端无 React 耦合的打字机缓释队列控制器 `createTypewriterController`，封装阈值判定、Unicode 码点切片、自适应步长、`setTimeout` 链式调度与清理。 |
| 3 | `frontend/src/pages/ChatPage.tsx` | 修改 | (a) 引入 `RunContext` 轮次状态机接入打字机缓释队列，处理 `token`/`done`/`reset`/`error`/`stop`/断流/切会话/首轮 `meta` 路由绑定/卸载；(b) 为缓释正文增加装饰性静态细光标、状态播报与焦点管理；(c) 移除 `<TraceLoader />`，将 `TraceCollapsible` 改为受控模式，实现首次展开自动加载、在途复用、缓存（含空数组）、失败内联重试、`AbortController` 清理与 `prefers-reduced-motion` 适配。 |

> 说明：无需修改 `frontend/src/components/Markdown.tsx`、`frontend/src/components/ui/trace.tsx`、`frontend/src/components/ui/spinner.tsx` 或 `frontend/src/index.css`；装饰性细光标与 `motion-reduce` 样式均在 `ChatPage.tsx` 中通过 Tailwind CSS v4 类名直接收敛。

---

## 二、核心技术设计与参数固化

### 1. 打字机缓释控制器（`frontend/src/lib/typewriter.ts`）

#### 1.1 关键参数

| 参数 | 取值 | 设计依据 |
| --- | --- | --- |
| `triggerChars` | `24`（Unicode 码点数） | 普通 LLM 逐 token 实时流单帧通常为 1–12 字符，`< 24` 且队列空闲时直通追加，零延迟不拖慢普通流；拒答/兜底/澄清与高风险校验放行单帧文本通常 ≥ 26–1200 字，可靠触发缓释。 |
| `tickMs` | `28` ms | 约 35.7 拍/秒，视觉平滑且避免 60fps 频繁重解析长 Markdown；采用**链式 `window.setTimeout`**（上一拍提交后再约下一拍），防止长表格/代码块渲染耗时导致回调堆积。 |
| `minStep` | `2` 字符/拍 | 最小释放速率约 71 字/秒，40 字短拒答约 0.56s、160 字回答约 2.2s，流畅且留足点击「停止」的反应窗口。 |
| `maxStep` | `24` 字符/拍 | 超长回答（1000–3000 字）上限速率，防止大段制度全文拖延过久。 |
| `targetDrainTicks` | `160` 拍（≈ 4.5s） | 动态步长公式：`step = Math.min(maxStep, Math.max(minStep, Math.ceil(remaining / targetDrainTicks)))`。实测估算：160 字 ≈ 2.2s，320 字 ≈ 4.5s，600 字 ≈ 5.6s，1200 字 ≈ 7.0s，3000 字 ≈ 8.4s。 |

#### 1.2 接口与行为约定

- 使用 `Array.from(text)` 按 Unicode 码点切分，避免截断 emoji 或扩展区汉字代理对。
- 提供 `createTypewriterController(callbacks: { onEmit: (chunk: string) => void; onDrain: () => void }, options?)`，返回：
  - `push(text: string): "immediate" | "queued"`：
    - 若 `!text`，直接返回 `"immediate"` 不操作。
    - 若当前缓冲区为空且无在途定时器，且 `Array.from(text).length < triggerChars`，返回 `"immediate"`，由调用方直接同步追加，不进入缓释态。
    - 否则将码点追加进内部队列（保证队列活跃期间后续到达的小 `token` 也按顺序排队不乱序），若定时器未启动则以 `window.setTimeout(tick, tickMs)` 启动首拍，返回 `"queued"`。
  - `isActive(): boolean`：缓冲区非空或定时器存活时返回 `true`。
  - `clear(): void`：清空缓冲区与读取游标、`window.clearTimeout` 取消定时器、复位活跃标记。
- 首拍在 `tickMs`（28ms）后触发，符合 `design.md`「大段 token 已进入队列且首拍尚未显示时继续保持『思考中…』，首段出现后替换」的过渡语义，并避免在 SSE 回调内同步重入渲染。

---

### 2. 轮次状态机与生命周期清理（`frontend/src/pages/ChatPage.tsx`）

用单一 `activeRunRef`（持有当轮 `RunContext`）取代零散的 `abortRef` + `patchLast`，并按 `messageId` 精确更新目标消息（不再盲目修改数组最后一项）：

```ts
type PendingDone = Extract<ChatEvent, { event: "done" }>["data"];

interface RunContext {
  id: number;                    // 单调递增轮次号，隔离陈旧异步回调
  messageId: string;             // 本轮助手消息 ID
  controller: AbortController;   // SSE 请求中止控制器
  pendingDone: PendingDone | null; // SSE 收到 done 后暂存的完整元数据
  terminal: boolean;             // 是否已终结（done / stop / error / cancel）
}
```

#### 2.1 状态流转规则

1. **发送（`send`）**：
   - 生成新 `RunContext` 写入 `activeRunRef.current`，置 `busy = true`、`releasingMessageId = null`，播报 `"思考中。"`。
   - 仅当 `activeRunRef.current === run && !run.terminal` 时处理所有 SSE 事件与打字机回调。
2. **`token` 到达**：
   - 调用 `typewriter.push(ev.data.text)`：
     - 返回 `"immediate"`：直接向 `run.messageId` 追加 `ev.data.text`；若此前正文为空，播报 `"正在显示回答。"`。
     - 返回 `"queued"`：置 `releasingMessageId = run.messageId`；在 `onEmit(chunk)` 中追加 `chunk`，首段写入时播报 `"正在显示回答。"`。
3. **`done` 到达与 pending metadata 落定**：
   - 将 `ev.data` 写入 `run.pendingDone`。
   - 若 `typewriter.isActive()` 为 `false`（普通短 token 实时流或空回复）：立即执行 `finalizeDone(run)`。
   - 若 `typewriter.isActive()` 为 `true`（打字机仍在缓释）：**不覆盖 `content`、不置 `status: "done"`、不释放 `busy`**，保持「停止」按钮可点击且 Enter 发送继续受 `busy` 拦截。
   - 当打字机队列排空触发 `onDrain()` 时：
     - 清除 `releasingMessageId`；
     - 若 `run.pendingDone` 已就绪，执行 `finalizeDone(run)`：将 `run.terminal = true`、清空 `activeRunRef`、一次性落定 `content: done.response.answer`、`citations`、`traceId`、`response`、`latencyMs` 与 `status: "done"`，置 `busy = false`，按焦点规则恢复焦点，播报 `"回答已完成。"`，并调用 `refreshSessions()` 与 `refreshUsage(sessionRef.current)`。
     - 若 `run.pendingDone` 尚未到达，仅结束缓释视觉态，继续等待后续事件。
4. **SSE 流正常关闭 vs 提前断流**：
   - `await api.chatStream(...)` 正常 resolve 后：
     - 若 `activeRunRef.current !== run || run.terminal`：直接忽略。
     - 若 `run.pendingDone !== null`：**属于正常结束**（服务端已发 `done`，仅本地队列仍在缓释），不报错、不释放 `busy`，交由 `onDrain` 收尾。
     - 若 `run.pendingDone === null`：属于提前断流，调用 `finalizeError(run, "连接意外中断。")`。
5. **点击「停止」（`stop`）**：
   - 检查 `document.activeElement === stopButtonRef.current`。
   - 立即将 `run.terminal = true`、`run.pendingDone = null`（彻底作废未落定的 `done`，绝不再覆盖全文）。
   - 调用 `typewriter.clear()` 清空队列与定时器，调用 `run.controller.abort()` 中止在途 SSE（若已结束则为空操作）。
   - 清空 `activeRunRef.current`、置 `releasingMessageId = null`、`busy = false`。
   - 保留 `run.messageId` 当前已展示前缀；若正文为空则回退为 `"（已停止生成）"`，置 `status: "done"`。
   - 若此前焦点在「停止」按钮，移回问题输入框 `inputRef.current?.focus()`；播报 `"已停止生成。"`；调用 `refreshSessions()` 与 `refreshUsage(sessionRef.current)`。
6. **`reset` 事件**：
   - 调用 `typewriter.clear()`，置 `run.pendingDone = null`、`releasingMessageId = null`。
   - 将 `run.messageId` 的 `content` 重置为 `""`（`status` 保持 `"streaming"`，自动回到「思考中…」），播报 `"思考中。"`。
7. **`error` 事件与 `catch` 异常**：
   - 忽略主动 abort 及 `"请求已取消。"`；`404` 走 `leaveMissingSession()`；`409` 与其它错误调用 `finalizeError(run, message)`：立即 `typewriter.clear()`、置 `run.terminal = true`、`activeRunRef.current = null`、`releasingMessageId = null`、`busy = false`，保留已渲染正文并展示错误文案，刷新会话列表与用量。
8. **切换会话、新对话、`leaveMissingSession`、首轮 `meta` 路由绑定与卸载**：
   - 抽离 `cancelActiveRun()`：标记 `terminal = true`、清空 `pendingDone`、`abort()` SSE、`typewriter.clear()`、置 `releasingMessageId = null`。
   - 在 `useEffect([sessionId, historyReloadSeq, ...])` 中保留既有分支：
     ```ts
     if (sessionId && sessionId === localSessionRef.current) {
       sessionRef.current = sessionId;
       return;
     }
     ```
     因此首轮在 `/chat` 收到 `meta` 后 `navigate('/chat/<id>')` 绑定同一会话时，**不会**触发 `cancelActiveRun()`，当前流与打字机队列完整保留；切换到不同 `sessionId`、点击「新对话」（`sessionId` 变为 `undefined`）、`leaveMissingSession()` 或组件卸载时，立即执行 `cancelActiveRun()`，杜绝残留定时器与串台。
   - 历史消息通过 `api.chatHistory` 加载时保持直接写入 `status: "done"`，不经过 `typewriter`。

---

### 3. 「执行过程」受控展开、在途复用、缓存与取消（`api.ts` + `ChatPage.tsx`）

1. **API 层（`frontend/src/lib/api.ts`）**：
   - `chatTrace: (traceId: string, options?: { signal?: AbortSignal }) => request<TraceRecord>(\`/chat/traces/${traceId}\`, options)`。
   - 复用现有 `send()` 中的 `track(init.signal)` 机制，取消时自动从 `inflight` 移除并抛出 `AbortError`。
2. **权限边界与组件改造（`ChatPage.tsx`）**：
   - 彻底删除 `<TraceLoader />`。
   - 保持 `showTrace && message.traceId` 仅对管理员渲染，普通员工不渲染入口且不触发 `api.chatTrace`。
   - `TraceCollapsible` 改为受控模式：`open={traceOpen}`、`onOpenChange={handleTraceOpenChange}`，默认 `traceOpen = false`。
   - 触发器标题按窄屏规则拆分：`<span className="shrink-0">执行过程</span>` + `<TraceTitle className="min-w-0 truncate">· {message.traceId.slice(0, 8)}</TraceTitle>`，窄屏优先截断轨迹 ID。
3. **组件内状态与缓存**：
   - 状态：`traceOpen: boolean`、`traceStatus: "idle" | "loading" | "loaded" | "error"`、`cachedSteps: TraceStep[] | null`（`null` 表示未加载，`[]` 表示已加载且为空）。
   - Refs：`traceAbortRef`（持有当前在途 `AbortController`）、`traceTriggerRef`（指向 `TraceCollapsibleTrigger` 按钮）、`traceErrorBoxRef`（指向失败提示与重试容器）。
   - 有效步骤：`const resolvedSteps = message.steps.length > 0 ? message.steps : cachedSteps;`。
4. **交互与并发防重策略**：
   - **首次展开（`nextOpen === true`）**：
     - 若 `resolvedSteps !== null`（消息自带步骤或已缓存，含 `[]`）：直接展示，不发请求。
     - 若 `traceAbortRef.current !== null`（已有在途请求，例如加载中折叠后再次展开或快速连续点击）：直接复用该在途请求，展示加载态，不并发重复请求。
     - 若 `traceStatus === "error"`：保持当前失败状态，等待用户手动点击「重试」。
     - 否则（`traceStatus === "idle"`）：调用 `loadTrace()` 发起请求。
   - **折叠（`nextOpen === false`）**：
     - 仅设置 `traceOpen = false`，**不中止**同消息同轨迹的在途请求，也不重置已缓存结果或失败态（满足 `design.md`「加载中可折叠，再展开复用同一在途结果；收起保留失败态」）。
   - **成功与失败处理**：
     - 成功：校验 `!controller.signal.aborted && traceAbortRef.current === controller` 后，写入 `setCachedSteps(record.steps)`（含空数组 `[]`）并置 `traceStatus = "loaded"`。
     - 失败：若属于 `AbortError`、`controller.signal.aborted` 或 `ApiError("请求已取消。")`，静默忽略不改状态不弹错；其余错误置 `traceStatus = "error"`（**不调用 `notifyError` 弹窗**），在展开区展示内联错误文案 `"执行过程加载失败。"` 与 `Button (variant="link", size="xs")`「重试」按钮。
     - 空步骤：`resolvedSteps.length === 0` 时展示 `<p role="status" className="text-xs text-muted-foreground">暂无执行步骤。</p>`，不重复请求。
   - **生命周期中止与重置**：
     - `useEffect` 监听 `[message.traceId]`：当 `message.traceId` 变化时，中止旧 `traceAbortRef`，重置 `traceOpen = false`、按 `message.steps.length > 0` 重置 `cachedSteps` 与 `traceStatus`；清理函数在 `traceId` 变化、切换会话或组件卸载时立即调用 `traceAbortRef.current?.abort()` 并清空 ref。

---

### 4. 装饰性静态细光标、无障碍、`prefers-reduced-motion` 与焦点管理

1. **装饰性静态细光标**：
   - 仅当 `isReleasing && Boolean(message.content)` 时为包裹 `<Markdown>` 的容器设置 `data-releasing=""`。
   - 通过纯 CSS `::after` 伪元素绘制 `2px × 0.95em`、`bg-muted-foreground` 的静态细光标（不闪烁、不进入 DOM 文本/引用/代码块/剪贴板）：
     - 末尾为行内流块（`p`、`h1`–`h4`、`ul`/`ol > li:last-child` 及松散列表 `li:last-child > p:last-child`）：在末尾元素上追加行内 `::after`（`inline-block ms-[0.2em] align-[-0.12em]`）。
     - 末尾为块级元素（`pre`、包裹 `table` 的 `div`、`blockquote`、`hr`）：通过 `:has(>div>:last-child:is(pre,div,blockquote,hr))` 在外层容器底部左侧追加独立块级 `::after`（`block mt-1.5`），避免覆盖代码块或表格内容。
2. **辅助技术与状态播报**：
   - 在 `ChatPage` 内增加单一 `<div className="sr-only" role="status" aria-live="polite">{statusAnnouncement}</div>`，仅在状态切换（思考中 / 开始显示 / 已完成 / 已停止）时更新，不在每一拍字符追加时高频播报。
   - 展开区加载态容器使用 `role="status"`，内嵌 `<Spinner aria-hidden="true" role={undefined} className="motion-reduce:animate-none" />` 与可读文本 `"加载中…"`；错误提示使用 `role="alert"`。
3. **焦点管理**：
   - 停止或自然完成导致「停止」按钮卸载时，若 `document.activeElement === stopButtonRef.current`，将焦点移回 `inputRef.current?.focus()`；用户在页面其他位置时不抢夺焦点。
   - 点击「重试」按钮触发重新加载时，若 `traceErrorBoxRef.current?.contains(document.activeElement)`，在按钮随加载态移除前将焦点归还 `traceTriggerRef.current?.focus()`；异步加载完成时不主动改变焦点。
4. **减少动态效果（`prefers-reduced-motion`）**：
   - 首字等待 `<LoaderCircle>` 添加 `motion-reduce:animate-none`。
   - 展开区加载 `<Spinner>` 添加 `motion-reduce:animate-none`。
   - `TraceCollapsible` 添加 `[&_[data-slot=trace-collapsible-content]]:motion-reduce:animate-none [&_[data-slot=trace-collapsible-content]]:motion-reduce:duration-0`，`TraceCollapsibleTrigger` 添加 `motion-reduce:[&_svg]:transition-none`。
   - 静态细光标与可停止的打字机缓释节奏在减少动态效果模式下保持不变。

---

## 三、验收标准（AC）验证矩阵

由于本次按 Spec 约束不新增前端测试框架依赖，采用「静态检查/构建 + 真实前后端浏览器联调与 DevTools 验证 + `git diff` 审计」覆盖全部 AC：

| AC | 验证方式与具体检查步骤 | 通过判据 |
| --- | --- | --- |
| **AC-1**（大段单帧缓释与「停止」中断） | 启动前后端进入 `/chat`：(1) 提问命中高风险关键词（如含「报销」或「比例」）；(2) 提问触发固定回复分支（如超范围拒答）。观察正文逐拍平滑出现、末尾带静态细光标；待 Network SSE 收到 `done` 且文本仍在缓释时点击「停止」；再重测一次等待自然完成。 | 不再整段瞬间弹出；`done` 到达不覆盖未播完正文；点击「停止」后立即停在当前前缀（空正文时显示「（已停止生成）」）、光标消失、不被全文覆盖、输入框恢复可发送；自然完成后光标消失且引用/耗时/用量/执行过程统一落定。 |
| **AC-2**（普通实时流与历史加载无回退） | (1) 发送普通非高风险问题与寒暄（如「你好」），观察流式到达；(2) 刷新页面及从侧栏切换回历史会话。 | 普通流短 token（`< 24` 字）直通实时渲染，无额外延迟或卡顿；历史消息直接静态全量呈现，不重放打字机动画。 |
| **AC-3**（「执行过程」首次展开自动加载，无「加载详情」按钮） | 管理员账号登录 `/chat`，分别对新生成回答和刷新/切回的历史回答首次点击「执行过程」。 | 展开区立即显示 `Spinner` + 「加载中…」并自动发出 `GET /chat/traces/{traceId}`，完成后直接渲染 `<StepTimeline />`；页面不再存在「加载详情」按钮。 |
| **AC-4**（缓存复用、空步骤与失败重试） | (1) 对 AC-3 已加载消息反复折叠/展开，并测试加载中折叠再展开与快速连点；(2) DevTools 拦截 `/chat/traces/*` 返回 `500` 后展开另一条消息，收起再展开确认保留失败态，撤除拦截后点击「重试」；(3) 对空步骤轨迹（或 mock 空 `steps: []`）反复折叠/展开。 | 成功加载后 Network 不再重复请求同一 `traceId`；快速连点/加载中折叠再展开仅 1 个在途请求；失败时仅展开区展示内联错误与「重试」（无全局错误 toast），重试后正常展示时间线；空数组缓存后显示「暂无执行步骤。」且不重复请求。 |
| **AC-5**（权限边界不回退） | 使用普通员工（`employee`）账号登录 `/chat`，查看新回答与历史回答并观察 DevTools Network。 | 页面不渲染「执行过程」入口，Network 无任何 `/chat/traces/*` 请求。 |
| **AC-6**（异常与生命周期清理无串台） | (1) 大段缓释中切换至另一会话、点击「新对话」、或模拟 `reset`/断流；(2) 首轮在 `/chat` 发送大段回答，观察 `meta` 跳转到 `/chat/<id>` 时缓释是否持续；(3) DevTools 限速 `GET /chat/traces/*`，在加载中切换会话或离开页面。 | 切会话/新对话/异常时定时器立即清理，新视图无旧内容串台且控制台无报错；首轮 `meta` 路由绑定同一会话时缓释不中断；加载中切走时 trace 请求在 Network 显示 `canceled`，无控制台报错、无错误弹窗与状态串台。 |
| **AC-7**（改动边界核对） | 执行 `git diff --stat main...HEAD`（或工作区 `git status` / `git diff`）审查改动范围。 | `backend/` 下无任何改动，`frontend/package.json` 的 `devDependencies` 无新增，仅改动计划内的前端文件。 |
| **AC-8**（前端代码检查与构建全绿） | 在 `frontend/` 执行 `npm run lint && npm run typecheck && npm run build`。 | 三条命令全部退出码为 `0`，无新增 lint/TS 报错。 |
