# rag_embedding

知识库构建与运维相关示例：问题生成、对话沉淀、健康度检查、版本对比。

各子模块统一结构：`main.py` 示例入口 + 核心类 +（如有）`prompts/*.j2`；模型通过 `libs.provider.create_provider`，提示词通过 `libs.format.render_template`。

## 功能

| 目录 | 核心类 / 入口 | 说明 |
|------|----------------|------|
| `conversation/` | `extractor.py` / `main.py` | 对话知识提取与合并；提示词在 `prompts/` |
| `question_gen/` | `optimizer.py` / `main.py` | 问题生成 + BM25 原文/问题检索对比；提示词在 `prompts/` |
| `health/` | `checker.py` / `main.py` | 知识库覆盖、时效、冲突健康检查；提示词在 `prompts/` |
| `versioning/` | `manager.py` / `main.py` | 知识库版本管理与向量检索性能对比；默认 `provider="local"`（sentence-transformers），也可改 `qianwen` 等远程 embedding |

## 运行

在 `backend/` 目录执行（配置 `.env` 中的 `DASHSCOPE_API_KEY` 或 `DEEPSEEK_API_KEY` 等）：

```bash
uv run python src/rag_embedding/conversation/main.py
uv run python src/rag_embedding/question_gen/main.py
uv run python src/rag_embedding/health/main.py
uv run python src/rag_embedding/versioning/main.py
```
