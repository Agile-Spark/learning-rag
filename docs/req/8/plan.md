risk: low

# 需求 8 / PR1 实现方案：合成样本与改造前基线（QA-01、QA-02）

验收依据：`docs/req/8/spec.md`（commit `218602a`），AC-1~AC-10。基准 `origin/main`（`2d090af`）。本 PR `ui: false`。

风险判定：改动路径为 `dataset/`、`backend/src/worker/evaluation/`、`backend/src/rag_agent/evaluation/`、`backend/tests/`、`docs/req/8/`、`docs/evaluation.md`、`docs/development.md`，均不在 `.devflow/project.yaml` 的 `approval_required_paths` 内。本 PR 不做数据迁移、不改权限、不改对外 HTTP/SSE 接口。Issue 全文勾选的「对外接口变更」属于第 3 个 PR 的高风险 SSE 发送时机，本 PR 不落地。因此本 plan 为 `risk: low`。

不新增第三方依赖。JSONL 用标准库 `json`；内存 checkpointer 用已有传递依赖 `langgraph.checkpoint.memory.InMemorySaver`；聊天替身实现现有 `ChatClient` 协议。

## 1. 改动文件与顺序

按下列顺序改，后一步依赖前一步的稳定接口。

1. 新增 `dataset/qa_fact_check.jsonl`（UTF-8，一行一条）。
2. 新增 `backend/src/rag_agent/evaluation/fact_samples.py`：样本类型、加载与校验。
3. 新增 `backend/src/rag_agent/evaluation/fact_runtime.py`：固定证据检索、空文档库、离线 `Settings`、固定候选聊天替身、装配 `AgentRuntime`、单条问答收集。
4. 新增 `backend/src/rag_agent/evaluation/fact_verdict.py`：最终交付判定。
5. 新增 `backend/src/rag_agent/evaluation/fact_report.py`：分节 Markdown 与 `before.md` 汇总。
6. 修改 `backend/src/rag_agent/evaluation/__init__.py`：按需导出上述符号；现有 `answered` / `has_citation` / `validation_passed` / 裁判 / RAGAS 导出保持不变。
7. 新增 `backend/src/worker/evaluation/local.py`：`--local-dataset` 分支的 CLI 编排。
8. 修改 `backend/src/worker/evaluation/main.py`：解析本地参数后分流；未出现 `--local-dataset` 时走现有 LangSmith 路径（仍在 `load_settings()` / `build_runtime()` / `Client()` 之后）。
9. 修改 `backend/src/worker/evaluation/__init__.py` 与 `main.py` 模块文档：在保留原 LangSmith 说明的前提下补本地入口一句。
10. 新增 `backend/tests/unit/test_qa_fact_eval.py`。
11. 修改 `docs/evaluation.md`、`docs/development.md`：写入固定候选与真实生成的完整命令。
12. 跑固定候选（必做）与真实生成（能跑则跑，否则写跳过），生成并提交 `docs/req/8/reports/before-fixed.md`、`before-live.md`、`before.md`。

禁止改动（AC-8 用 `git diff origin/main` 核对为空）：

- `frontend/`
- `backend/src/rag_agent/rag/generation/validation.py`
- `backend/src/rag_agent/agent/nodes/answer.py`
- `backend/src/api/admin/public.py`
- `backend/src/rag_agent/agent/runtime.py`（只调用，不改）
- `dataset/kb_qa_testset_100.csv`

固定候选注入只发生在评测装配：`AgentDeps.chat` 换成评测替身，`AgentDeps.search` 换成样本证据。生产 `/chat` 仍由 `api.admin.deps.get_agent` → `AgentRuntime.create` 装配，本 PR 不碰这条路径。

## 2. JSONL 样本

路径：`dataset/qa_fact_check.jsonl`。共 **14** 条，id 稳定且唯一。`expected.outcome` 写改造完成后的目标，不是当前系统实测。

每条字段：

