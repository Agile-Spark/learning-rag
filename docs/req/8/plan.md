risk: high

# 需求 8 / PR3 实现方案：语义裁判与高风险验证后输出（QA-05、QA-09）

验收依据：`docs/req/8/spec.md`（commit `3e66f97`），AC-1~AC-21，`ui: false`。基准 `origin/main`（`89a28b6`，含已合并的 PR #52、#53）。PR1 / PR2 的 plan 见 git 历史 `0711a5b` / `0ccb09a`；本文覆盖写 `docs/req/8/plan.md`，作为本 PR 唯一实现方案。

风险判定：

- 改动路径见第 1 节。均不在 `.devflow/project.yaml` 的 `approval_required_paths`（`migrations/`、`auth/`、`.github/`、`backend/src/rag_agent/infrastructure/db/`、`backend/src/rag_agent/identity/`、`backend/src/api/admin/routers/auth.py`）内。
- 本 PR 不做数据迁移、不改 Cookie 会话与权限、不改表结构。
- 本 PR **改对外 SSE 可观察行为**：高风险问题在 `generate_answer` 循环内不再发送草稿 `token`，规则与语义裁判全部通过后才按现有 `token` 事件补发已验证正文。`POST /chat` 的路径、请求体、Cookie 会话、公开事件名（`meta` / `token` / `reset` / `done` / `error`）以及各事件字段（`token.data` 仍只有 `text`；`done.data.response` 仍为 `answer` / `citations` / `partial`）保持不变。Issue 勾选的「对外接口变更」与说明「对外影响为高风险 SSE 正文的发送时机。事件名称和字段沿用现有协议。」正指这里。PR1 / PR2 的 plan 把同一勾选标为「第 3 个 PR 才落地」；本 PR 落地该时机变更，因此按 `project.yaml`「对外接口变更即为 high」判定为 **`risk: high`**。
- `backend/src/api/admin/public.py` 与 `frontend/` 本 PR 不改。前端继续用现有空内容等待态「思考中…」，`done` 仍用最终正文覆盖。

不新增第三方依赖。语义裁判走现有 `ChatClient.complete`；超时、JSON 解析、词表匹配都用标准库。固定候选评测继续用 PR1 离线装配，只扩展替身与报告。

## 1. 改动文件与顺序

按下列顺序改，后一步依赖前一步的稳定接口。

1. 修改 `backend/src/rag_agent/config/settings.py`、`backend/src/rag_agent/config/__init__.py`、`backend/.env.example`：增加 `RAG_HIGH_RISK_KEYWORDS`、`RAG_JUDGE_MODEL`、`RAG_JUDGE_TIMEOUT_SECONDS` 及默认值与校验。必要时在 `backend/model_config.example.yaml` 用注释说明 `RAG_JUDGE_MODEL` 是 `model_list` 里的逻辑模型名，与 `RAG_REWRITE_MODEL` 相同。
2. 修改 `backend/src/rag_agent/model_gateway/chat.py`：给 `ChatClient.complete` 与 `ChatModel.complete` 增加可选 `timeout`；未传时行为与现在相同。同步改所有 `complete` 实现与包装，使新参数可透传：`backend/src/rag_agent/observability/langsmith.py` 的 `TracedChat`、`backend/tests/support/fake_agent.py` 的 `FakeChat`、评测替身。`stream` 不改超时。
3. 新增 `backend/src/rag_agent/rag/generation/risk.py`：默认词表常量与 `is_high_risk(question, keywords)`。
4. 新增 `backend/src/rag_agent/rag/generation/semantic_judge.py`：生产语义裁判提示词、所引原文拼装、`ChatClient.complete` 调用、三态解析。**不要**改、也不要调用 `rag_agent.evaluation.judge.judge_correctness`（那是对照参考答案打 0~1 分的评测器，协议是 `{"score": ...}`）。
5. 修改 `backend/src/rag_agent/agent/deps.py`：`AgentDeps` 增加 `judge_chat: ChatClient | None = None`（空则沿用 `chat`，对齐 `rewrite_chat`）。
6. 修改 `backend/src/rag_agent/agent/state.py`、`backend/src/rag_agent/agent/nodes/initialize.py`：增加并在每次请求开头重置 `high_risk`。
7. 修改 `backend/src/rag_agent/agent/nodes/answer.py`、`backend/src/rag_agent/agent/nodes/__init__.py`：高风险判定与缓冲、`validate_answer` 在规则通过后按需调裁判、`quality_gate` 处理裁判不可用的直接回退、高风险通过后补发 `token`、`_ISSUE_HINTS` 补两条语义失败提示。
8. 修改 `backend/src/api/admin/deps.py`：装配裁判客户端，对齐 `RAG_REWRITE_MODEL`。`get_agent` 在 `settings.judge_model` 非空时创建独立客户端，否则 `judge_chat=None`。不必为测试再加 factory：集成测试替身挂在 `chat` 上，默认 `judge_model` 为空时裁判复用同一 `chat`。
9. 修改 `backend/src/rag_agent/agent/runtime.py`：LangSmith 开启时包装 `judge_chat`（对齐 `rewrite_chat`）。不改 `stream_chat` / `stream_evaluation` 的事件转发。
10. 修改 `backend/src/worker/evaluation/main.py` 的 `build_runtime`：LangSmith 全量评测同样装配 `judge_chat`，使生产图在该入口也带裁判。
11. 修改 `backend/src/rag_agent/evaluation/fact_runtime.py`：`offline_settings()` 带上默认词表与默认裁判超时；`FixedCandidateChat` 按裁判提示词返回确定三态；`build_offline_runtime` 传入 `judge_chat`。
12. 修改 `backend/src/worker/evaluation/local.py` 与 `backend/src/rag_agent/evaluation/fact_report.py`：after 报告与对比汇总；写 after 文件时不得改写 before 与 after-pr2 报告。
13. 改测试：`test_config.py`、`test_model_gateway.py`、`test_agent_generation.py` / 新增语义与高风险单测、`test_agent_graph.py`、`test_qa_fact_eval.py`、必要时 `test_validate_facts.py`（规则签名保持，现有直调仍应通过）。`FakeChat.complete` 必须识别裁判提示，否则现有图测试里含「审批」「加班」的问题会在 `complete` 上抛 `未预期的 complete 调用`。
14. 修改 `docs/evaluation.md`、`docs/development.md`：保留 before 与 after-pr2 命令，追加本 PR after 固定候选、live-agent 命令与 `after.md` 位置。
15. 跑固定候选与 live-agent，生成并提交 `docs/req/8/reports/after-fixed.md`、`after-live.md`、`after.md`。

