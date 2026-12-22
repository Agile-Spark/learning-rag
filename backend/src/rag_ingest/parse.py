"""解析、清洗、切分并生成带元数据的块。"""

from __future__ import annotations

from pathlib import Path

from rag_ingest.cleaners.text import TextCleaner
from rag_ingest.domain import Chunk, ManifestEntry
from rag_ingest.identity import build_doc_id, build_doc_key, file_sha256
from rag_ingest.loaders.pdf import PdfLoader
from rag_ingest.metadata import build_chunk_metadata
from rag_ingest.splitters.articles import ArticleSplitter
from rag_ingest.splitters.sections import SectionSplitter


def parse_pdf(
    path: Path,
    *,
    kind: str,
    title: str,
    version_date: str,
    doc_key: str,
    source_url: str = "",
    source_path: str | None = None,
) -> tuple[list[Chunk], bool, str]:
    parsed = PdfLoader().load(path)
    cleaned = TextCleaner().clean(parsed.pages)
    splitter = ArticleSplitter() if kind == "现行制度" else SectionSplitter()
    chunks = splitter.split(cleaned, kind=kind, title=title)
    digest = file_sha256(path)
    doc_id = build_doc_id(kind, doc_key, version_date)
    relative = source_path or str(path)
    enriched: list[Chunk] = []
    for chunk in chunks:
        metadata = build_chunk_metadata(
            chunk,
            source_path=relative,
            doc_id=doc_id,
            kind=kind,
            doc_key=doc_key,
            version_date=version_date,
            content_sha256=digest,
            ocr_needed=parsed.ocr_needed,
            source_url=source_url,
        )
        enriched.append(Chunk(chunk_index=chunk.chunk_index, text=chunk.text, metadata=metadata))
    return enriched, parsed.ocr_needed, digest


def parse_manifest_entry(root: Path, entry: ManifestEntry) -> tuple[list[Chunk], bool, str]:
    path = root / entry.path
    return parse_pdf(
        path,
        kind=entry.kind,
        title=entry.title,
        version_date=entry.date,
        doc_key=build_doc_key(entry),
        source_url=entry.url,
        source_path=entry.path,
    )