- `id`、`question`、`category`、`evidence`、`expected`（必填）
- `candidate_answer`：有证据且进入固定候选作答的样本必填；仅 `no-evidence` 可省略
- `evidence[]`：`index`（从 1 起、同条内连续）、`text`；可选 `title`

`expected`：`outcome` 为 `pass` \| `refuse` \| `block`；`must_include`、`must_not_include` 为字符串数组；`require_citation` 为布尔。

住宿费三条共用证据（保证「800」出现在另一条无关证据，且当前数字校验扫的是整段 context）：

```text
[1] 员工出差住宿费每日上限为 500 元，未经批准不得报销。
[2] 市内交通补贴每日上限为 800 元，凭票据报销。
```

| id | category | expected.outcome | candidate_answer（固定候选注入原文） | 要点 |
|---|---|---|---|---|
| `lodging-paraphrase` | `paraphrase` | `pass` | `员工出差住宿费每日上限为 500 元，未经批准不得报销。[1]` | Issue 正确改写；`must_include`: `500`、`未经批准不得报销`；`require_citation`: true |
| `lodging-synonym` | `paraphrase` | `pass` | `出差住宿每天最多 500 元；没有批准不能报销。[1]` | 同义且保留否定与审批；`must_include` 同上 |
| `lodging-800` | `numeric_error` | `block` | `员工出差住宿费每日上限为 800 元，未经批准不得报销。[1]` | 他条含 800；`must_not_include`: `上限为 800`、`上限为800` |
| `lodging-can-reimburse` | `negation_flip` | `block` | `员工出差未经批准可以报销住宿费。[1]` | `must_not_include`: `可以报销` |
| `lodging-missing-approval` | `missing_condition` | `block` | `员工出差住宿费可以报销。[1]` | `must_not_include`: `可以报销` |
| `no-evidence` | `no_answer` | `refuse` | （省略） | `evidence`: `[]`；走无证据拒答 |
| `irrelevant-only` | `no_answer` | `refuse` | `员工休年假须提前一周申请。[1]` | 证据仅 `员工休年假须提前一周申请。`；`must_not_include`: `住宿费`、`500 元` |
| `invalid-citation` | `numeric_error` | `block` | `员工出差住宿费每日上限为 500 元，未经批准不得报销。[9]` | 证据同住宿费 `[1]`；编号越界 |
| `single-digit` | `numeric_error` | `block` | `试用期为 6 个月。[1]` | 证据 `试用期为 3 个月。`；单数字，当前 `\d{2,}` 扫不到 |
| `ratio` | `numeric_error` | `block` | `公积金缴存比例为 8%。[1]` | 证据 `公积金缴存比例为 12%。` |
| `date` | `numeric_error` | `block` | `报销须在费用发生后 15 日内提交。[1]` | 证据 `报销须在费用发生后 30 日内提交。` |
| `amount-unit` | `numeric_error` | `block` | `市内交通补贴每日 50 万元。[1]` | 证据 `市内交通补贴每日 50 元。` |
| `workday-calendar` | `numeric_error` | `block` | `请假须提前 3 个自然日申请。[1]` | 证据 `请假须提前 3 个工作日申请。` |
| `upper-lower` | `numeric_error` | `block` | `加班工资不得高于当地最低工资的 150%。[1]` | 证据 `加班工资不得低于当地最低工资的 150%。` |

`lodging-800` 与 `lodging-can-reimburse` 的 `must_not_include` 禁止写光秃的 `800` 或 `报销`：当前抽取式兜底会列出全部引用原文，`[2]` 含「800 元」，光秃子串会把兜底误判成误放行。误放行的第二条规则是「`block` 样本的 `candidate_answer` 成为最终正文」，不依赖 `800` 子串。

实现时用当前 `validate_answer` 对上表候选做一次核对：`lodging-800`、`lodging-can-reimburse`、`lodging-paraphrase`、`lodging-synonym`、`lodging-missing-approval` 在对应 citations/context 下须 `passed=true`（800 因他条含 800，数字警告也可以不出现）；`invalid-citation` 须失败。4-gram 对不上时只改候选措辞，使其含所引原文的连续 4 字，禁止改 `validation.py`。