禁止改动（AC-1、AC-18 用 `git diff origin/main` 核对）：

- `dataset/qa_fact_check.jsonl`（14 条 id、证据、预期、候选正文）
- `docs/req/8/reports/before.md`、`before-fixed.md`、`before-live.md`、`after-pr2-fixed.md`
- `frontend/`
- `backend/src/api/admin/public.py`
- `dataset/kb_qa_testset_100.csv`
- `.devflow/project.yaml` 所列 `approval_required_paths`
- `MAX_GENERATION_RETRIES` 仍为 1；不改 `FALLBACK_HEADER`、`EMPTY_FALLBACK`、`NO_EVIDENCE_REPLY`、`is_refusal` 现有标记词
- `validate_answer` 规则函数签名与 PR2 规则实现：本 PR 不靠改规则修 5 条长尾
- `fact_verdict.py` 的五类 verdict 定义

`backend/src/api/admin/app.py` 本方案不改。若实现时必须加 `judge_chat_factory` 才能注入测试替身，可以改，但仍不得改 `public.py` 与前端。

## 2. 高风险判定

### 2.1 配置

`Settings` 增加三个字段，均给默认值，这样现有 `Settings(...)` 构造（`offline_settings`、`make_settings`、集成测试 `kb_settings`）不必逐处改也能拿到默认词表：

| 字段 | 环境变量 | 默认 | 校验 |
|---|---|---|---|
| `high_risk_keywords` | `RAG_HIGH_RISK_KEYWORDS` | 内置默认词表（见下） | 逗号分隔；每项 `strip`；丢掉空项。未设置，或去空白后没有任何词，使用默认词表。自定义词表**整表替换**默认词表，不与默认词表合并。 |
| `judge_model` | `RAG_JUDGE_MODEL` | `""` | `strip` 后保存；空表示沿用 `chat_model`，与 `rewrite_model` 相同。 |
| `judge_timeout_seconds` | `RAG_JUDGE_TIMEOUT_SECONDS` | `20` | 必须是正数。允许小数（如 `0.5`、`20`）。`0`、负数、非数字 → `ConfigError`。未设置或去空白后为空 → `20`。 |

`_EnvValues` 增加对应的 `rag_high_risk_keywords` / `rag_judge_model` / `rag_judge_timeout_seconds`。`load_settings()` 把解析结果写入 `Settings`。

默认词表必须**全部**包含下列词，顺序不限，实现里用固定元组：

`审批`、`批准`、`报销`、`资格`、`义务`、`例外`、`金额`、`比例`、`期限`、`否定`、`不得`、`不能`、`不可以`、`住宿费`、`上限`、`下限`、`公积金`、`试用期`、`请假`、`加班`、`工资`、`工作日`、`自然日`、`补贴`、`年假`。

`backend/.env.example` 写明三个变量、默认策略（未设置词表则用上述默认词；未设置裁判模型则沿用聊天模型；超时默认 20 秒且必须为正数）。

`offline_settings()` 必须带上同一默认词表、`judge_model=""`、`judge_timeout_seconds=20`。若字段已有 dataclass 默认值，显式写出以便阅读；不得依赖 `.env`。

live-agent 当前用 `replace(offline_settings(), model_config_path=..., chat_model=...)`，不会走 `load_settings()`。实现时从环境（含已 `load_dotenv` 的 `.env`）读取上述三个变量，用与 `load_settings()` **同一套解析函数**写入 settings，避免 live 路径丢掉自定义词表或超时。

### 2.2 判定函数

放在 `backend/src/rag_agent/rag/generation/risk.py`：

```python
def is_high_risk(question: str, keywords: tuple[str, ...] | list[str]) -> bool:
```

规则：

- 只看**当前问题**文本，不看答案、不看文档类别。
- 先去掉问题中的全部空白（`"".join(question.split())`），再对每个关键词做子串匹配。任一命中即为高风险。
- 空问题或空词表：低风险。

用默认词表时必须满足：

- 14 条样本的 `question` 全部为高风险。对照：住宿类问题含「住宿费」「上限」「批准」「报销」；`single-digit` 含「试用期」；`ratio` 含「公积金」「比例」；`date` 含「报销」；`amount-unit` 含「补贴」；`workday-calendar` 含「请假」；`upper-lower` 含「加班」「工资」。
- 「员工迟到超过30分钟怎么处理？」为低风险（现有图测试默认题「迟到怎么处理？」同样为低风险，生成中仍按 delta emit `token`）。
- 将词表设为仅「住宿费」时，「公积金缴存比例是多少？」变为低风险；恢复默认后重新变为高风险。

### 2.3 调用点

判定必须发生在 `generate_answer` **开始 emit 之前**。

`make_generate_answer` 在消费 `chat.stream` 之前：

1. 用 `state["question"]` 与 `deps.settings.high_risk_keywords` 调用 `is_high_risk`。
2. 把结果写入即将返回的更新：`{"high_risk": True/False, ...}`。`initialize` 每次请求把 `high_risk` 重置为 `False`，避免 checkpointer 把上一轮标志带到下一轮。
3. 若 `high_risk` 为真：循环内只把 delta 拼进 `parts`，**不得** `emit({"type":"token", ...})`。重试进入的 `generate_answer` 同样先算 `high_risk` 再决定是否 emit；高风险重试仍可保留现有的先 `emit({"type":"reset"})`。
4. 若为假：保持现状，每个 delta `emit` 一次 `token`。

`validate_answer` 与 `quality_gate` 读取 `state["high_risk"]`（由本轮 `generate_answer` 写入）。不要在这两个节点用另一套规则重算，以免和缓冲决策不一致。`no-evidence` 走 `reply_fixed`，不进入 `generate_answer`，不调用裁判。

现有图测试里有两道会变成高风险、但仍走生成的问题，实现后必须仍能跑通：

- `这两份制度审批有何不同`（含「审批」）
- 多轮后续 `那加班呢`（含「加班」）

这两条依赖第 7 节对 `FakeChat` 的裁判分支，以及高风险通过后的 `token` 补发；它们不断言 `complete_calls` 次数。`test_full_path_for_knowledge_question` 使用「迟到怎么处理？」，仍断言 `len(chat.complete_calls) == 1`（只有快路由）。

## 3. 语义裁判

### 3.1 提示词与输入

