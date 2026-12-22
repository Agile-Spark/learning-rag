"""清单驱动导入、幂等、替换、删除与失败隔离。"""

from __future__ import annotations

from pathlib import Path

from rag_ingest.config import ConfigError, Settings
from rag_ingest.domain import ManifestEntry
from rag_ingest.identity import build_doc_id, build_doc_key, file_sha256
from rag_ingest.manifest import load_manifest
from rag_ingest.parse import parse_pdf
from rag_ingest.protocols import Embedder, EmbedderUnavailableError
from rag_ingest.report import build_report
from rag_ingest.store.pgvector import PgVectorStore


class PipelineError(Exception):
    """导入前置条件失败。"""


def resolve_import_root(settings: Settings, root: str | None) -> Path:
    path = Path(root).expanduser() if root else settings.company_root
    if not path.exists():
        raise PipelineError(f"导入根目录不存在：{path}。拒绝执行删除。")
    if not path.is_dir():
        raise PipelineError(f"导入根路径不是目录：{path}。拒绝执行删除。")
    pdfs = list(path.rglob("*.pdf"))
    if not pdfs:
        raise PipelineError(f"导入根目录为空：{path}。拒绝执行删除。")
    return path.resolve()


def _entry_path(import_root: Path, entry: ManifestEntry) -> Path:
    return import_root / entry.folder / entry.name


def ingest(
    settings: Settings,
    store: PgVectorStore,
    *,
    root: str | None = None,
    entries: list[ManifestEntry] | None = None,
    embedder: Embedder,
) -> dict:
    import_root = resolve_import_root(settings, root)
    manifest_entries = entries if entries is not None else load_manifest(settings.manifest_path)
    worker = embedder
    source_root = str(import_root)
    success: list[str] = []
    skipped: list[str] = []
    failed: list[dict[str, str]] = []
    current_ids: set[str] = set()

    for entry in manifest_entries:
        doc_key = build_doc_key(entry)
        doc_id = build_doc_id(entry.kind, doc_key, entry.date)
        current_ids.add(doc_id)
        pdf_path = _entry_path(import_root, entry)
        try:
            if not pdf_path.is_file():
                raise FileNotFoundError(f"清单文件不存在：{pdf_path}")
            digest = file_sha256(pdf_path)
            existing = store.get_document(doc_id)
            if existing and existing["content_sha256"] == digest and existing["status"] == "ok":
                skipped.append(doc_id)
                continue
            chunks, ocr_needed, digest = parse_pdf(
                pdf_path,
                kind=entry.kind,
                title=entry.title,
                version_date=entry.date,
                doc_key=doc_key,
                source_url=entry.url,
                source_path=entry.path,
            )
            vectors = worker.embed([chunk.text for chunk in chunks])
            document = {
                "doc_id": doc_id,
                "source_path": entry.path,
                "source_root": source_root,
                "content_sha256": digest,
                "kind": entry.kind,
                "doc_key": doc_key,
                "title": entry.title,
                "version_date": entry.date,
                "status": "ok",
                "embedding_model": worker.model_name,
                "embedding_dim": worker.dim,
                "ocr_needed": ocr_needed,
                "error": None,
                "metadata": {
                    "source_url": entry.url,
                    "company_id": "002109",
                    "ocr_needed": ocr_needed,
                },
            }
            stored_chunks = []
            for chunk, vector in zip(chunks, vectors, strict=True):
                stored_chunks.append(
                    {
                        "chunk_id": f"{doc_id}:{chunk.chunk_index}",
                        "chunk_index": chunk.chunk_index,
                        "text": chunk.text,
                        "metadata": chunk.metadata,
                        "embedding": vector,
                    }
                )
            store.replace_document(document, stored_chunks)
            success.append(doc_id)
        except EmbedderUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001
            failed.append({"doc_id": doc_id, "path": entry.path, "error": str(exc)})
            try:
                store.record_failure(
                    {
                        "doc_id": doc_id,
                        "source_path": entry.path,
                        "source_root": source_root,
                        "content_sha256": "",
                        "kind": entry.kind,
                        "doc_key": doc_key,
                        "title": entry.title,
                        "version_date": entry.date,
                        "embedding_model": worker.model_name,
                        "embedding_dim": worker.dim,
                        "ocr_needed": False,
                        "error": str(exc),
                        "metadata": {},
                    }
                )
            except Exception:
                pass

    deleted: list[str] = []
    for document in store.list_documents():
        if document["source_root"] != source_root:
            continue
        if document["doc_id"] in current_ids:
            continue
        store.delete_document(document["doc_id"])
        deleted.append(document["doc_id"])

    return build_report(
        success=success,
        skipped=skipped,
        failed=failed,
        deleted=deleted,
        documents=store.document_count(),
        chunks=store.chunk_count(),
    )


def require_nonempty_root(path: Path) -> Path:
    if not path.exists() or not path.is_dir():
        raise ConfigError(f"导入根目录不存在：{path}。拒绝执行删除。")
    if not any(path.rglob("*.pdf")):
        raise ConfigError(f"导入根目录为空：{path}。拒绝执行删除。")
    return path