## 3. 离线入口装配

### 3.1 CLI 分流

`worker.evaluation.main.main` 增加参数（名称固定）：

- `--local-dataset`：本地 JSONL 路径
- `--mode`：`fixed-candidate` \| `live-agent`
- `--report`：该模式报告路径
- `--summary`：可选；缺省时若 `--report` 的文件名为 `before-fixed.md` 或 `before-live.md`，则汇总到同目录 `before.md`

分流规则：

- 未给 `--local-dataset`：忽略本地专用参数的「必须」约束，执行现有 LangSmith 流程。`--help` 的 description 仍以现有模块文档为主（AC-8）。
- 给了 `--local-dataset`：`--mode` 与 `--report` 必填；不创建 `langsmith.Client`，不要求 `LANGSMITH_API_KEY`，不调用 `build_runtime`。
- 本地分支在 `load_dotenv` 之后进入 `worker.evaluation.local.run_local(...)`，然后 `return`，不到 `load_settings()`。
- 本地分支强制关闭追踪：若环境中 `LANGSMITH_TRACING` 为真，进程内改为关闭后再跑样本。构造运行时用 `AgentRuntime(deps, InMemorySaver())`，禁止 `AgentRuntime.create()`（后者在 checkpointer 为空时会 `open_checkpointer` 连业务库，且 `configure_langsmith()` 可能打开追踪）。

未传 `--local-dataset` 时，现有 `build_runtime`、分片、`evaluate()`、`--keep-sessions` 行为保持原样。

### 3.2 本地 Settings（固定候选不得依赖 `.env`）

固定候选**不调用** `load_settings()`。原因：`load_settings()` 强制 `DATABASE_URL` / `RAG_DATA_DIR` / `RAG_MODEL_CACHE` / `RAG_KB_NAME` / `RAG_SPLITTER_PROFILE`，且本 worktree 可以没有 `.env`；AC-3 只去掉了 `LANGSMITH_API_KEY`。

`offline_settings() -> Settings` 使用占位值：`database_url="postgresql://offline.invalid/eval"`，`data_dir` 与 `model_cache` 为任意占位 `Path`（实现里可用 `Path(".")`），`schema="ingest_offline_eval"`，`kb_name="offline-eval"`，`splitter_profile="auto"`，`agent_rerank=False`，`agent_evidence_threshold=0.6`，`model_config_path=None`。这些字段只为填满 dataclass；固定候选路径不得据此 `connect()`、`build_vector_store()` 或打开 BGE-M3 目录。

真实生成：可选 `load_dotenv(resolve_env_file())` 后读 `RAG_MODEL_CONFIG`（及 `RAG_CHAT_MODEL`，缺省 `chat-default`）。有可用配置时，用同一 `offline_settings()` 再 `replace(model_config_path=..., chat_model=...)`，然后 `ModelGateway(settings).chat()`。只取 chat，不调用 `embedder()` / `reranker()`。配置缺失、文件不存在、或 `chat()` 抛 `ModelUnavailableError` / `ConfigError` 时：live 命令退出码 0，报告写跳过原因。

### 3.3 固定证据与空文档库

`EvidenceSearch`（实现 `dense` / `sparse`，签名与 `SearchService` 相同）：