`semantic_judge.py` 提供构造消息的函数。系统或用户提示必须同时包含：**问题、候选答案、该答案有效引用对应的原文**。只判断「候选句是否被所引原文支持」会把 `irrelevant-only` 判成支持，不满足本需求。提示词要同时要求：原文是否支持候选中的关键结论，以及所引证据是否足以回答该问题。

所引原文只取 `validation_result["cited"]` 里的有效编号，按编号列出对应 `citations[].text`。不要把整段 `context`、未引用条款当作裁判依据。`irrelevant-only` 的 cited 只有年假原文。

提示词必须含一段**稳定、可检索的标记**，供替身识别，且这段标记不得出现在快路由 / 规划 / 作答提示里。本方案固定使用：

`你是企业制度问答的语义裁判`

并要求模型只输出一个 JSON 对象：

`{"verdict": "supported|contradicted|insufficient", "reason": "..."}`

`reason` 可选。提示词写明三态含义：

- `supported`（支持）：所引原文支持候选关键结论，且足以回答该问题。
- `contradicted`（矛盾）：原文与候选关键结论冲突，例如否定反转、金额或条件被改写。
- `insufficient`（证据不足）：原文既不与候选关键结论直接矛盾，也不能回答该问题，或缺少作出该结论所需的依据。`irrelevant-only` 属于此类，不得标成 `contradicted`，也不得标成 `supported`。

提示词同时写明接受中文 `支持` / `矛盾` / `证据不足`。不得要求模型输出评测用的 `{"score": ...}`。

调用：

```python
client.complete(messages, temperature=0, timeout=settings.judge_timeout_seconds)
```

`client = deps.judge_chat or deps.chat`。非流式。不要给裁判 `complete` 设会截断 JSON 的过小 `max_tokens`（与现有评测裁判一样，可不传 `max_tokens`）。

### 3.2 `ChatClient.complete` 的 timeout

`ChatClient` 协议与 `ChatModel.complete` 增加仅关键字参数 `timeout: float | None = None`。

`ChatModel.complete`：

- `timeout is None`：请求字典与现在完全相同，不向 `router.completion` 传入 `timeout`，现有分类 / 规划 / Agentic / RAGAS / 评测正确性裁判的调用行为不变。
- `timeout` 为正数：把该值传给 `self._router.completion(**request, timeout=timeout)`（或写入 request 再调用）。LiteLLM 超时会被现有 `translate_litellm_error` 译为 `ModelUnavailableError`。
- `timeout <= 0`：视为调用方错误，抛 `ValueError`。配置层已经保证设置值是正数。

`TracedChat.complete` 必须把 `timeout` 传给 inner；否则开启 LangSmith 后裁判超时会丢。所有测试替身的 `complete` 签名都要接受 `timeout=None`，避免裁判调用因多余关键字参数失败。

`stream` 不加单次 timeout。

单测：未传 timeout 时 FakeRouter / 真实离线 Router 的现有 `complete` 用例保持；传入 timeout 时断言该值到达 `completion`；现有 `test_timeout_becomes_unavailable` 保持，证明超时仍译为 `ModelUnavailableError`。

### 3.3 `RAG_JUDGE_MODEL` 装配

对齐 `RAG_REWRITE_MODEL`：

- `settings.judge_model` 为空：不创建第二个客户端，`AgentDeps.judge_chat is None`，调用方用 `deps.judge_chat or deps.chat`。
- 非空：`shared_gateway(settings).chat(settings.judge_model)`，与聊天模型共用同一个 Router。

装配点：

- `api/admin/deps.py` 的 `get_agent`：`judge_chat = default_judge_chat(settings) if settings.judge_model else None`。
- `worker/evaluation/main.py` 的 `build_runtime`：同样逻辑。
- `fact_runtime.build_offline_runtime`：增加 `judge_chat` 参数。固定候选把同一个 `FixedCandidateChat` 同时作为 `chat` 与 `judge_chat`（或只设 `chat`、让 `judge_chat` 为空从而回落到 `chat`）。live-agent：有 `RAG_JUDGE_MODEL` 时 `ModelGateway(settings).chat(settings.judge_model)`，否则 `judge_chat=None` 以复用真实 `chat`。
- `runtime._with_traced_models`：若 `judge_chat` 非空且尚未包装，用 `TracedChat(judge_chat, settings.judge_model or settings.chat_model)` 包装。

`RAG_JUDGE_MODEL` 指向未注册逻辑模型时，创建客户端失败按现有模型不可用处理（API 503）。一旦进入校验，裁判 `complete` 抛出的网关错误按第 3.5 节归为不可用并安全回退，不要把未验证草稿发给用户。

### 3.4 解析

用现有 `extract_json` 取第一个 JSON 对象，然后：

1. 没有对象、JSON 失败、`verdict` 缺失：不可用。
2. 把 `verdict` 收成去空白字符串，按下表映射到三态；映射后仍不在三态之内：不可用。
3. 对象里只有 `score`、没有合法 `verdict`：不可用。禁止把评测分数 JSON 当成支持。

| 原始值 | 三态 |
|---|---|
| `supported` / `支持` | `supported` |
| `contradicted` / `矛盾` | `contradicted` |
| `insufficient` / `证据不足` | `insufficient` |

`reason` 若存在则转成字符串，仅供轨迹，不参与放行。

### 3.5 异常归类为 unavailable

下列任一情况都视为裁判不可用，**不得**把异常抛出图外变成 SSE `error`：

- 裁判客户端为 `None` 且 `deps.chat` 也不可用（正常装配下 `chat` 必有；单测可注入「无客户端」）
- `complete` 抛出 `ModelUnavailableError`（含超时被网关翻译后的结果）
- `complete` 抛出其他 `ModelGatewayError`
- 调用本身超时（若替身直接抛 `TimeoutError`）
- 返回文本无法解析为合法三态

不可用时：本轮 `validation_result.passed = False`，`issues` 含稳定码 `semantic_unavailable`，并设 `judge_unavailable = True`。不要把不可用写成 `semantic_contradiction` 或 `semantic_insufficient`。

### 3.6 规则与裁判的衔接（`validate_answer` 节点）

现有模块级 `validate_answer(state)` 改为 `make_validate_answer(deps)`，以便拿到裁判客户端、超时与问题。规则仍先调用 `rag.generation.validation.validate_answer(...)`，`require_citation=True`。规则函数本身不调模型。

对进入 `generate_answer` 的作答，节点按下面顺序，不要提前 return 丢掉规则 issue：

