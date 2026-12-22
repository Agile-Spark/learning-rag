"""块级通用元数据。"""

from __future__ import annotations

from typing import Any

from rag_ingest.config import COMPANY_ID
from rag_ingest.domain import Chunk

REQUIRED_CHUNK_KEYS = (
    "source_path",
    "doc_id",
    "kind",
    "doc_key",
    "version_date",
    "content_sha256",
    "chunk_index",
    "title",
    "chapter",
    "article_no",
    "page",
    "company_id",
    "ocr_needed",
)


def build_chunk_metadata(
    chunk: Chunk,
    *,
    source_path: str,
    doc_id: str,
    kind: str,
    doc_key: str,
    version_date: str,
    content_sha256: str,
    ocr_needed: bool,
    source_url: str = "",
) -> dict[str, Any]:
    metadata = {
        "source_path": source_path,
        "doc_id": doc_id,
        "kind": kind,
        "doc_key": doc_key,
        "version_date": version_date,
        "content_sha256": content_sha256,
        "chunk_index": chunk.chunk_index,
        "title": chunk.metadata.get("title", ""),
        "chapter": chunk.metadata.get("chapter", ""),
        "article_no": chunk.metadata.get("article_no", ""),
        "page": chunk.metadata.get("page", 1),
        "company_id": COMPANY_ID,
        "ocr_needed": ocr_needed,
        "source_url": source_url,
    }
    return metadata