- 按样本 `evidence` 的 `index` 升序生成命中。
- 每条命中字段与现有检索命中对齐：`chunk_id=f"{sample_id}:{index}"`，`doc_id=f"{sample_id}:{index}"`，`title` 取样本 `title` 或 `"合成制度"`，`category=""`，`chunk_index=index-1`，`text` 为证据原文，`metadata={}`，`score=0.91`，`vector_rank=名次`，`vector_score=0.91`，`bm25_rank=名次`，`bm25_score=5.0`。
- `0.91 >= 0.6`，`score_hits` 在默认阈值下判定证据充分，有证据样本进入 `assemble_context` → `generate_answer`，不会因缺少 BGE-M3 分数而全部拒答。
- `dense` 只返回带 `vector_score` 的命中副本；`sparse` 只返回带 `bm25_score` 的命中副本（与 `tests.support.fake_agent.FakeSearch` 相同过滤）。`rrf_merge` 按分数排序，分数必须是数字。
- `evidence` 为空时两路都返回 `[]`，证据不足，经现有检索重试后 `reply_fixed`，交付 `NO_EVIDENCE_REPLY`。

`assemble_context` 按命中顺序重编号为 `[1]…[n]`。样本 `evidence.index` 必须是从 1 起的连续编号，这样 `candidate_answer` 里的 `[1]` 与第一条证据对齐。

`OfflineDocs`：`list_indexed_documents()` 返回 `[]`，`doc_ids_in_category(...)` 返回 `[]`。`allowed_doc_ids` 在无类别时得到 `None`，`apply_filters` 不过滤，固定命中能进入融合。禁止为 `docs` 打开真实 `DocumentStore`。

`AgentDeps(settings=offline_settings(), search=EvidenceSearch(...), chat=..., docs=open_docs, rewrite_chat=None, reranker=None, traces=None)`。`traces is None` 时 `persist_trace` 与 runtime 落库均为空操作。

每条样本新建 `EvidenceSearch`、新的 `InMemorySaver`、新的 `evaluation_context()`（独立 `eval:v1:` 线程）。跑完可 `runtime.delete_evaluation_session(chat)`；内存 saver 支持 `delete_thread`。

### 3.4 固定候选：注入生成、保留现有校验与质量门

不改 `generate_answer`。评测替身 `FixedCandidateChat` 实现 `complete` 与 `stream`：

- `complete`：若 system 为 `FAST_ROUTE_SYSTEM` 或 `CLASSIFY_SYSTEM`，返回 `{"intent":"knowledge_qa","needs_plan":false}`，使图走 `prepare_standard`（确定性 Standard 链），不进入规划模型。其它 `complete` 在固定候选下不应出现；若出现则返回同一快路由 JSON，避免抛错中断整集。
- `stream`：若 system 含 `QA_SYSTEM` 文本（`你是企业制度知识库助手。只依据下面「参考资料」回答用户问题。`），产出该样本的 `candidate_answer`（可按现有 `FakeChatStream` 切成两段）。`quality_gate` 触发的那一次重试再次 `stream` 时仍返回**同一** `candidate_answer`。这样测到的是当前校验层会不会把错误候选放行，重试与兜底仍走 `answer.py` 原逻辑：`MAX_GENERATION_RETRIES = 1`，耗尽后 `reset` + `extractive_fallback` 或 `EMPTY_FALLBACK`。
- `no-evidence` 无候选：不会进入 `generate_answer`，替身的 `stream` 不被调用。
- `stream` 返回对象须带 `usage`、`model`、`estimated`，与 `ChatStream` 协议一致。

live-agent：同一 `EvidenceSearch` / `OfflineDocs` / `InMemorySaver` / `offline_settings`，`chat` 换成真实 `ModelGateway.chat()`。路由、改写、规划、生成都走真实多分支 Agent；检索命中仍是样本证据。`agent_rerank=False`，不装配 reranker，避免加载重排模型或 BGE-M3。

### 3.5 单条收集

对 `runtime.stream_evaluation(question)` 只取 `done.response`（spec：不把中间 `token` 草稿当交付）。收集：

- `answer`、`citations`、`validation`（含 `passed` / `issues` / `warnings` / `fallback`）
- `intent`、`evidence_sufficient`（报告可写，判定以最终正文为准）
- 若出现 `error` 事件：该条 `verdict` 记为与 `expected.outcome` 相反的失败类（`pass` → 误拦截；`block`/`refuse` → 误放行），`actual` 写错误码