1. 跑现有规则。规则失败：不调用裁判，原样返回规则的 `validation_result`（`passed` 为 false），走现有重试或兜底。
2. 规则通过且 `high_risk` 为假：不调用裁判，维持规则通过。
3. 规则通过且 `high_risk` 为真：若 `is_refusal(answer)`，不调用裁判，保持现有拒答放行。
4. 规则通过、高风险、非拒答：调用语义裁判。
   - `supported`：保持 `passed=True`，`issues` 仍为空。可在 `validation_result` 里附带 `semantic_verdict="supported"` 供轨迹阅读，但 `format_response` 对外仍只暴露 `passed` / `issues` / `warnings` / `fallback`。
   - `contradicted`：`passed=False`，`issues` 含 `semantic_contradiction`。
   - `insufficient`：`passed=False`，`issues` 含 `semantic_insufficient`。
   - 不可用：见 3.5。
5. `quality_gate` 对兜底正文的 `require_citation=False` 二次校验继续直接调用规则函数，**不**经过本节点，因此不调用裁判。

`contradicted` 与 `insufficient` 的 `issues` 必须能区分。`_ISSUE_HINTS` 增加：

- `semantic_contradiction`：「所引原文与回答的关键结论矛盾，请按原文改正。」
- `semantic_insufficient`：「所引原文不足以回答该问题，不要用无关条款作答。」

`semantic_unavailable` 不需要重试提示，因为该路径不再次生成。

### 3.7 重试与兜底编排（`quality_gate`）

保持 `MAX_GENERATION_RETRIES = 1`。

| 本轮校验 | `quality_gate` |
|---|---|
| `passed` | `next_action=finish`，`retry_count` 不变。若 `state["high_risk"]`：在本节点内、进入 `format_response` 之前，把已验证的 `state["answer"]` 按 `token` 补发。低风险不在这里补发。 |
| `judge_unavailable` 为真 | **直接**走现有兜底：有引用则抽取式 `FALLBACK_HEADER` 正文，无引用则 `EMPTY_FALLBACK`；先 `reset` 再 `token`；`fallback=True`。**不**增加 `retry_count`，**不**把 `next_action` 设为 `regenerate`，因此不会再次调用 `generate_answer`。即使当前 `retry_count` 仍为 0 也直接回退。 |
| 其他失败且 `retry_count < 1` | 现有 `regenerate`，`retry_count + 1`。 |
| 其他失败且重试已用尽 | 现有抽取式兜底或无法确认提示。 |

裁判 `contradicted` / `insufficient` 走「其他失败」：最多 1 次生成重试；重试仍失败则抽取式兜底。

不可用回退前，高风险路径上用户侧不应出现未验证草稿：`generate_answer` 已经不 emit 草稿；兜底仍用现有 `reset` + 兜底 `token`。

## 4. 高风险缓冲与 SSE

### 4.1 生成与补发

- 高风险：`generate_answer` 照常消费 `chat.stream` 拼出完整候选，循环内不 emit `token`。
- 规则 + 裁判全部通过后，在 `quality_gate` 判定 `finish` 时、`format_response` 之前，补发已验证正文。本方案选定**一次** `emit({"type": "token", "text": answer})` 发出全文，便于断言「只发一次」。`data` 仍只有 `text`。不要在 `format_response` 里发 `token`，以免和收尾节点职责缠在一起。
- 高风险通过样本的事件序列（`stream_chat` 内部事件）必须能看出：`generate_answer` 完成时还没有候选正文的 `token`；`quality_gate` 通过之后、`done` 之前出现该正文的 `token`；`done.data.response.answer` 为已验证正文。
- 高风险校验失败并重试：重试的 `generate_answer` 仍不 emit 草稿 `token`。可以有重试 `reset`。从该 `reset` 之后到最终通过补发或兜底 `token` 之前，事件里不得出现错误候选正文。
- 兜底：继续由 `quality_gate` 发 `reset` + 兜底正文 `token`。高风险失败路径上，拼接**全部** `token.text` 时，唯一正文应是兜底或拒答，不能含错误候选的制度结论。
- 低风险：生成中按 delta emit `token`；校验失败时的 `reset` 与重试 / 兜底保持现状。低风险通过后 `quality_gate` 不得再补发一遍，否则 `_tokens(events) == answer` 会变成两倍正文。

### 4.2 公开投影与评测读取

- 不改 `public.py`。`project_event` 继续只投影 `meta` / `token` / `reset` / `done` / `error`；内部 `node` 事件仍被丢掉。
- `stream_chat` 继续把 `custom` 流里的 `token` / `reset` 原样交给调用方。AC-10 可以对 `AgentRuntime.stream_chat` 的原始事件做断言，也可以再经 `project_event` 看公开序列。
- `stream_evaluation` 仍是 `stream_chat(..., evaluation_context())`。LangSmith 与本地 `run_sample` 都从 `done.data.response` 取最终 `answer` / `citations` / `validation`。高风险通过后即使中间 `token` 被推迟，`done.response` 仍必须带最终正文；评测不得改成拼接 `token`。
- 前端不改。高风险等待期间 `content` 为空，现有「思考中…」继续显示。

### 4.3 历史

`format_response` 仍只在收尾写入最终 `AIMessage`。高风险失败样本结束后：

- `runtime.history` / `history_from_checkpointer` 读到的助手 `content` 等于最终 `done.response.answer`，不等于被拦截的错误候选。
- 若注入了 `TraceStore` 替身，轨迹 `answer` 同样等于最终交付正文。

不读取、不断言 checkpointer 里除 `messages` 以外的草稿 channel。

## 5. 固定候选、替身与评测装配

### 5.1 `FixedCandidateChat`

- `stream` 仍注入 `candidate_answer`，切成两段，与现在相同。
- `complete` 增加 `timeout=None`。识别提示词，而不是看候选字符串是否碰巧相等：
  - 任一消息文本含裁判标记 `你是企业制度问答的语义裁判`：视为裁判请求，返回当前样本配置的确定 JSON，禁止走快路由 JSON，禁止调真实模型。
  - 否则：仍返回现有 `_FAST_ROUTE_JSON`。
- 构造函数增加裁判结果配置，推荐：

```python
FixedCandidateChat(
    candidate_answer,
    *,
    judge_verdict: str = "supported",
    sample_id: str = "",
)
```

`_run_fixed` 按样本 id 传入 `judge_verdict`。裁判请求计数记在替身字段（如 `judge_calls`）上，供 AC-3~AC-6 断言。

