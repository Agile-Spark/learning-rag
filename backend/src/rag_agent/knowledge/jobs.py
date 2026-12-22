"""触发与 worker：全局只有一个 worker，逐份循环执行 pipeline。

互斥靠 PostgreSQL advisory lock：worker 进程持有，进程崩溃时自动释放。
"""

from __future__ import annotations

import logging
from typing import Any

from llama_index.vector_stores.postgres import PGVectorStore
from psycopg import Connection, Cursor

from rag_agent.config import Settings
from rag_agent.infrastructure.db.migrate import advisory_key
from rag_agent.infrastructure.storage import Storage
from rag_agent.knowledge.documents import BusyError, DocumentStore
from rag_agent.model_gateway.embedding import Embedder
from rag_agent.model_gateway.exceptions import ModelGatewayError, ModelUnavailableError
from rag_agent.rag.adapters.embedding import LlamaEmbedding
from rag_agent.rag.ingestion.pipeline import ingest_pdf

logger = logging.getLogger(__name__)

# worker 刚被触发、还没拿到锁的这段时间里，queued 文档不应被当作残留。
STALE_GRACE_SECONDS = 30
INTERRUPTED = "worker 异常中断"

__all__ = [
    "BusyError",
    "STALE_GRACE_SECONDS",
    "enqueue",
    "process_document",
    "recover_stale",
    "run_worker",
    "worker_running",
]


def _worker_key(schema: str) -> int:
    return advisory_key("worker", schema)


def _try_lock(cur: Cursor, key: int) -> bool:
    cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
    row = cur.fetchone()
    return bool(row and row[0])


def worker_running(conn: Connection, schema: str) -> bool:
    """尝试拿锁：拿得到说明没有 worker 在跑（随即释放），拿不到说明有。"""
    key = _worker_key(schema)
    with conn.cursor() as cur:
        got = _try_lock(cur, key)
        if got:
            cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
    conn.rollback()
    return not got


def recover_stale(store: DocumentStore, grace_seconds: int = STALE_GRACE_SECONDS) -> int:
    """worker 不在时，把残留的 queued / processing 置为 failed。返回处理的文档数。"""
    if worker_running(store.conn, store.schema):
        return 0
    return store.fail_stale(grace_seconds, INTERRUPTED)


def enqueue(
    store: DocumentStore, doc_ids: list[str], *, grace_seconds: int = STALE_GRACE_SECONDS
) -> None:
    """把选中的文档置为 queued。已有 worker 在执行时抛 BusyError，不排队。"""
    recover_stale(store, grace_seconds)
    store.enqueue(doc_ids)


def process_document(
    store: DocumentStore,
    vector_store: PGVectorStore,
    settings: Settings,
    embedder: Embedder,
    storage: Storage,
    doc: dict[str, Any],
) -> int:
    """LlamaIndex 入库流程，成功后把文档置为 ok 并记录块数。返回块数。"""
    path = storage.resolve(doc["storage_key"])
    if not path.is_file():
        raise FileNotFoundError(f"文件不存在：{doc['storage_key']}")
    result = ingest_pdf(
        path,
        doc_id=doc["doc_id"],
        profile=settings.splitter_profile,
        company_id=settings.company_id,
        embed_model=LlamaEmbedding(embedder),
        vector_store=vector_store,
    )
    store.mark_processed(
        doc["doc_id"],
        chunk_count=result.chunk_count,
        ocr_needed=result.ocr_needed,
        embedding_model=embedder.model_name,
        embedding_dim=embedder.dim,
        splitter=result.splitter,
    )
    return result.chunk_count


def run_worker(
    conn: Connection,
    store: DocumentStore,
    vector_store: PGVectorStore,
    settings: Settings,
    embedder: Embedder,
    storage: Storage,
) -> dict[str, Any]:
    """持有全局锁，循环处理所有 queued 文档，逐份串行。某份失败只标记该份，继续下一份。"""
    key = _worker_key(store.schema)
    with conn.cursor() as cur:
        got = _try_lock(cur, key)
    conn.rollback()
    if not got:
        return {"started": False, "ok": 0, "failed": 0}
    summary = {"started": True, "ok": 0, "failed": 0}
    try:
        check = getattr(embedder, "check_available", None)
        if check is not None:
            try:
                check()
            except ModelGatewayError as exc:  # 不可用、网关拒绝或向量维度不符，都不该逐份重试
                summary["failed"] = store.fail_queued(str(exc))
                summary["error"] = str(exc)
                return summary
        while True:
            doc = store.claim_next_queued()
            if doc is None:
                break
            try:
                count = process_document(store, vector_store, settings, embedder, storage, doc)
                logger.info("文档 %s 处理完成，%d 块。", doc["doc_id"], count)
                summary["ok"] += 1
            except ModelUnavailableError as exc:
                store.fail_document(doc["doc_id"], str(exc))
                summary["failed"] += 1 + store.fail_queued(str(exc))
                summary["error"] = str(exc)
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning("文档 %s 处理失败：%s", doc["doc_id"], exc)
                store.fail_document(doc["doc_id"], str(exc))
                summary["failed"] += 1
    finally:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
        conn.rollback()
    return summary
