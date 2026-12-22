"""单份 PDF 的入库：Reader → 清洗 → NodeParser → 向量化（IngestionPipeline）→ 写入向量库。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from llama_index.core.ingestion import IngestionPipeline
from llama_index.vector_stores.postgres import PGVectorStore

from rag_agent.rag.adapters.embedding import LlamaEmbedding
from rag_agent.rag.ingestion.reader import PdfReader
from rag_agent.rag.ingestion.transforms import LegalNodeParser, PageCleaner


@dataclass
class IngestResult:
    chunk_count: int
    ocr_needed: bool
    splitter: str  # 实际使用的切分策略（auto 已解析）


def ingest_pdf(
    path: Path,
    *,
    doc_id: str,
    profile: str,
    company_id: str,
    embed_model: LlamaEmbedding,
    vector_store: PGVectorStore,
) -> IngestResult:
    """先完成解析和向量化，再「删旧写新」。

    向量化最慢也最容易失败，放在动向量库之前；删除与写入之间不做补偿，
    失败时文档标记为 failed，修复问题后重新处理即可（同样是删旧写新）。
    """
    pages = PdfReader().load_data(path, extra_info={"doc_id": doc_id})
    pipeline = IngestionPipeline(
        transformations=[
            PageCleaner(),
            LegalNodeParser(profile=profile, company_id=company_id),
            embed_model,
        ]
    )
    nodes = list(pipeline.run(documents=pages, show_progress=False))
    if not nodes:
        raise ValueError("未解析到可用文本（可能需要 OCR）")
    vector_store.delete(doc_id)
    vector_store.add(nodes)
    return IngestResult(
        chunk_count=len(nodes),
        ocr_needed=any(bool(page.metadata["ocr_needed"]) for page in pages),
        splitter=str(nodes[0].metadata["splitter"]),
    )