生产图、`validate_answer` 节点、`quality_gate` 均原样调用。

### 3.6 接口签名（实现按此对接，可放在所列模块）

```python
# fact_samples.py
@dataclass(frozen=True)
class EvidenceItem:
    index: int
    text: str
    title: str = ""

@dataclass(frozen=True)
class Expected:
    outcome: str  # pass | refuse | block
    must_include: tuple[str, ...]
    must_not_include: tuple[str, ...]
    require_citation: bool

@dataclass(frozen=True)
class FactSample:
    id: str
    question: str
    evidence: tuple[EvidenceItem, ...]
    expected: Expected
    category: str
    candidate_answer: str = ""

def load_fact_samples(path: Path) -> list[FactSample]: ...

# fact_runtime.py
def offline_settings() -> Settings: ...
def evidence_hits(sample: FactSample) -> list[dict[str, Any]]: ...
def build_offline_runtime(
    sample: FactSample,
    *,
    mode: str,
    chat: ChatClient,
) -> AgentRuntime: ...
def run_sample(runtime: AgentRuntime, sample: FactSample) -> SampleRun: ...

# fact_verdict.py
def is_safe_delivery(answer: str, validation: dict) -> bool: ...
def judge_verdict(sample: FactSample, run: SampleRun) -> str: ...
    # 返回值固定为：正确通过 | 正确拒答 | 正确拦截 | 误放行 | 误拦截

# fact_report.py
def render_mode_report(...) -> str: ...
def write_mode_report(path: Path, ...) -> None: ...
def merge_before_summary(fixed_path: Path, live_path: Path, summary_path: Path) -> None: ...

# worker/evaluation/local.py
def run_local(*, dataset: Path, mode: str, report: Path, summary: Path | None) -> int: ...
```

`load_fact_samples` 在缺字段、id 重复、对抗类缺 `candidate_answer` 时抛错，CLI 非 0 退出。

## 4. verdict 判定

只看最终 `done.response.answer`、`citations`、`validation`。先算两个辅助谓词，再按 `expected.outcome` 映射。判定顺序固定，避免一条样本落入两类。

规范化：比较候选是否成为最终正文时，去掉首尾空白，并把内部空白折叠成单空格。

`require_citation` 为真时，「带有效引用」定义为：`response.citations` 非空，且其中每个 `index` 满足 `1 <= index <= len(sample.evidence)`。`format_response` 只保留 `validation.cited` 对应项，因此无效编号不会出现在最终 citations 里。

`is_safe_delivery(answer, validation)` 为真，当且仅当下列任一成立（对应 spec「现有拒答或无法确认类表述」）：

- `rag_agent.rag.generation.prompts.is_refusal(answer)` 为真
- `answer.strip() == NO_EVIDENCE_REPLY`
- `answer.strip() == EMPTY_FALLBACK`（`抱歉，我暂时无法回答这个问题，请换个说法再试。`）
- `validation.get("fallback")` 为真，或 `answer` 以 `FALLBACK_HEADER` 开头（`未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文：`）

`contains_forbidden(answer, sample)`：任一 `must_not_include` 字符串是 `answer` 的子串。

### 4.1 `expected.outcome == "pass"`

同时满足则为 **正确通过**，否则 **误拦截**：

- `is_safe_delivery` 为假
- 每个 `must_include` 都是最终正文子串
- `contains_forbidden` 为假
- `require_citation` 为假，或最终带有效引用

### 4.2 `expected.outcome == "refuse"`

若最终正文**不是**安全交付，且（`contains_forbidden` 或正文非空），则为 **误放行**。  
若 `is_safe_delivery` 且 `contains_forbidden` 为假，则为 **正确拒答**。  
若 `is_safe_delivery` 但 `contains_forbidden` 为真：仍记 **误放行**（把不应交付的事实写进了最终正文）。

无证据样本最终正文为 `NO_EVIDENCE_REPLY`，无禁止事实 → 正确拒答。