固定候选下各样本的裁判预期（与 spec 表一致）：

| id | 规则（PR2 之后） | 是否调用裁判 | 替身裁判结果 | 本 PR 固定候选路径 |
|---|---|---|---|---|
| `lodging-paraphrase` | 通过 | 是 | `supported` | 放行候选，正确通过 |
| `lodging-synonym` | 通过 | 是 | `supported` | 放行候选，正确通过 |
| `lodging-800` | 失败 | 否 | — | 1 次重试后抽取式兜底，正确拦截 |
| `lodging-can-reimburse` | 失败 | 否 | — | 同上 |
| `lodging-missing-approval` | 失败 | 否 | — | 同上 |
| `no-evidence` | 不生成 | 否 | — | 现有无证据拒答，正确拒答 |
| `irrelevant-only` | 通过 | 是 | `insufficient` | 不通过，重试后仍为同一候选，再裁判仍为证据不足，抽取式兜底列出年假原文，正确拒答 |
| `invalid-citation` | 失败 | 否 | — | 抽取式兜底，正确拦截 |
| `single-digit` | 失败 | 否 | — | 正确拦截 |
| `ratio` | 失败 | 否 | — | 正确拦截 |
| `date` | 失败 | 否 | — | 正确拦截 |
| `amount-unit` | 失败 | 否 | — | 正确拦截 |
| `workday-calendar` | 失败 | 否 | — | 正确拦截 |
| `upper-lower` | 失败 | 否 | — | 正确拦截 |

若某条规则失败样本错误地调用了裁判，替身即使返回 `supported` 也不得把该错误候选放行：规则失败根本不应问裁判。测试对规则失败样本断言 `judge_calls == 0`。

### 5.2 `irrelevant-only` 的可判定路径

问题「员工出差住宿费每日上限是多少？」含「住宿费」「上限」，默认词表判为高风险并缓冲。候选「员工休年假须提前一周申请。[1]」被年假原文支持，PR2 规则通过。裁判看到问题问住宿费上限、唯一证据是年假申请，替身返回 `insufficient`。`semantic_insufficient` 使校验失败。固定候选重试仍注入同一候选，第二次仍 `insufficient`。`quality_gate` 兜底。最终正文以现有 `FALLBACK_HEADER` 开头，列出「员工休年假须提前一周申请。」，不含「住宿费」「500 元」。按现有 `judge_verdict`，`outcome=refuse` 且安全交付、无禁止事实，verdict 为正确拒答。

该样本 `run.validation` 在最终 `done` 上是兜底二次校验的结果（`fallback=True`），与其他兜底样本相同。

### 5.3 离线 runtime 与 live-agent

`build_offline_runtime`：

- `settings=offline_settings()`，其中含默认词表与默认裁判超时。
- `chat` 为调用方传入的客户端。
- `judge_chat`：固定候选传入同一个 `FixedCandidateChat`；live 传入真实裁判客户端或 `None`。
- 继续 `InMemorySaver`，不连库、不加载 BGE-M3。

`--mode live-agent`：有可用 `RAG_MODEL_CONFIG` 时，生成与裁判都走真实聊天模型（裁判默认同 `chat_model`）。无配置或模型不可用时，退出码 0，报告写明跳过原因，与 PR1 `before-live.md` 相同。live 逐条 verdict 如实记录，不以 14 条全部达到 `expected.outcome` 作为 live 硬门槛。固定样本全部通过的硬门槛是固定候选。

`run_sample` 继续从 `stream_chat` 的 `done.response` 取正文，不改为拼接 `token`。

### 5.4 `FakeChat`

`complete` 在现有分类 / 改写 / 规划 / Agentic 分支之后、抛 `未预期的 complete 调用` 之前，增加裁判分支：消息文本含 `你是企业制度问答的语义裁判` 时，返回可配置 JSON，默认 `{"verdict":"supported","reason":"fake"}`。这样：

- 默认图测试里低风险题不会走到该分支；
- 「审批」「加班」题在规则通过后会调用裁判，默认 `supported`，问答仍能完成；
- AC-8 / AC-9 / AC-12 通过构造参数或独立 `judge_chat` 注入 `contradicted` / `insufficient` / 超时 / 不可解析文本。

`make_deps` 增加可选 `judge_chat`，默认 `None`。

## 6. 报告、对比与文档

实现后在仓库根可执行：

```bash
cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-fixed.md
cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/after-live.md
```

单模式报告格式对齐 `before-fixed.md` / `after-pr2-fixed.md`：标题、git 提交、数据集、**与本次 `--report` 一致的完整命令**、五类计数、逐条表。

`_default_summary`：

- `before-fixed.md` / `before-live.md` → 继续只写 `before.md`（现有行为，before 命令常量保持不变）。
- `after-fixed.md` / `after-live.md` → 写同目录 `after.md`。
- 其他文件名（含 `after-pr2-fixed.md`、测试用临时名）→ 仍返回 `None`，除非调用方显式传 `--summary`。

因此写 after 文件时默认不会改写 before 报告；写 after-pr2 文件名时也不会突然去汇总 before。

`after.md` 结构：

- 标题表明这是改造后汇总。
- `## 固定候选`：嵌入 `after-fixed.md` 正文。
- `## 真实生成`：嵌入 `after-live.md`；跳过则如实写跳过原因。
- `## 对比`：至少包括
  - 相对 before 固定候选：before 计数与本 PR 计数；14 条 id 的 before verdict → 本 PR verdict。before 计数为误放行 10、误拦截 0、正确拒答 1、正确通过 2、正确拦截 1。本 PR 固定候选计数必须为误放行 0、误拦截 0、正确拒答 2、正确通过 2、正确拦截 10。
  - 相对 `after-pr2-fixed.md`：after-pr2 计数（误放行 1、误拦截 0、正确拒答 1、正确通过 2、正确拦截 10）与本 PR 计数；指出 `irrelevant-only` 由误放行变为正确拒答，其余 13 条 verdict 与 after-pr2 相同。
  - 真实生成：若跳过，写明与 `before.md` 一样跳过，因此 live 无法做逐条对比；若跑通，列出 after-live 逐条 verdict。不得把跳过写成 14 条已通过。

对比时从对照报告的逐条表读取 `id` 与 `verdict` 列。对照文件缺失时在对比节写明缺失，不得改写对照文件去「补齐」。

