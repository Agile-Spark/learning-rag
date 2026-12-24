# 15 文件评测集、CLI、Ragas 与 LangSmith

[架构目录](README.md) · [样本和命令基线](<../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>) · [追踪边界](14-observability-architecture.md)

<a id="arch-018"></a>
## ARCH-018 · Git 管样本，CLI 复用线上能力，本地报告优先（已确认）

**已定范围：** 不建设评测集管理功能。只有项目文件和命令行，使用 Ragas 与可选 LangSmith。没有评测后台、CRUD、评测 API、任务表或常驻评测 Worker。

建议 `apps/evaluation-cli` 负责命令与资源组装，`nexa-evaluation` 负责加载、校验、计数、指标适配和对比。Agent 包提供样本 Schema 与业务规则。CLI 以隔离测试身份运行，同一套授权、模型和检索代码，不向真实用户会话写入数据。

### 执行链路

```text
backend/evaluations/<agent_key>/<dataset>/cases.yaml
  → 校验归属、唯一 ID、必填字段与预期结局
  → 环境映射解析库和文档标识，按执行身份复核来源
  → retrieval：检索服务 → 排名与标准证据覆盖
  → e2e：注册 Agent → 业务规则 → 适用的 Ragas 指标
  → 本地汇总和逐样本结果 → 可选的 LangSmith 实验输出
```

文件只提交非敏感样本。每套样本属于一个 Agent，纯对话不要求库或来源。独立映射文件将稳定 `doc_key` 指向夹具，不按同名标题猜测，不允许样本赋权。标准证据用文档、原文位置与受控参考文本表达，不绑定容易变化的 Chunk ID。

```bash
# 目标用法示意；尚未实现。执行目录为 backend/，使用隔离环境
uv run nexa-eval run --dataset evaluations/knowledge_qa/travel_demo/cases.yaml --mode retrieval --out reports/retrieval
uv run nexa-eval run --dataset evaluations/knowledge_qa/travel_demo/cases.yaml --mode e2e --metrics rules,ragas --out reports/e2e
uv run nexa-eval compare --base reports/baseline --candidate reports/e2e
```

### 如何判断回归

| 检查 | 推荐判据 | 例外 |
|---|---|---|
| 标准证据有效性 | 内容更新重新校验准确文本和位置，删除或不匹配标 `invalid_reference` | 无权限是环境错误，不给模型记错 |
| 检索覆盖 | 同文档同版本的 Top K 命中按源区间去重并合并相邻区间，再判断覆盖 | 不跨空隙拼接，负例单列空命中正确率 |
| 端到端规则 | 核对终态、五类业务结果、引用、缺失条件和越权 | 运行失败与正常拒答分开 |
| Ragas | 按可用输入选择忠实度、回答相关性与正确性、上下文精度与召回；裁判走网关 | 字段不适用为 N/A，裁判失败为指标错误，均不填零 |

例：标准区间 `[10,30)`，两块 `[8,21)` 和 `[19,34)` 联合覆盖，算命中一次；若第二块从 22 开始则存在缺口。三条有效正例命中两条，报告 `2/3`，另一个失效样本不进入分母。不同运行比较共同有效样本，新增、移除、失效和无法评分的样本另列。

评分上下文只通过 CLI 进程内观察点短暂读取，计分后释放，不扩展普通业务响应。建议产出 `summary.json`、`cases.jsonl` 与可读对比摘要，记录 Git 与数据集指纹、模板和模型、检索配置、用量、耗时、分母和异常分类，默认不落原文。模拟与真实报告分列；无实测不设质量线。退出码建议 `0` 完成且规则通过、`1` 规则未通过、`2` 配置或执行不完整。可选外发失败仅告警。

**验证：** T24–T25 → [A49–A52](../requirements/assistant-platform/acceptance.md#a49)。无 LangSmith 凭证跑本地流程，复算区间覆盖，注入裁判与远端失败，并核查普通响应和日志。
