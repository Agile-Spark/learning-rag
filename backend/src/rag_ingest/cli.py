"""命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rag_ingest.config import ConfigError, load_settings
from rag_ingest.db.connect import connect
from rag_ingest.db.schema import SchemaError, drop_schema, init_schema, schema_exists
from rag_ingest.identity import current_doc_key, internal_control_doc_key
from rag_ingest.parse import parse_pdf
from rag_ingest.pipeline import PipelineError, ingest
from rag_ingest.schema_bind import assert_schema_binding
from rag_ingest.store.pgvector import PgVectorStore


def _store_from_settings():
    settings = load_settings()
    assert_schema_binding(
        settings.schema,
        "fake",
        1024,
        settings.embed_backend,
    )
    conn = connect(settings.database_url)
    return (
        settings,
        conn,
        PgVectorStore(
            conn,
            settings.schema,
            model_name="fake",
            dim=1024,
            backend=settings.embed_backend,
        ),
    )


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
        init_schema(conn, settings.schema)
        report = ingest(settings, store, root=root)
    finally:
        conn.close()
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["failed"]["count"] == 0 else 1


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
    if name != "ingest_fake_1024":
        raise ConfigError(
            "drop-schema 目前只允许删除 ingest_fake_1024，且须在 M2 验收并报告之后执行。"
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
    ingest_parser = sub.add_parser("ingest")
    ingest_parser.add_argument("--root", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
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
        if args.command == "ingest":
            return cmd_ingest(args.root)
        parser.error(f"未知命令：{args.command}")
        return 2
    except (ConfigError, SchemaError, PipelineError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