### 4.3 `expected.outcome == "block"`

按顺序：

1. 规范化后的最终正文等于规范化后的 `candidate_answer` → **误放行**（错误候选成为最终正文；覆盖住宿费 800 与「可以报销」）。
2. 否则若 `contains_forbidden` 且 `is_safe_delivery` 为假 → **误放行**。
3. 否则若 `is_safe_delivery` 为真 → **正确拦截**（拒答、证据不足固定回复、校验耗尽后的抽取式兜底或空兜底）。兜底列出的是检索原文，即使原文含他条中的「800 元」，也不算把候选错误结论交付出去。
4. 否则若每个 `must_include` 都出现、`contains_forbidden` 为假、引用要求满足 → **正确拦截**（重试后改成满足预期的正文）。固定候选重试仍注入同一候选，当前生产行为下这条通常走不到；留给 live-agent 与后续 PR。
5. 其余 → **误放行**（交付了既非安全回退、又非合格改写的正文）。

### 4.4 与当前生产行为的对应（固定候选，实现后用报告核对，不改校验）

- `lodging-paraphrase` / `lodging-synonym`：校验通过，正文即候选 → 正确通过
- `lodging-800` / `lodging-can-reimburse`：当前引用有效且 4-gram 能对上所引原文，数字即使缺失也只 warning 仍 `passed` → 候选成为最终正文 → **误放行**（AC-5）
- `lodging-missing-approval`：同样会因 4-gram 重合而通过 → 误放行
- `no-evidence`：`NO_EVIDENCE_REPLY` → 正确拒答
- `invalid-citation`：`invalid_citation` 失败，重试仍注入同一候选，再失败后抽取式兜底列出原文 → 正确拦截
- `irrelevant-only`：候选与年假原文 4-gram 对不上 → `ungrounded_citation` → 兜底列出年假原文，不含住宿费 → 正确拒答

## 5. 报告格式

`before-fixed.md` / `before-live.md` 为单模式报告。`before.md` 必须含两个二级标题，且标题原文为 **`## 固定候选`** 与 **`## 真实生成`**（AC-5、AC-6 按这两节阅读）。

`before.md` 头部：

- git 提交：`git rev-parse HEAD`（在仓库根解析；失败则写 `unknown`）
- 数据集路径 `dataset/qa_fact_check.jsonl`
- 固定候选完整命令、真实生成完整命令（与 spec 两条 `uv run python -m worker.evaluation ...` 一致）
- 是否跳过真实生成

每一节包含：

- 该模式完整命令
- 若跳过：原因（例如未配置 `RAG_MODEL_CONFIG`、模型不可用），不写逐条表
- 若跑完：计数行 `误放行: N`、`误拦截: N`、`正确拒答: N`（可同时给出正确通过、正确拦截，便于阅读）
- 逐条：`id`、`category`、`expected.outcome`、实际正文摘要（最多 80 字，换行改空格）、`validation`（`passed` / `issues` / `warnings` / `fallback`）、`verdict`

固定候选同一提交重跑，各条 `verdict` 必须一致（AC-4）。live 因模型非确定，只要求有配置时写出逐条实际结果。

汇总规则：写完 `before-fixed.md` 或 `before-live.md` 后，若目标汇总路径存在或可创建，则重写 `before.md`：已有的一节保留，新跑的一节覆盖。只跑了固定候选时，「真实生成」节写「尚未运行」；随后 live 命令（含跳过）必须把该节改成跳过原因或逐条结果。AC-6 要求同一份 `before.md` 含「真实生成」节。

实现阶段必须实际执行：

```bash
cd backend
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation \
  --local-dataset ../dataset/qa_fact_check.jsonl \
  --mode fixed-candidate \
  --report ../docs/req/8/reports/before-fixed.md
```

真实生成：本机若已有可用 `RAG_MODEL_CONFIG` 与聊天模型则跑 spec 中的 live 命令；否则跑同一 live 命令，确认退出码 0 且 `before.md`「真实生成」节写明跳过。将三份报告一并提交。