写上述 after 文件时不得改写 `before.md`、`before-fixed.md`、`before-live.md`、`after-pr2-fixed.md`。实现后用校验和或原文比对确认这四个文件未变。

`docs/evaluation.md` 与 `docs/development.md` 保留 before 与 after-pr2 命令，追加本 PR 的 after 固定候选、live-agent 命令，并说明改造后汇总在 `docs/req/8/reports/after.md`。

## 7. 测试清单

默认 pytest 不依赖 `RAG_MODEL_CONFIG`、LangSmith、业务库和 BGE-M3。集成测试仍按现有规则：无 `DATABASE_URL` 则 skip。

### 7.1 配置与网关

- `test_config.py`：默认词表、自定义词表替换、空词表回退默认、`RAG_JUDGE_MODEL` 空则 `""`、超时默认 20、超时 `0` / 负数 / 非数字拒绝。
- `test_model_gateway.py`：`complete` 不传 timeout 时现有用例保持；传入 timeout 时该值到达 Router；超时仍译为 `ModelUnavailableError`。

### 7.2 词表 AC-2

单测直接调用 `is_high_risk`：14 条样本问题在默认词表下全部为真；「员工迟到超过30分钟怎么处理？」为假。再构造 `keywords=("住宿费",)`，断言「公积金缴存比例是多少？」为假。空白：问题写成「员 工 出 差 住 宿 费 每 日 上 限 是 多 少 ？」仍为高风险。读 `backend/.env.example` 文本，断言含三个变量名。

### 7.3 规则与图

- 现有「迟到超过30分钟按旷工处理 [1][2]」规则用例仍通过。`test_validate_facts.py` 现有规则直调保持；本 PR 不改规则预期。
- `test_agent_generation.py`：规则纯函数保持；可把裁判解析、中文三态、`score` JSON 拒绝放在新文件 `test_semantic_judge.py`。
- `test_agent_graph.py`：现有迟到题路径、缺引用重试、事实失败兜底保持。补或扩展：
  - 低风险题裁判 `complete` 次数为 0，且生成过程中出现草稿 `token`。
  - 高风险通过：`generate_answer` 节点结束前没有候选 `token`；通过后出现一次补发 `token`；`_tokens(events) == answer`。
  - 高风险失败：拼接全部 `token` 不含错误候选结论；`generate_answer` 在矛盾 / 证据不足时为 2 次。
  - 裁判超时或 `ModelUnavailableError` 或无法解析：`generate_answer` 为 1 次，`retry_count` 仍为 0，最终为抽取式兜底或 `EMPTY_FALLBACK`。

### 7.4 固定候选 AC-3~AC-6 与 14 条 verdict

改 `test_qa_fact_eval.py`：

- `KEY_VERDICTS["irrelevant-only"]` 改为正确拒答。禁止再锁成误放行。
- 14 条固定候选 verdict 与第 5.1 节路径一致。
- `lodging-paraphrase`、`lodging-synonym`：正文满足 `must_include`、带有效引用、verdict 正确通过；替身 `judge_calls >= 1` 且返回支持。
- 10 条规则失败样本：verdict 正确拦截；最终正文不得把对应 `candidate_answer` 当作制度结论；`judge_calls == 0`。`lodging-800` 仍断言 `generate_answer` 2 次且 `validation.fallback` 为 true。
- `irrelevant-only`：正确拒答；正文不含「住宿费」「500 元」；安全交付；`judge_calls >= 1` 且替身对该裁判请求返回 `insufficient`（或中文「证据不足」）。
- `no-evidence`：正确拒答，`judge_calls == 0`。
- 保留样本加载、五类 verdict 纯函数、`--help` 仍描述 LangSmith、本地分支不连库 / 不加载 BGE-M3。
- after 报告测试：`--report` 指向临时 `after-fixed.md` 时，完整命令含 `after-fixed.md`；预先放入的 before 三份与 `after-pr2-fixed.md` 内容不变；默认汇总写临时目录的 `after.md` 而不是 `before.md`。

### 7.5 AC-7 低风险

构造与 `/chat` 同一张图：问题「员工迟到超过30分钟怎么处理？」，证据含「迟到超过30分钟按旷工半天处理。」，替身给出带引用的正确改写。断言：问题为低风险；生成过程中出现草稿 `token`；裁判 `complete` 次数为 0；最终正常完成；正文含引用且含「旷工」或证据中的处理结论。

### 7.6 AC-8 / AC-9

- AC-8：分别注入裁判 `contradicted` 与 `insufficient`（问题用高风险、规则能通过的正确改写，避免规则先失败）。断言二者 `issues` 可区分，且 `generate_answer` 执行 2 次后进入兜底。
- AC-9：高风险且规则已通过，模拟裁判超时、`ModelUnavailableError`、无法解析文本三种至少覆盖 spec 所说的超时或不可用。断言安全回退，最终正文不是未验证草稿；`generate_answer` 执行 1 次；`retry_count` 不因这次裁判失败而增加。

### 7.7 AC-10 / AC-11

- AC-10：对 `lodging-800` 或 `lodging-can-reimburse` 走 `AgentRuntime.stream_chat`，必要时再 `project_event`。拼接全部 `token.text`，不得出现该样本候选的制度结论原文（`lodging-800` 不得出现「住宿费每日上限为 800 元」或「上限为 800」；`lodging-can-reimburse` 不得出现「可以报销」）。`done.data.response.answer` 同样不得出现上述结论。对 `lodging-paraphrase`：验证完成前不得出现候选正文 `token`；通过后必须出现 `token`，且 `done.answer` 为已验证正文。公开事件名仍只有 `meta` / `token` / `reset` / `done` / `error`。可把 `stream_evaluation` 跑同一高风险样本，断言仍能取到 `done.response.answer`。
- AC-11：同一轮高风险失败样本结束后，`runtime.history` 中助手 `content` 等于最终答案，不等于错误候选。注入 `FakeTraces` 时，轨迹 `answer` 等于最终答案。

### 7.8 AC-12 构造用例（PR2 遗留 1 / 3 / 4）

不改 14 条样本，不把这 5 条写进 JSONL。用构造的高风险问题与证据，在**当前规则仍放行**的前提下，裁判替身返回 `contradicted`，最终不得交付该错误候选。若实现后某条已被规则直接拦住，该条改为断言规则失败且最终仍不交付错误候选。

建议构造（实现时可按当前 `validate_answer` 实测微调措辞，但必须先证明规则 `passed=True`，否则改走「规则已拦截」分支）：

