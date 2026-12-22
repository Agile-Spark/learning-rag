"""PostgreSQL + pgvector 存储。schema 名一律 Identifier 转义。"""

from __future__ import annotations

from typing import Any

from psycopg import Connection, sql
from psycopg.types.json import Jsonb

from rag_ingest.config import EMBEDDING_DIM
from rag_ingest.schema_bind import assert_schema_binding, validate_schema_name


class StoreError(Exception):
    """写入或校验失败。"""


class PgVectorStore:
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

    def validate_embedding(self, model_name: str, dim: int, vector: list[float]) -> None:
        if model_name != self.model_name:
            raise StoreError(f"模型名不一致：schema 绑定 {self.model_name}，写入 {model_name}。")
        if dim != self.dim or dim != EMBEDDING_DIM:
            raise StoreError(f"维度不一致：期望 {self.dim}，收到 {dim}。")
        if len(vector) != self.dim:
            raise StoreError(f"向量长度不一致：期望 {self.dim}，收到 {len(vector)}。")

    def document_count(self) -> int:
        with self.conn.cursor() as cur:
            cur.execute(sql.SQL("SELECT COUNT(*) FROM {}.documents").format(self._schema))
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def chunk_count(self) -> int:
        with self.conn.cursor() as cur:
            cur.execute(sql.SQL("SELECT COUNT(*) FROM {}.chunks").format(self._schema))
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        with self.conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    "SELECT doc_id, source_path, source_root, content_sha256, kind, doc_key, "
                    "title, version_date, status, embedding_model, embedding_dim, ocr_needed, "
                    "error, metadata FROM {}.documents WHERE doc_id = %s"
                ).format(self._schema),
                (doc_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        keys = [
            "doc_id",
            "source_path",
            "source_root",
            "content_sha256",
            "kind",
            "doc_key",
            "title",
            "version_date",
            "status",
            "embedding_model",
            "embedding_dim",
            "ocr_needed",
            "error",
            "metadata",
        ]
        return dict(zip(keys, row, strict=True))

    def list_documents(self) -> list[dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    "SELECT doc_id, source_path, source_root, content_sha256, status "
                    "FROM {}.documents"
                ).format(self._schema)
            )
            rows = cur.fetchall()
        return [
            {
                "doc_id": row[0],
                "source_path": row[1],
                "source_root": row[2],
                "content_sha256": row[3],
                "status": row[4],
            }
            for row in rows
        ]

    def list_chunk_ids(self, doc_id: str) -> list[str]:
        with self.conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    "SELECT chunk_id FROM {}.chunks WHERE doc_id = %s ORDER BY chunk_index"
                ).format(self._schema),
                (doc_id,),
            )
            return [row[0] for row in cur.fetchall()]

    def replace_document(
        self,
        document: dict[str, Any],
        chunks: list[dict[str, Any]],
        *,
        fail_after_delete: bool = False,
    ) -> None:
        self.validate_embedding(
            document["embedding_model"],
            int(document["embedding_dim"]),
            chunks[0]["embedding"] if chunks else [0.0] * self.dim,
        )
        for chunk in chunks:
            self.validate_embedding(
                document["embedding_model"],
                int(document["embedding_dim"]),
                chunk["embedding"],
            )
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL("DELETE FROM {}.chunks WHERE doc_id = %s").format(self._schema),
                    (document["doc_id"],),
                )
                if fail_after_delete:
                    raise StoreError("injected failure during replace")
                cur.execute(
                    sql.SQL("DELETE FROM {}.documents WHERE doc_id = %s").format(self._schema),
                    (document["doc_id"],),
                )
                cur.execute(
                    sql.SQL(
                        """
                        INSERT INTO {}.documents (
                            doc_id, source_path, source_root, content_sha256, kind, doc_key,
                            title, version_date, status, embedding_model, embedding_dim,
                            ocr_needed, error, metadata
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        """
                    ).format(self._schema),
                    (
                        document["doc_id"],
                        document["source_path"],
                        document["source_root"],
                        document["content_sha256"],
                        document["kind"],
                        document["doc_key"],
                        document["title"],
                        document["version_date"],
                        document["status"],
                        document["embedding_model"],
                        document["embedding_dim"],
                        document["ocr_needed"],
                        document.get("error"),
                        Jsonb(document.get("metadata") or {}),
                    ),
                )
                for chunk in chunks:
                    cur.execute(
                        sql.SQL(
                            """
                            INSERT INTO {}.chunks (
                                chunk_id, doc_id, chunk_index, text, metadata, embedding
                            ) VALUES (%s, %s, %s, %s, %s, %s)
                            """
                        ).format(self._schema),
                        (
                            chunk["chunk_id"],
                            document["doc_id"],
                            chunk["chunk_index"],
                            chunk["text"],
                            Jsonb(chunk["metadata"]),
                            chunk["embedding"],
                        ),
                    )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def record_failure(self, document: dict[str, Any]) -> None:
        existing = self.get_document(document["doc_id"])
        if existing and existing["status"] == "ok":
            return
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL("DELETE FROM {}.chunks WHERE doc_id = %s").format(self._schema),
                    (document["doc_id"],),
                )
                cur.execute(
                    sql.SQL("DELETE FROM {}.documents WHERE doc_id = %s").format(self._schema),
                    (document["doc_id"],),
                )
                cur.execute(
                    sql.SQL(
                        """
                        INSERT INTO {}.documents (
                            doc_id, source_path, source_root, content_sha256, kind, doc_key,
                            title, version_date, status, embedding_model, embedding_dim,
                            ocr_needed, error, metadata
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        """
                    ).format(self._schema),
                    (
                        document["doc_id"],
                        document["source_path"],
                        document["source_root"],
                        document["content_sha256"],
                        document["kind"],
                        document["doc_key"],
                        document["title"],
                        document["version_date"],
                        "failed",
                        document["embedding_model"],
                        document["embedding_dim"],
                        document.get("ocr_needed", False),
                        document.get("error"),
                        Jsonb(document.get("metadata") or {}),
                    ),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def delete_document(self, doc_id: str) -> None:
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    sql.SQL("DELETE FROM {}.chunks WHERE doc_id = %s").format(self._schema),
                    (doc_id,),
                )
                cur.execute(
                    sql.SQL("DELETE FROM {}.documents WHERE doc_id = %s").format(self._schema),
                    (doc_id,),
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def fetch_chunk_metadata(self, doc_id: str) -> list[dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    "SELECT metadata FROM {}.chunks WHERE doc_id = %s ORDER BY chunk_index"
                ).format(self._schema),
                (doc_id,),
            )
            return [row[0] for row in cur.fetchall()]

    def search(self, query_vec: list[float], top_k: int) -> list[dict[str, Any]]:
        """按余弦距离返回 top_k 块。score = 1 - 余弦距离，即归一化向量的余弦相似度。"""
        if len(query_vec) != self.dim:
            raise StoreError(f"查询向量长度不一致：期望 {self.dim}，收到 {len(query_vec)}。")
        if top_k < 1:
            raise StoreError("top_k 必须为正整数。")
        with self.conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    SELECT c.chunk_id, c.doc_id, d.title, d.kind, c.chunk_index, c.text,
                           c.metadata, 1 - (c.embedding <=> %s::vector) AS score
                    FROM {}.chunks c
                    JOIN {}.documents d ON d.doc_id = c.doc_id
                    ORDER BY c.embedding <=> %s::vector
                    LIMIT %s
                    """
                ).format(self._schema, self._schema),
                (query_vec, query_vec, top_k),
            )
            rows = cur.fetchall()
        keys = ["chunk_id", "doc_id", "title", "kind", "chunk_index", "text", "metadata", "score"]
        return [dict(zip(keys, row, strict=True)) for row in rows]
