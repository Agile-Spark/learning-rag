"""命令行入口。"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from rag_ingest.config import (
    EMBEDDING_DIM,
    LEGACY_FAKE_SCHEMA,
    REAL_MODEL_NAME,
    ConfigError,
    Settings,
    load_settings,
)
from rag_ingest.db.connect import connect
from rag_ingest.db.schema import SchemaError, drop_schema, init_schema, schema_exists
from rag_ingest.embedders.local import BgeM3Embedder
from rag_ingest.identity import current_doc_key, internal_control_doc_key
from rag_ingest.parse import parse_pdf
from rag_ingest.pipeline import PipelineError, ingest
from rag_ingest.protocols import EmbedderUnavailableError
from rag_ingest.store.pgvector import PgVectorStore, StoreError


def _store_from_settings():
    settings = load_settings()
    conn = connect(settings.database_url)
    return (
        settings,
        conn,
        PgVectorStore(
            conn,
            settings.schema,
            model_name=REAL_MODEL_NAME,
            dim=EMBEDDING_DIM,
        ),
    )


def _build_embedder(settings: Settings) -> BgeM3Embedder:
    embedder = BgeM3Embedder(
        settings.model_path,
        device=settings.embed_device,
        batch_size=settings.embed_batch_size,
    )
    embedder.check_available()
    return embedder


def cmd_init_db() -> int:
    settings = load_settings()
    conn = connect(settings.database_url)
    try:
        init_schema(conn, settings.schema)
    finally:
        conn.close()
    print(json.dumps({"status": "ok", "schema": settings.schema}, ensure_ascii=False))
    return 0


def cmd_status() -> int:
    settings, conn, store = _store_from_settings()
    try:
        if not schema_exists(conn, settings.schema):
            raise SchemaError(f"schema 不存在：{settings.schema}。请先运行 rag-ingest init-db。")
        payload = {
            "schema": settings.schema,
            "documents": store.document_count(),
            "chunks": store.chunk_count(),
        }
    finally:
        conn.close()
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def cmd_ingest(root: str | None) -> int:
    settings, conn, store = _store_from_settings()
    try:
        embedder = _build_embedder(settings)
        init_schema(conn, settings.schema)
        report = ingest(settings, store, root=root, embedder=embedder)
    finally:
        conn.close()
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["failed"]["count"] == 0 else 1


def cmd_search(query: str, top_k: int) -> int:
    """调试检索：只返回 top_k 块与分数，不做问答。"""
    settings, conn, store = _store_from_settings()
    try:
        if not schema_exists(conn, settings.schema):
            raise SchemaError(f"schema 不存在：{settings.schema}。请先运行 rag-ingest ingest。")
        embedder = _build_embedder(settings)
        hits = store.search(embedder.embed([query])[0], top_k)
    finally:
        conn.close()
    payload = {
        "query": query,
        "schema": settings.schema,
        "top_k": top_k,
        "results": [
            {
                "rank": rank,
                "score": round(float(hit["score"]), 4),
                "doc_id": hit["doc_id"],
                "title": hit["title"],
                "article_no": hit["metadata"].get("article_no", ""),
                "page": hit["metadata"].get("page"),
                "chunk_id": hit["chunk_id"],
                "text": hit["text"],
            }
            for rank, hit in enumerate(hits, start=1)
        ],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_parse(path_str: str) -> int:
    settings = load_settings()
    path = Path(path_str)
    if not path.is_file():
        raise ConfigError(f"找不到 PDF：{path}")
    kind = path.parent.name
    if kind not in {"现行制度", "内控与评价报告"}:
        raise ConfigError("parse 需要位于 现行制度/ 或 内控与评价报告/ 下的 PDF。")
    if kind == "现行制度":
        doc_key = current_doc_key(path.name)
        version_date = "unknown"
    else:
        version_date = path.name[:10] if len(path.name) >= 10 else "unknown"
        doc_key = internal_control_doc_key(path.name, path.stem, version_date)
    chunks, ocr_needed, digest = parse_pdf(
        path,
        kind=kind,
        title=path.stem,
        version_date=version_date,
        doc_key=doc_key,
        source_path=str(path.relative_to(settings.company_root))
        if settings.company_root in path.parents
        else path.name,
    )
    payload = {
        "path": str(path),
        "chunks": len(chunks),
        "ocr_needed": ocr_needed,
        "content_sha256": digest,
        "sample_metadata": chunks[0].metadata if chunks else {},
        "max_chunk_chars": max((len(chunk.text) for chunk in chunks), default=0),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_drop_schema(name: str) -> int:
    settings = load_settings()
    if name != LEGACY_FAKE_SCHEMA:
        raise ConfigError(
            f"drop-schema 目前只允许删除 {LEGACY_FAKE_SCHEMA}，且须在 M2 验收并报告主人之后执行。"
        )
    print(
        json.dumps(
            {"action": "drop-schema", "schema": name, "note": "将删除该 schema 及其全部对象"},
            ensure_ascii=False,
        ),
        file=sys.stderr,
    )
    conn = connect(settings.database_url)
    try:
        drop_schema(conn, name)
    finally:
        conn.close()
    print(json.dumps({"status": "ok", "dropped": name}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rag-ingest")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db")
    sub.add_parser("status")
    drop = sub.add_parser("drop-schema")
    drop.add_argument("--name", required=True)
    parse = sub.add_parser("parse")
    parse.add_argument("--path", required=True)
    search = sub.add_parser("search", help="调试检索：返回 top_k 块与分数，不做问答")
    search.add_argument("query")
    search.add_argument("--top-k", type=int, default=5)
    ingest_parser = sub.add_parser("ingest")
    ingest_parser.add_argument("--root", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init-db":
            return cmd_init_db()
        if args.command == "status":
            return cmd_status()
        if args.command == "drop-schema":
            return cmd_drop_schema(args.name)
        if args.command == "parse":
            return cmd_parse(args.path)
        if args.command == "search":
            return cmd_search(args.query, args.top_k)
        if args.command == "ingest":
            return cmd_ingest(args.root)
        parser.error(f"未知命令：{args.command}")
        return 2
    except (ConfigError, SchemaError, PipelineError, EmbedderUnavailableError, StoreError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
