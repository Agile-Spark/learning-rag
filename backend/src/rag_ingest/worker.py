"""worker 进程入口：python -m rag_ingest.worker。

由 API 在触发「处理」后按需启动；处理完所有 queued 文档后退出。全局同一时刻只会有一个在跑。
"""

from __future__ import annotations

import json
import logging
import sys

from rag_ingest.config import EMBEDDING_DIM, REAL_MODEL_NAME, ConfigError, load_settings
from rag_ingest.db.connect import connect
from rag_ingest.db.migrate import migrate
from rag_ingest.db.schema import SchemaError
from rag_ingest.embedders.local import BgeM3Embedder
from rag_ingest.jobs import run_worker
from rag_ingest.llama.store import build_vector_store, close_vector_store
from rag_ingest.storage import LocalStorage
from rag_ingest.store.documents import DocumentStore


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    try:
        settings = load_settings()
        conn = connect(settings.database_url)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        migrate(conn, settings.schema)
        store = DocumentStore(conn, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM)
        vector_store = build_vector_store(
            settings.database_url, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
        )
        embedder = BgeM3Embedder(
            settings.model_path,
            device=settings.embed_device,
            batch_size=settings.embed_batch_size,
        )
        try:
            summary = run_worker(
                conn, store, vector_store, settings, embedder, LocalStorage(settings.upload_dir)
            )
        finally:
            close_vector_store(vector_store)
    except SchemaError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(json.dumps(summary, ensure_ascii=False))
    return 1 if summary.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