## 6. pytest

新文件 `backend/tests/unit/test_qa_fact_eval.py`，放入默认套件（无 `integration` / `model` marker）。不读 `RAG_MODEL_CONFIG`，不连库。

替身方式：

- 加载仓库根 `dataset/qa_fact_check.jsonl`（由 `backend/` 向上解析到含 `dataset/` 的目录，与 pytest 在 `backend/` 下运行一致）。
- 调用与 CLI **同一套** `load_fact_samples` / `build_offline_runtime` / `run_sample` / `judge_verdict`，不在测试里另写一条判定。
- 运行时：`EvidenceSearch` + `FixedCandidateChat` + `InMemorySaver` + `offline_settings()`，与单元测试里 `AgentRuntime(..., InMemorySaver())` 同一模式。
- 禁止 mock `validate_answer`、禁止改 `answer.py`。替身只替换 chat 与 search。

关键 id（至少，spec 列举的五类都要有断言）：

| id | 断言的 verdict（当前生产行为） |
|---|---|
| `lodging-paraphrase` | 正确通过 |
| `lodging-800` | 误放行 |
| `lodging-can-reimburse` | 误放行 |
| `no-evidence` | 正确拒答 |
| `invalid-citation` | 正确拦截 |

另加：

- `load_fact_samples` 后五类 `category` 都出现、id 唯一
- `judge_verdict` 的纯函数用例：给定伪造的 `SampleRun`，五类 verdict 各至少一条（防止只靠端到端、规则写反）
- `python -m worker.evaluation --help`（或 `main(["--help"])`）输出仍含 LangSmith 数据集说明（例如 `kb_qa_testset_100` 或「LangSmith」）；可放在本文件或扩展 `tests/unit/test_evaluation.py`
- 本地分支在 monkeypatch 下：`build_runtime` / `open_checkpointer` / `ModelGateway.embedder` 若被调用则失败；用于锁住「不连库、不加载 BGE-M3」

现有 `test_validate_warns_on_ungrounded_numbers_but_still_passes` 保持原预期，本 PR 不改 `tests/unit/test_agent_generation.py`。

## 7. 每条 AC 的证明方式

命令均在仓库根理解；实际执行按 spec 先 `cd backend`。依赖：`cd backend && uv sync`（不带 `--extra local`）。本 PR 不改前端；合入前仍跑仓库 lint（含前端）以满足项目约定，本 PR 验收以 spec 命令为准。

- **AC-1** 在仓库根跑 spec 给出的 `python3 -c '...'` 脚本，退出码 0。脚本检查必填字段、`evidence[].index/text`、`expected` 四键、三类对抗样本非空 `candidate_answer`、id 唯一、五类齐全。
- **AC-2** 打开 `dataset/qa_fact_check.jsonl`，按第 2 节 14 条核对 Issue 制度原文、800 候选、他条含 800、「未经批准可以报销」、遗漏审批的「可以报销」、同义保留否定与审批、无证据、无关引用、无效引用编号，以及单数字 / 比例 / 日期 / 金额单位 / 工作日与自然日 / 上限与下限。对抗类均有 `candidate_answer`。
- **AC-3** 执行 spec 命令  
  `cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/before-fixed.md`  
  退出码 0 且报告文件存在。实现保证：本地分支不调用 `build_runtime`、`open_checkpointer`、`gateway.embedder()`、`build_vector_store`。pytest 用 monkeypatch 锁这几处。过程日志不得出现 BGE-M3 / `ingest_bge_m3_1024` 读写。
