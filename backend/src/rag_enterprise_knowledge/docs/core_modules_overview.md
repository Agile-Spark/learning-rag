# core 目录各模块功能说明

> 本文档介绍 `core/` 下各主要模块在企业知识库 RAG 流程中的作用。

---

## 1. api_requests.py
与各类大模型 API（OpenAI、IBM、Gemini 等）交互，封装消息发送、结构化输出、重试、计费等逻辑，并提供异步与 RAG 上下文问答接口。

## 2. api_request_parallel_processor.py
并发、限流地批量处理 API 请求，支持流式处理、重试、速率控制与日志，常用于批量嵌入或大规模推理。

## 3. ingestion.py
- `BM25Ingestor`：文本块构建 BM25 索引
- `VectorDBIngestor`：文本块向量化并建立 FAISS 向量库

## 4. parsed_reports_merging.py
将 PDF 解析 JSON 规整为每页文本结构，可导出 Markdown，便于分块、检索与人工审查。

## 5. pdf_parsing.py
调用 Docling 等工具结构化解析 PDF 年报，输出标准 JSON；支持并行、元数据补全、页码校正。

## 6. pdf_mineru.py
MinerU 相关 PDF 解析辅助逻辑。

## 7. pipeline.py
主流程调度：串联解析、表格序列化、规整、分块、向量化、问题处理等阶段，可按配置组合。

## 8. prompts.py
集中定义 LLM Prompt 与结构化输出 Schema（问答、重排、表格序列化、比较等）。

## 9. questions_processing.py
问题处理与答案生成：公司名抽取、检索、RAG 上下文、LLM 问答、后处理与引用页校验。

## 10. reranking.py
基于 Jina API / LLM 的检索结果重排，可结合向量分与相关性分加权。

## 11. retrieval.py
BM25、向量、混合检索器；支持按公司与问题检索，并可选用 LLM 重排。

## 12. tables_serialization.py
将解析出的表格结合上下文，经 LLM 序列化为可检索的结构化块。

## 13. text_splitter.py
按 Token 数分块，支持表格特殊处理，生成适合向量化的文本块。

## 14. __init__.py
标识 `core` 为 Python 包。

## 15. dummy_report.pdf
示例 PDF，用于测试与 Docling 模型下载。

---

# 模块关系与整体流程

1. **PDF 解析**：`pdf_parsing.py` → 结构化 JSON
2. **表格序列化（可选）**：`tables_serialization.py`
3. **报告规整**：`parsed_reports_merging.py`
4. **文本分块**：`text_splitter.py`
5. **向量 / 检索库构建**：`ingestion.py`
6. **问题处理与 RAG 问答**：`questions_processing.py` + `retrieval.py` + `api_requests.py`
7. **检索重排**：`reranking.py`
8. **主流程调度**：`pipeline.py`
