# 评测体系

本文介绍 nexa-agent 的评测目标、分层、一次实验怎么跑，以及 RAGAS 指标的执行流程。本机怎么启动、参数表见 [开发指南 6.3](development.md#63-批量评测)。

## 1. 评什么

评测对象是问答 Agent，不是单独的检索接口。每条样本走与 `POST /chat` 同一张 LangGraph 图，再对这次问答的产出打分。

一次完整实验同时看三类分数：

| 类别 | 指标 | 回答什么问题 |
|---|---|---|
| 规则检查 | `answered` / `has_citation` / `validation_passed` | 有没有答、有没有引用、答案校验有没有过 |
| 正确性裁判 | `correctness` | 模型答案和参考答案在事实上是否一致 |
| RAGAS | `faithfulness` / `answer_relevancy` / `context_precision` / `context_recall` / `answer_correctness` | 答案是否忠于检索原文、是否切题、检索是否够用、答案相对参考答案是否正确 |

规则检查看系统有没有按约定产出。裁判看业务答案对不对。RAGAS 把检索质量和生成质量拆开看。三类分数写进同一次 LangSmith experiment，用来做组合验证：例如 `correctness` 高但 `faithfulness` 低，说明答对了参考答案，但依据并不在本次检索原文里。

## 2. 分层

```
worker.evaluation          取数据集、跑问答、上报 LangSmith
        │
        ▼
AgentRuntime               与 /chat 同一张图，进程内直接调用
        │
        ▼
rag_agent.evaluation       规则、裁判、RAGAS；只产出 Score
        │
        ▼
model_gateway              Chat / Embedding，RAGAS 不自己连供应商
```

- `worker.evaluation`：CLI、分片、LangSmith 数据集与 experiment。评测进程之间不互斥，可以横向扩展。
- `rag_agent.evaluation`：打分逻辑。领域层返回 `Score(key, score, comment)`，worker 再转成 LangSmith feedback。
- 问答图、检索、模型接入沿用运行时实现。评测不另写一套 RAG。

代码位置：

| 内容 | 位置 |
|---|---|
| 评测入口 | `backend/src/worker/evaluation/main.py` |
| 规则 / 裁判 / RAGAS | `backend/src/rag_agent/evaluation/` |
| 问答图 | `backend/src/rag_agent/agent/graphs/rag_qa.py` |
| 本地测试集 | `dataset/kb_qa_testset_100.csv`、`dataset/trusted_qa_v1.json` |

## 3. 数据集

默认 LangSmith 数据集名 `kb_qa_testset_100`。本地副本 `dataset/kb_qa_testset_100.csv`，100 条。

| 列 | 用途 |
|---|---|
| `Inputs` | 问题 |
| `Reference Outputs` | 参考答案 |
| `type` / `source_doc` / `category` / `page` / `chapter` | 样本标注，评测打分不读这些列 |

先把 CSV 导入 LangSmith，输入列选 `Inputs`，参考输出列选 `Reference Outputs`。

可信问答固定评测集在 `dataset/trusted_qa_v1.json`（`dataset_id=trusted_qa`，`version=v1`）。样本是合成制度条款，记录问题、引用片段、候选答案、预期行为和错误类型。覆盖无答案、错误金额、否定反转、缺少必要条件，以及各自成对的正确样本；预期行为区分正常回答、澄清与拒答。结构校验不读真实客户资料，也不调用外部模型：

```bash
cd backend
uv run python -m rag_agent.evaluation.trusted_qa
uv run python -m rag_agent.evaluation.trusted_qa --sample-id v1-amount-01-error
```

缺少预期结果，或同一样本内引用标识重复时，命令以非零状态退出。

## 4. 一次实验的流程

```mermaid
flowchart TD
    A[启动 worker.evaluation] --> B[加载配置、BGE-M3、问答图]
    B --> C[从 LangSmith 取数据集]
    C --> D{是否分片或 limit}
    D -->|是| E[按 shard 取模后再 offset / limit]
    D -->|否| F[整集交给 LangSmith evaluate]
    E --> F
    F --> G[对每条问题跑 AgentRuntime.stream_chat]
    G --> H[收集 answer / citations / contexts / validation]
    H --> I[规则检查]
    H --> J[correctness 裁判]
    H --> K[RAGAS 五项指标]
    I --> L[写入同一次 experiment]
    J --> L
    K --> L
    L --> M[LangSmith Datasets and Experiments]
```

逐步说明：

1. **准备运行时。** 进程内构造 `AgentRuntime`，加载 PostgreSQL、BGE-M3、聊天模型。不需要先启动 API。每个评测进程各自加载一份 BGE-M3。
2. **取样本。** 未指定 `--offset` / `--limit` / `--shards` 时，直接把数据集名交给 `langsmith.evaluate()`。指定了其中任一参数时，先 `list_examples`，再按分片规则切样本。
3. **跑问答。** 每条问题开独立会话。`stream_chat` 产出 `meta` / `done` / `error`。worker 从 `done.response` 取出：
   - `answer`：模型答案
   - `citations`：答案里实际引用的条目，规则检查 `has_citation` 用这个
   - `contexts`：进入提示词的检索原文，RAGAS 上下文指标用这个
   - `validation`：答案校验结果
   - `error`：问答失败时的错误码和信息
4. **打分。** 同一条样本上依次跑规则、裁判、RAGAS。默认并发 2 条问题（`--concurrency`）。
5. **上报。** 分数写入 LangSmith experiment。`metadata` 记录聊天模型、改写模型、是否重排、是否跑 RAGAS、分片信息。
6. **收尾。** 默认删除本次评测产生的会话与轨迹；`--keep-sessions` 可保留，方便在管理后台查看。

`citations` 和 `contexts` 不是同一份列表。问答图会把检索命中组装进提示词，响应里的 `citations` 只保留答案引用过的编号；`contexts` 保留组装进提示词的全部原文。RAGAS 看检索质量时用后者。

## 5. 规则检查与正确性裁判

这几项不调用模型：

| 指标 | 记 1 的条件 | 记 0 的条件 |
|---|---|---|
| `answered` | 答案非空、本次问答没有 error，且交付类型是真正的回答 | 空答案、问答报错、标准拒答、抽取式兜底或主动澄清 |
| `refused` | 交付类型是标准拒答（含 `EMPTY_FALLBACK`） | 其他交付类型 |
| `clarified` | 交付类型是主动澄清问句（「请补充 / 请说明 / 请问」等加问号） | 其他交付类型 |
| `has_citation` | `citations` 非空 | 没有引用 |
| `validation_passed` | 校验通过，且没有走原文兜底 | 校验失败，或 fallback |

`answered` 只统计成功回答：标准拒答、抽取式兜底、空回复和问答错误都不计入，拒答另有
`refused`。过去标准拒答文本也会让 `answered` 拿到 1.0，读回答率时容易把「不知道」当成
「答出来了」；现在这三类交付分开计量。

`correctness` 用聊天模型（或 `--judge-model`）对照参考答案打 0~1 分。空答案直接 0。裁判只看事实是否一致，不看措辞。`--no-judge` 关闭这项。

## 6. RAGAS 执行流程

RAGAS 使用 0.4 的 collection 指标。每个指标实现 `score()` / `ascore()`，由 worker 包成 LangSmith evaluator，和规则检查、裁判挂在同一次 `evaluate()` 上。

模型调用不走 RAGAS 自带的供应商客户端：

- `GatewayRagasLLM`：把 `ChatClient.complete` 适配成 RAGAS 的结构化输出。系统提示要求只返回 JSON，并附上该步的 JSON Schema；解析失败则该指标记为评分失败。调用不设 `max_tokens`，沿用模型默认上限，与 `correctness` 裁判一致，避免思考型模型把额度耗在 reasoning 上造成截断误差。
- `GatewayRagasEmbeddings`：把项目里的 `Embedder` 适配成 RAGAS embedding。评测进程复用问答图已经加载的那份 BGE-M3。

```mermaid
flowchart TD
    A[LangSmith evaluator] --> B[score_ragas_metric]
    B --> C{前置检查}
    C -->|空答案| D[记 0]
    C -->|上下文指标且没有 contexts| D
    C -->|需要参考答案但参考答案为空| E[不给分，只写原因]
    C -->|通过| F[metric.score]
    F --> G[RAGAS ascore 多步流水线]
    G --> H[GatewayRagasLLM 调聊天模型]
    G --> I[需要时 GatewayRagasEmbeddings 调 Embedder]
    H --> J[解析 JSON 并校验 Schema]
    I --> K[0 到 1 的分数]
    J --> K
    K --> L[写入 experiment feedback]
```

### 6.1 前置检查

| 条件 | 处理 |
|---|---|
| 答案为空 | 该 RAGAS 指标记 0，原因「没有回答」 |
| `faithfulness` / `context_precision` / `context_recall` 且没有检索上下文 | 记 0，原因「没有检索上下文」 |
| `context_precision` / `context_recall` / `answer_correctness` 且没有参考答案 | 不给分，原因「没有参考答案」 |
| 模型输出无法解析、指标抛错 | 不给分，原因「RAGAS 评分失败：…」 |
| 指标返回 NaN | 不给分，原因「RAGAS 未给出有效分数」 |

`--no-ragas` 跳过全部 RAGAS 指标。RAGAS 默认开启，会明显增加聊天模型调用次数。

### 6.2 五项指标各自怎么算

**`faithfulness`（忠实度）**  
输入：问题、模型答案、检索原文。不看参考答案。

1. 聊天模型把答案拆成若干条原子陈述。
2. 聊天模型逐条判断这些陈述能否从检索原文直接推出，给出 0/1。
3. 分数 = 能推出的陈述数 / 陈述总数。

用来看答案有没有脱离本次检索到的资料。

**`answer_relevancy`（答案相关性）**  
输入：问题、模型答案。不看检索原文和参考答案。

1. 聊天模型根据答案反推 3 个问题，并标记答案是否在回避（默认 `strictness=3`）。
2. 用 Embedder 把原问题和反推问题编成向量。
3. 分数 = 原问题与反推问题的平均余弦相似度；若 3 次都判定为回避，分数记 0。

用来看答案是否在回答这个问题。

**`context_precision`（上下文精度）**  
输入：问题、参考答案、检索原文。当前实现对照参考答案，判断每条检索原文是否有用。

1. 按检索顺序，逐条让聊天模型判断该段原文对得出参考答案是否有用，给出 0/1。
2. 按平均精度汇总：有用片段越靠前，分数越高。

用来看检索结果是否把有用段落排在前面。

**`context_recall`（上下文召回）**  
输入：问题、检索原文、参考答案。

1. 把全部检索原文拼成一段。
2. 聊天模型把参考答案拆成陈述，并判断每条能否从这段原文归因出来。
3. 分数 = 能归因的陈述数 / 陈述总数。

用来看参考答案里的事实有没有被检索回来。

**`answer_correctness`（答案正确性）**  
输入：问题、模型答案、参考答案。默认权重：事实 F1 占 0.75，语义相似度占 0.25。

1. 聊天模型分别把模型答案和参考答案拆成陈述。
2. 聊天模型把陈述分成 TP / FP / FN，算出 F1。
3. Embedder 计算模型答案与参考答案的余弦相似度。
4. 分数 = 0.75 × F1 + 0.25 × 相似度。

这和项目自己的 `correctness` 裁判看的是同一件事，算法不同：裁判给一个总印象分，RAGAS 拆成事实对齐和语义相近两部分。组合验证时两者可以对照。

### 6.3 和问答图的衔接

RAGAS 不重新检索。它使用这次问答已经产生的答案和 `contexts`。寒暄、超范围、证据不足等分支如果没有检索原文，上下文类指标会按前置检查记 0。这能反映「这次没有可核对的检索依据」，读分时要结合 `intent` 和规则检查一起看。

## 7. 怎么组合看分

LangSmith 实验页上，每条样本会同时出现规则分、`correctness` 和五项 RAGAS 分。常见对照：

| 现象 | 更可能的原因 |
|---|---|
| `answered` 低 | 问答报错、模型空回复 |
| `has_citation` 或 `validation_passed` 低 | 答案没按引用约定输出，或校验失败走了兜底 |
| `context_recall` 低 | 参考答案里的事实没被检索到 |
| `context_precision` 低 | 检索结果里无关段落偏多，或有用段落排得靠后 |
| `faithfulness` 低 | 答案里的陈述无法从本次检索原文推出 |
| `answer_relevancy` 低 | 答非所问，或回答在回避 |
| `correctness` 与 `answer_correctness` 都低 | 相对参考答案本身就不对 |
| `correctness` 高、`faithfulness` 低 | 答案碰巧或靠参数记忆答对，依据不在本次检索里 |

换聊天模型、改写模型、重排开关或证据阈值后，应重新跑评测。实验 `metadata` 里有这些配置。

## 8. 运行

前置：PostgreSQL 已入库、`uv sync --extra local`、聊天模型配置、`LANGSMITH_API_KEY`。步骤和参数表见 [开发指南 6.3](development.md#63-批量评测)。

```bash
cd backend
uv run python -m worker.evaluation --limit 5
uv run python -m worker.evaluation
```

多进程时先跑一片拿到实验名，其余进程加 `--experiment` 写入同一实验。每个进程会再加载一份 BGE-M3，按机器内存决定分片数。

结果到 LangSmith → Datasets & Experiments 查看。历史完整实验截图见 [README「评测结果」](../README.md#评测结果)。

## 9. 本地事实核验（不依赖 LangSmith）

仓库内 `dataset/qa_fact_check.jsonl` 保存合成制度样本。`--local-dataset` 出现时不访问 LangSmith，不要求 `LANGSMITH_API_KEY`，不连业务库、不加载 BGE-M3。固定候选把样本 `candidate_answer` 注入现有校验与质量门；真实生成在配置了可用聊天模型时走多分支 Agent，未配置时退出码 0 并在报告写明跳过。

改造前基线命令（第 3 个 PR 的 after 报告使用同一数据集与同一命令）：

```bash
cd backend
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/before-fixed.md
uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/before-live.md
```

两次运行会汇总到 `docs/req/8/reports/before.md`（含「固定候选」「真实生成」两节）。合入 `main` 后用上面的固定候选命令重跑，各条 `verdict` 应与合入前 before 报告一致。before 报告继续作为对照，后续改造不得覆盖它们。

第 2 个 PR 规则强化后的固定候选命令（写出 `after-pr2-fixed.md`，不改写 before 报告）：

```bash
cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-pr2-fixed.md
```

第 3 个 PR（语义裁判与高风险验证后输出）的固定候选与真实生成命令（写出 `after-fixed.md`、`after-live.md`，并汇总到 `docs/req/8/reports/after.md`；不覆盖 before 与 after-pr2 报告）：

```bash
cd backend
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-fixed.md
uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/after-live.md
```

固定候选下高风险问题先缓冲正文，规则通过后再调用语义裁判（三态：支持 / 矛盾 / 证据不足），全部通过才补发 `token`。未配置 `RAG_MODEL_CONFIG` 时真实生成命令退出码为 0，并在 `after-live.md` 与 `after.md` 的「真实生成」节写明跳过。改造后汇总与相对 before / after-pr2 的对比见 [after.md](req/8/reports/after.md)。

## 10. 多分支质量基线（QA-02）

`--mode multi-branch` 复用本地事实核验入口，在 `dataset/qa_fact_check.jsonl` 的固定候选答案上
强制跑三条流水线（`standard` / `adaptive` / `agentic`），不访问 LangSmith、业务库或 BGE-M3：

```bash
cd backend
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode multi-branch --report ../docs/req/10/reports/baseline.md
```

一次运行写出两份结果：

- Markdown 报告：生成时间、git 提交、配置版本（配置项的哈希）、数据集版本（内容哈希与条数）、
  完整命令、复跑核对命令，以及每个分支的汇总与逐样本规则得分。
- 同名 JSON（如 `baseline.json`）：同样的信息按分支、样本结构化保存，供离线核对与对比。

汇总把交付类型分开计量：`成功回答` 只算真正的回答，`拒答`、`澄清`、`兜底`、`错误` 各自计数，
同时给出误放行、误拦截、正确拒答、正确通过、正确拦截与延迟 P50 / P95。三条流水线的实际执行
分支记在「分支覆盖」里；若强制分支被降级或没跑到，报告会直接标出。

基线固定候选答案，只验证三条流水线的路由、取证、生成与校验是否正常执行；真实生成仍用
`--mode live-agent`。复跑时用独立的输出路径（如 `baseline-rerun.md`）并通过 `--compare`
读取既有 JSON 核对规则得分：

```bash
cd backend
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl \
  --mode multi-branch --report /tmp/baseline-rerun.md \
  --compare ../docs/req/10/reports/baseline.json
```

核对只比较 `answered` / `refused` / `clarified` / `has_citation` / `validation_passed`、
交付类型、实际分支与 verdict；延迟与答案正文不参与。完全一致时退出码 0；有差异时打印
`分支 | 样本 id | 字段 | 基线 | 本次` 的表并以 1 退出，评分差异可以直接定位到样本。
复跑会另写 `*-rerun.md` 与 `*-rerun.json`，不会覆盖基线文件；`--compare` 与本次输出 JSON
指向同一路径时直接报错并以 2 退出，避免把基线覆盖后再自比。