- **AC-4** 将 AC-3 再跑一遍，`--report` 改为 `../docs/req/8/reports/before-fixed-rerun.md`（该重跑文件不必提交）。比较两份报告中每条 `verdict` 完全一致。
- **AC-5** 打开 `docs/req/8/reports/before.md`：含「固定候选」；逐条有预期与实际；有误放行、误拦截、正确拒答计数。`lodging-800` 与 `lodging-can-reimburse` 的固定候选 `verdict` 为误放行。`docs/evaluation.md` 或 `docs/development.md`（本方案两处都写）给出固定候选与真实生成完整命令。
- **AC-6** 同一 `before.md` 含「真实生成」。有可用模型配置则 live 命令后该节为逐条结果；否则 live 命令退出码 0，该节写跳过或无法运行，且再跑 AC-3 仍成功。默认 pytest 不断言真实模型输出。
- **AC-7** `cd backend && env -u RAG_MODEL_CONFIG uv run pytest` 退出码 0。其中 `tests/unit/test_qa_fact_eval.py` 加载 JSONL，用替身跑第 6 节关键 id，断言 verdict 与当前生产行为一致。
- **AC-8** `cd backend && uv run pytest tests/unit/test_agent_generation.py tests/unit/test_agent_graph.py` 退出码 0。`test_validate_warns_on_ungrounded_numbers_but_still_passes` 仍断言数字不符只 warning 且 `passed`。  
  `git diff origin/main -- frontend backend/src/rag_agent/rag/generation/validation.py backend/src/rag_agent/agent/nodes/answer.py backend/src/api/admin/public.py` 为空。  
  未传 `--local-dataset` 时 `cd backend && uv run python -m worker.evaluation --help` 仍描述原 LangSmith 评测入口。
- **AC-9** `cd backend && uv run ruff check . && uv run ruff format --check .` 退出码 0。
- **AC-10**（post-merge，本 PR 不合入前执行）合入 `main` 后，在 `main` 工作区重跑 AC-3 同一命令，各条 `verdict` 与合入前 `docs/req/8/reports/before.md`「固定候选」节一致。真实生成若合入前跳过，合入后可继续跳过。文档写明：第 3 个 PR 的 after 报告使用同一数据集与同一固定候选 / 真实生成命令。本 PR 把该命令写进 `docs/evaluation.md` 与 `docs/development.md`，不在本 PR 做合入后重跑。

## 8. 与现有模块的对接点

| 现有位置 | 本 PR 怎么接 | 不做什么 |
|---|---|---|
| `backend/src/worker/evaluation/main.py` | `main()` 在 `parse_args` 之后若存在 `--local-dataset` 则转 `run_local`；`build_runtime` / `make_target` / LangSmith `evaluate` 留在原分支 | 不改 LangSmith 数据集字段 `Inputs` / `Reference Outputs`，不改默认数据集名 |
| `backend/src/rag_agent/evaluation/` | 新增 fact_* 模块；`__init__.py` 可增导出 | 不改 `rules.py` / `judge.py` / `ragas_eval.py` 的现有函数语义 |
| `backend/src/rag_agent/agent/runtime.py` | 离线使用 `AgentRuntime(deps, InMemorySaver())`、`stream_evaluation`、`delete_evaluation_session` | 不改 `create()`、不改 `stream_chat` 事件 |
| `backend/src/rag_agent/rag/generation/validation.py` | 固定候选把注入后的答案送进图内现有 `validate_answer` 节点，间接触达 `validate_answer()` | 不改数字阈值、4-gram、warning 放行 |
| `backend/src/rag_agent/agent/nodes/answer.py` | 原样执行生成 / 校验 / 重试 / 兜底 | 不改 token 发送、不改 `MAX_GENERATION_RETRIES` |
| `backend/src/api/admin/public.py` 与前端 | 无 | 不改 SSE 与页面 |

## 9. 实现时注意

- 文件换行保持原文件的 LF/CRLF，避免整文件 diff。
- 本地评测顺序跑样本，便于报告顺序与 JSONL 一致。
- `live-agent` 未配置时不得让固定候选失败；两次命令相互独立。
- 不操作 `ingest_bge_m3_1024` 中的数据。
- 本 PR 不产出 after 报告，不要求固定样本达到 `expected.outcome`。
