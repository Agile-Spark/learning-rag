"""documents 表存储（上传、状态、队列）。schema 名一律 Identifier 转义。

向量与块不在这里：它们由 LlamaIndex PGVectorStore 管理，见 rag_agent.llama。
"""

from __future__ import annotations

from typing import Any

from psycopg import Connection, sql

from rag_agent.infrastructure.db.migrate import STATUSES, advisory_key
from rag_agent.infrastructure.schema_bind import assert_schema_binding, validate_schema_name


class BusyError(Exception):
    """已有任务在执行，不能再触发。"""


class DocumentsNotFoundError(Exception):
    def __init__(self, missing: list[str]) -> None:
        super().__init__(f"文档不存在：{', '.join(missing)}")
        self.missing = missing


_DOC_COLUMNS = (
    "doc_id",
    "title",
    "category",
    "original_name",
    "storage_key",
    "size",
    "content_sha256",
    "status",
    "error",
    "ocr_needed",
    "embedding_model",
    "embedding_dim",
    "splitter",
    "created_at",
    "updated_at",
    "processed_at",
    "chunk_count",
)
_ACTIVE = ("queued", "processing")


class DocumentStore:
    def __init__(
        self,
        conn: Connection,
        schema: str,
        *,
        model_name: str,
        dim: int,
    ) -> None:
        validate_schema_name(schema)
        assert_schema_binding(schema, model_name, dim)
        self.conn = conn
        self.schema = schema
        self.model_name = model_name
        self.dim = dim
        self._schema = sql.Identifier(schema)

    # ---- 统计 ----

    def _scalar(self, query: sql.Composable, params: tuple = ()) -> int:
        with self.conn.cursor() as cur:
            cur.execute(query, params)
            row = cur.fetchone()
        self.conn.rollback()  # 只读查询，结束隐式事务，避免长事务
        return int(row[0]) if row else 0

    def document_count(self) -> int:
        return self._scalar(sql.SQL("SELECT COUNT(*) FROM {}.documents").format(self._schema))

    def chunk_total(self) -> int:
        """所有文档的块数之和（由 worker 入库成功后写入 documents.chunk_count）。"""
        return self._scalar(
            sql.SQL("SELECT COALESCE(SUM(chunk_count), 0) FROM {}.documents").format(self._schema)
        )

    def status_counts(self) -> dict[str, int]:
        with self.conn.cursor() as cur:
            cur.execute(
                sql.SQL("SELECT status, COUNT(*) FROM {}.documents GROUP BY status").format(
                    self._schema
                )
            )
            rows = cur.fetchall()
        self.conn.rollback()
        counts = dict.fromkeys(STATUSES, 0)
        counts.update({status: int(count) for status, count in rows})
        return counts

    # ---- 文档 ----

    def _doc_select(self) -> sql.Composable:
        columns = sql.SQL(", ").join(sql.SQL("d.") + sql.Identifier(c) for c in _DOC_COLUMNS)
        return sql.SQL("SELECT {} FROM {}.documents d").format(columns, self._schema)

    @staticmethod
    def _doc_row(row: tuple) -> dict[str, Any]:
        return dict(zip(_DOC_COLUMNS, row, strict=True))

    def create_document(self, document: dict[str, Any]) -> None:
        """新增一份 pending 文档。内容哈希重复时由唯一约束抛出异常。"""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        """
                        INSERT INTO {}.documents (
                            doc_id, title, category, original_name, storage_key, size,
                            content_sha256, status
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending')
                        """
                    ).format(self._schema),
                    (
                        document["doc_id"],
                        document["title"],
                        document["category"],
                        document["original_name"],
                        document["storage_key"],
                        document["size"],
                        document["content_sha256"],
                    ),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute(self._doc_select() + sql.SQL(" WHERE d.doc_id = %s"), (doc_id,))
            row = cur.fetchone()
        self.conn.rollback()
        return self._doc_row(row) if row else None

    def get_document_by_sha(self, content_sha256: str) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute(
                self._doc_select() + sql.SQL(" WHERE d.content_sha256 = %s"), (content_sha256,)
            )
            row = cur.fetchone()
        self.conn.rollback()
        return self._doc_row(row) if row else None

    def list_documents(
        self, *, status: str | None = None, limit: int = 20, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        where = sql.SQL(" WHERE d.status = %s") if status else sql.SQL("")
        params: tuple = (status,) if status else ()
        with self.conn.cursor() as cur:
            cur.execute(
                self._doc_select()
                + where
                + sql.SQL(" ORDER BY d.created_at DESC, d.doc_id LIMIT %s OFFSET %s"),
                (*params, limit, offset),
            )
            items = [self._doc_row(row) for row in cur.fetchall()]
            cur.execute(
                sql.SQL("SELECT COUNT(*) FROM {}.documents d").format(self._schema) + where,
                params,
            )
            total = int(cur.fetchone()[0])
        self.conn.rollback()
        return items, total

    def update_metadata(self, doc_id: str, *, title: str | None, category: str | None) -> bool:
        """只改 documents。标题与类别不写进向量节点，检索结果出来后再回填。文档不存在返回 False。"""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        "UPDATE {}.documents SET title = COALESCE(%s, title), "
                        "category = COALESCE(%s, category), updated_at = NOW() "
                        "WHERE doc_id = %s"
                    ).format(self._schema),
                    (title, category, doc_id),
                )
                found = cur.rowcount > 0
            self.conn.commit()
            return found
        except Exception:
            self.conn.rollback()
            raise

    def delete_document(self, doc_id: str) -> None:
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL("DELETE FROM {}.documents WHERE doc_id = %s").format(self._schema),
                    (doc_id,),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    # ---- 任务状态 ----

    def enqueue(self, doc_ids: list[str]) -> None:
        """把选中的文档置为 queued。已有 worker 或已有 queued/processing 文档时抛 BusyError。

        同一时刻的多个触发由事务级 advisory lock 串行化，保证只有一个请求能成功。
        """
        worker_key = advisory_key("worker", self.schema)
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(%s)", (advisory_key("trigger", self.schema),)
                )
                cur.execute("SELECT pg_try_advisory_lock(%s)", (worker_key,))
                if not cur.fetchone()[0]:
                    raise BusyError("已有任务在执行")
                cur.execute("SELECT pg_advisory_unlock(%s)", (worker_key,))
                cur.execute(
                    sql.SQL("SELECT COUNT(*) FROM {}.documents WHERE status = ANY(%s)").format(
                        self._schema
                    ),
                    (list(_ACTIVE),),
                )
                if cur.fetchone()[0]:
                    raise BusyError("已有任务在执行")
                cur.execute(
                    sql.SQL("SELECT doc_id FROM {}.documents WHERE doc_id = ANY(%s)").format(
                        self._schema
                    ),
                    (doc_ids,),
                )
                found = {row[0] for row in cur.fetchall()}
                missing = [doc_id for doc_id in doc_ids if doc_id not in found]
                if missing:
                    raise DocumentsNotFoundError(missing)
                cur.execute(
                    sql.SQL(
                        "UPDATE {}.documents SET status = 'queued', error = NULL, "
                        "updated_at = NOW() WHERE doc_id = ANY(%s)"
                    ).format(self._schema),
                    (doc_ids,),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def claim_next_queued(self) -> dict[str, Any] | None:
        """取下一份 queued 文档并置为 processing。没有则返回 None。"""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        "UPDATE {}.documents SET status = 'processing', updated_at = NOW() "
                        "WHERE doc_id = ("
                        "SELECT doc_id FROM {}.documents WHERE status = 'queued' "
                        "ORDER BY created_at, doc_id LIMIT 1 FOR UPDATE SKIP LOCKED"
                        ") RETURNING doc_id"
                    ).format(self._schema, self._schema)
                )
                row = cur.fetchone()
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return self.get_document(row[0]) if row else None

    def fail_document(self, doc_id: str, error: str) -> None:
        """标记失败。向量库里该文档的块不做处理，修好问题后重新触发即可。"""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        "UPDATE {}.documents SET status = 'failed', error = %s, "
                        "updated_at = NOW() WHERE doc_id = %s"
                    ).format(self._schema),
                    (error[:2000], doc_id),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def fail_queued(self, error: str) -> int:
        """把所有 queued 文档置为失败（worker 无法启动等基础设施问题）。"""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        "UPDATE {}.documents SET status = 'failed', error = %s, "
                        "updated_at = NOW() WHERE status = 'queued'"
                    ).format(self._schema),
                    (error[:2000],),
                )
                count = cur.rowcount
            self.conn.commit()
            return count
        except Exception:
            self.conn.rollback()
            raise

    def fail_stale(self, grace_seconds: int, error: str) -> int:
        """worker 已不在时，把停留超过宽限期的 queued/processing 文档置为失败。"""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        "UPDATE {}.documents SET status = 'failed', error = %s, "
                        "updated_at = NOW() WHERE status = ANY(%s) "
                        "AND updated_at < NOW() - make_interval(secs => %s)"
                    ).format(self._schema),
                    (error, list(_ACTIVE), grace_seconds),
                )
                count = cur.rowcount
            self.conn.commit()
            return count
        except Exception:
            self.conn.rollback()
            raise

    # ---- 块 ----

    def mark_processed(
        self,
        doc_id: str,
        *,
        chunk_count: int,
        ocr_needed: bool,
        embedding_model: str,
        embedding_dim: int,
        splitter: str,
    ) -> None:
        """向量入库成功后置为 ok，并记录块数与处理信息。"""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        "UPDATE {}.documents SET status = 'ok', error = NULL, chunk_count = %s, "
                        "ocr_needed = %s, embedding_model = %s, embedding_dim = %s, "
                        "splitter = %s, processed_at = NOW(), updated_at = NOW() "
                        "WHERE doc_id = %s"
                    ).format(self._schema),
                    (chunk_count, ocr_needed, embedding_model, embedding_dim, splitter, doc_id),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def get_documents_by_ids(self, doc_ids: list[str]) -> dict[str, dict[str, Any]]:
        if not doc_ids:
            return {}
        with self.conn.cursor() as cur:
            cur.execute(
                self._doc_select() + sql.SQL(" WHERE d.doc_id = ANY(%s)"),
                (list(doc_ids),),
            )
            rows = [self._doc_row(row) for row in cur.fetchall()]
        self.conn.rollback()
        return {row["doc_id"]: row for row in rows}

    def list_indexed_documents(self) -> list[dict[str, Any]]:
        """已入库（ok 且有块）的文档，供 BM25 建索引时取标题。"""
        with self.conn.cursor() as cur:
            cur.execute(
                self._doc_select()
                + sql.SQL(" WHERE d.status = 'ok' AND d.chunk_count > 0 ORDER BY d.doc_id")
            )
            rows = [self._doc_row(row) for row in cur.fetchall()]
        self.conn.rollback()
        return rows

    def doc_ids_in_category(self, category: str) -> list[str]:
        """某个类别下已入库（ok 且有块）的文档 id，用于检索时按类别过滤。"""
        with self.conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    "SELECT doc_id FROM {}.documents "
                    "WHERE status = 'ok' AND chunk_count > 0 AND category = %s ORDER BY doc_id"
                ).format(self._schema),
                (category,),
            )
            rows = [row[0] for row in cur.fetchall()]
        self.conn.rollback()
        return rows

    def corpus_version(self) -> tuple[int, str]:
        """已入库语料的版本：(块数合计, 最近更新时间)。入库、删除、改标题任一发生都会变。"""
        with self.conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    "SELECT COALESCE(SUM(chunk_count), 0), COALESCE(MAX(updated_at)::text, '') "
                    "FROM {}.documents WHERE status = 'ok' AND chunk_count > 0"
                ).format(self._schema)
            )
            row = cur.fetchone()
        self.conn.rollback()
        return (int(row[0]), str(row[1]))