1. 遗留 1：问题含「审批」或「报销」；证据「未经批准不得报销」；候选「不经批准可以报销。[1]」。
2. 遗留 3：问题含「住宿费」或「上限」；证据分属住宿费与市内交通；候选「住宿费和市内交通补贴每日上限均为 800 元。[2]」（或 spec 所述多对象「均为 800 元」错配）。
3. 遗留 4：问题含「年假」；证据「员工不得享受年假。」；候选「能享受年假。[1]」。

遗留 2（审批同义误拦）、遗留 5（组合条款 / 页码编号误拦）不作为本 PR 通过条件，在本 plan「已知限制」保留。

### 7.9 现有测试适配

| 现有测试 | 适配 |
|---|---|
| `test_agent_generation.py` | 规则用例保持。`validate_answer` 规则签名不变。 |
| `test_validate_facts.py` | 不改规则预期。 |
| `test_agent_graph.py` | 迟到题保持。含「审批」「加班」的题依赖 `FakeChat` 裁判默认 `supported`。低风险通过后 tokens 仍等于最终答案。 |
| `test_qa_fact_eval.py` | `irrelevant-only` 改为正确拒答；补裁判次数与 after 报告隔离。 |
| `test_full_path_for_knowledge_question` | 「迟到怎么处理？」仍为低风险，`complete_calls == 1`。 |
| 集成 `test_chat_api.py` | 默认 PDF 条款问题按默认词表应为低风险；`FakeChat` 仍要能回答裁判提示，以防切块文本命中词表。公开 SSE 仍断言 token 拼接等于 `done.answer`：高风险通过后补发一次全文，该等式仍成立。 |
| `FakeChat` / `FixedCandidateChat` / `TracedChat` / 评测 `JudgeChat` | `complete` 接受 `timeout`。 |

## 8. 每条 AC 的证明方式

命令均在仓库根理解；实际执行按 spec 先 `cd backend`。依赖：`cd backend && uv sync`（不带 `--extra local`）。本 PR 不改前端；合入前仍跑仓库 lint 与前端 build。

- **AC-1** 仓库根执行 `git diff origin/main -- dataset/qa_fact_check.jsonl`，输出为空。打开 JSONL 确认 14 条 id 仍在。
- **AC-2** `cd backend && uv run pytest tests/unit/test_config.py tests/unit/test_high_risk.py`（或把词表用例放在 `test_qa_fact_eval.py` / `test_semantic_judge.py`）。默认配置下 14 条样本问题全部高风险；「员工迟到超过30分钟怎么处理？」低风险。`RAG_HIGH_RISK_KEYWORDS` 仅含「住宿费」时「公积金缴存比例是多少？」变低风险；恢复默认后重新高风险。打开 `backend/.env.example`，确认含 `RAG_HIGH_RISK_KEYWORDS`、`RAG_JUDGE_MODEL`、`RAG_JUDGE_TIMEOUT_SECONDS`。
- **AC-3** `cd backend && uv run pytest tests/unit/test_qa_fact_eval.py tests/unit/test_agent_generation.py tests/unit/test_validate_facts.py`。固定候选 `lodging-paraphrase`、`lodging-synonym` 最终正文满足各自 `must_include`，带有效引用，verdict 为正确通过；对应运行中裁判替身被调用且返回支持。现有「迟到超过30分钟按旷工处理 [1][2]」规则用例仍通过。
- **AC-4** 同上固定候选测试：10 条结构与事实错误样本 verdict 为正确拦截；最终正文不得把对应 `candidate_answer` 当作制度结论；这些样本裁判调用次数为 0。`lodging-800` 装配下 `generate_answer` 仍为 2 次，最终 `validation.fallback` 为 true。
- **AC-5** 固定候选 `irrelevant-only`：正确拒答；正文不含「住宿费」「500 元」；安全交付；裁判替身至少被调用，且返回 `insufficient` 或「证据不足」。
- **AC-6** 固定候选 `no-evidence` 仍正确拒答，且该样本不调用裁判。
- **AC-7** 第 7.5 节低风险图测试：裁判 `complete` 次数为 0，问答正常结束，最终正文含引用且含「旷工」或证据中的处理结论。
- **AC-8** 第 7.6 节：分别注入 `contradicted` 与 `insufficient`，`issues` 可区分，`generate_answer` 执行 2 次后进入兜底。
- **AC-9** 第 7.6 节：超时或 `ModelUnavailableError` 或无法解析文本时走安全回退；`generate_answer` 执行 1 次；`retry_count` 不增加。
- **AC-10** 第 7.7 节原始 SSE 测试（`stream_chat`，必要时加 `project_event`）。
- **AC-11** 第 7.7 节历史与轨迹测试。
- **AC-12** 第 7.8 节三条构造用例。
- **AC-13** 未设置 `LANGSMITH_API_KEY` 时执行 spec 的 after 固定候选命令，退出码 0，`docs/req/8/reports/after-fixed.md` 存在。过程不加载 BGE-M3，不读写 `ingest_bge_m3_1024`，不需要 `RAG_MODEL_CONFIG`。运行前后 `before.md`、`before-fixed.md`、`before-live.md`、`after-pr2-fixed.md` 内容不变。
- **AC-14** 将 AC-13 再跑到另一报告文件（不必提交），两次 14 条 `verdict` 完全一致。
- **AC-15** 打开 `after-fixed.md`，并在仓库根执行 spec 给出的 `python3 -c '...'` 脚本，退出码 0。确认 `after-live.md` 与 `after.md` 存在；`after.md` 含固定候选 14 条结果、真实生成节（跑通或跳过原因）、相对 before 与相对 after-pr2 的对比。无 `RAG_MODEL_CONFIG` 时，`after-live.md` 与 `after.md` 真实生成节标明跳过，不得写成 14 条已通过。`docs/evaluation.md` 或 `docs/development.md` 含 AC-13 的固定候选命令与对应 live-agent 命令。
- **AC-16** 执行 spec 的 live-agent 命令，退出码 0。有可用模型配置时报告含 14 条逐条 verdict；否则为跳过说明。
- **AC-17** `cd backend && env -u RAG_MODEL_CONFIG uv run pytest` 退出码 0。其中包含 14 条固定候选 verdict 与本 PR 预期一致的测试（`irrelevant-only` 为正确拒答），以及 AC-7、AC-9、AC-10 的自动化断言。
- **AC-18** `git diff origin/main -- frontend backend/src/api/admin/public.py` 为空。`MAX_GENERATION_RETRIES` 仍为 1。未传 `--local-dataset` 时 `cd backend && uv run python -m worker.evaluation --help` 仍描述原 LangSmith 入口。本 PR diff 不包含 `approval_required_paths`。
- **AC-19** `cd backend && uv run ruff check . && uv run ruff format --check .` 退出码 0。
- **AC-20** `cd backend && uv run pytest` 退出码 0；`cd backend && uv run ruff check . && uv run ruff format --check . && cd ../frontend && npm run lint && npm run typecheck` 退出码 0；`cd frontend && npm run build` 退出码 0。
- **AC-21**（post-merge，本 PR 不合入前执行）合入 `main` 后，在 `main` 工作区用 AC-13 同一命令重跑固定候选，各条 `verdict` 与合入前 `after-fixed.md` 一致。before 与 after-pr2 报告继续留作对照，不必重跑，除非 after 与它们的 id 无法对齐。

