"""入库 worker 的主流程：迁移 → 取队列 → 逐份处理 → 输出汇总。"""

from __future__ import annotations

import json
import sys

from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME, ConfigError, load_settings
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.migrate import migrate
from rag_agent.infrastructure.db.schema import SchemaError
from rag_agent.infrastructure.storage import LocalStorage
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.knowledge.jobs import run_worker
from rag_agent.model_gateway.client import ModelGateway
from rag_agent.observability.logging import setup_logging
from rag_agent.rag.adapters.vector_store import build_vector_store, close_vector_store


def main() -> int:
    setup_logging()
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
        try:
            summary = run_worker(
                conn,
                store,
                vector_store,
                settings,
                ModelGateway(settings).embedder(),
                LocalStorage(settings.upload_dir),
            )
        finally:
            close_vector_store(vector_store)
    except (SchemaError, ConfigError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(json.dumps(summary, ensure_ascii=False))
    return 1 if summary.get("error") else 0