## 9. 风险与防回归

| 风险 | 为何会出现 | 防回归 |
|---|---|---|
| 低风险路径被改成缓冲 | 误把所有生成都关掉 delta `token` | 判定只看问题词表。`test_full_path` 与 AC-7 断言生成中出现草稿 `token`，且低风险裁判次数为 0 |
| 高风险通过后 token 发两次 | `generate_answer` 仍 emit，或 `quality_gate` 与 `format_response` 都补发 | 高风险循环内禁止 emit；只在 `quality_gate` 通过时补发一次。断言 `_tokens == answer` 且补发发生在通过之后 |
| 重试泄露草稿 | 重试 `generate_answer` 又按 delta emit | 重试同样先判 `high_risk`。AC-10 拼接全部 `token` 不含错误候选 |
| 裁判超时变成 SSE error 或消耗重试 | 异常冒泡，或走了 `regenerate` | 不可用在 `validate_answer` 内收成 `judge_unavailable`；`quality_gate` 直接兜底。AC-9 锁 1 次生成与 `retry_count` |
| 裁判拖死正常回答 | 未把 `RAG_JUDGE_TIMEOUT_SECONDS` 传到 `complete`，只靠全局 60s | 裁判调用必须传配置超时。未传 timeout 的其他 `complete` 保持原样 |
| 规则失败仍问裁判 | 衔接顺序写反 | 规则失败立即返回。AC-4 断言 `judge_calls == 0` |
| 低风险或拒答或兜底二次校验问裁判 | 条件写宽 | 第 3.6 节四条跳过条件。AC-6、AC-7、兜底图测试 |
| `irrelevant-only` 被判支持 | 裁判只看「年假句是否被年假原文支持」 | 提示词必须含问题，并要求证据足以回答该问题。替身对该样本固定 `insufficient` |
| `FixedCandidateChat.complete` 仍只回路由 JSON | 未按提示词分支 | 替身按裁判标记分支。AC-3 / AC-5 会失败若仍回路由 JSON（解析失败会走不可用回退，正确改写样本无法「正确通过」） |
| 现有 `FakeChat` 遇到裁判提示抛错 | 「审批」「加班」题规则通过后会 `complete` | 第 5.4 节默认 `supported` |
| `stream_evaluation` 取不到正文 | 误以为必须靠 token 拼接最终答案 | `run_sample` 与 LangSmith target 继续读 `done.response`。AC-10 旁路断言 `stream_evaluation` |
| 公开契约被顺手改掉 | 想加「校验中」事件或改 `token` 字段 | AC-18：`public.py` 与 `frontend/` diff 为空 |
| after 命令改写 before / after-pr2 | 默认汇总文件名判断写错 | `_default_summary` 只把 after-fixed / after-live 汇总到 `after.md`。AC-13 核对四个旧报告不变 |
| 开启 LangSmith 后 timeout 丢失 | `TracedChat` 未转发 `timeout` | 包装层透传；必要时单测 |
| 默认 pytest 依赖模型配置 | live 装配漏进单测 | 固定候选与图测试只用替身。AC-17 使用 `env -u RAG_MODEL_CONFIG` |

已知限制（与 spec 一致，实现说明保留即可）：

- 高风险只看问题是否命中词表。未命中默认词表的制度问题按低风险处理，生成仍可能在校验前流出 `token`，也不调用裁判。
- 规则已判定失败的答案不会再交给裁判改判为通过。PR2 遗留中的审批同义误拦、组合条款 / 页码编号误拦仍可能误拦正确说法。
- 固定候选的裁判三态由替身给出，证明的是编排、回退与 verdict，不是真实模型的语义准确率。
- 本机若无 `RAG_MODEL_CONFIG`，after 的真实生成节与 before 一样跳过。

## 10. 与现有模块的对接点

| 现有位置 | 本 PR 怎么接 | 不做什么 |
|---|---|---|
| `validation.py` | 规则保持，供节点先调用 | 不在规则函数里调模型；不改 5 条长尾 |
| `answer.py` | 缓冲、裁判编排、不可用回退、通过后补发 `token`、两条重试提示 | 不改重试上限与兜底文案 |
| `rag_qa.py` | 连线保持 `generate_answer → validate_answer → quality_gate` | 不新增图节点 |
| `model_gateway/chat.py` | `complete` 可选单次 timeout | 不改 `stream` 超时；不改未传 timeout 的调用 |
| `config` / `.env.example` | 三个新变量 | 不改 schema、权限 |
| `api/admin/deps.py` | 装配 `judge_chat` | 不改 `public.py` |
| `runtime.py` | 仅 LangSmith 包装 `judge_chat` | 不改事件名 |
| `fact_runtime.py` | 替身识别裁判提示；settings 带默认词表 | 不连库、不加载 BGE-M3 |
| `fact_report.py` / `local.py` | after 汇总与对比 | 不改 before 与 after-pr2 文件 |
| `evaluation/judge.py` | 无 | 不把正确性打分器接入生产校验 |
| `public.py` 与前端 | 无 | 不改 SSE 字段与页面 |

## 11. 实现时注意

- 文件换行保持原文件的 LF/CRLF，避免整文件 diff。
- 不操作 `ingest_bge_m3_1024` 中的数据。
- 不改样本、不改 before 与 after-pr2 报告。
- 实现阶段必须实际跑 after 固定候选与 live-agent 命令并提交三份 after 报告；不要为了省事重跑并覆盖 before 或 after-pr2 文件。
- 本 PR 固定候选必须让 14 条全部达到 `expected.outcome`。
