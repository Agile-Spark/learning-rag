"""LlamaIndex PGVectorStore 工厂。

- 向量表是 {schema}.data_chunks，由 PGVectorStore 自己建（含 HNSW 余弦索引），在这里就地初始化：
  PGVectorStore 的惰性初始化不是线程安全的，Agent 的向量路与 BM25 路并行时会在首次使用撞车。
  数据库与 vector 扩展仍由人预先准备；扩展已存在时它执行的 CREATE EXTENSION IF NOT EXISTS 是空操作。
- PGVectorStore 要求同时提供同步与异步引擎。这里只用同步；异步引擎是惰性的，不使用就不会连接。
- schema 与模型名、维度的绑定校验（R8）仍然在这里执行，LlamaIndex 自己没有这一层。
"""

from __future__ import annotations

import asyncio

from llama_index.vector_stores.postgres import PGVectorStore
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from rag_agent.infrastructure.schema_bind import assert_schema_binding

TABLE_NAME = "chunks"  # 物理表名为 data_chunks
_INIT_PROBE = "__init_probe__"  # 一次不会命中任何行的查询，用来触发初始化
HNSW_KWARGS = {
    "hnsw_m": 16,
    "hnsw_ef_construction": 64,
    "hnsw_ef_search": 40,
    "hnsw_dist_method": "vector_cosine_ops",
}


def build_vector_store(
    database_url: str, schema: str, *, model_name: str, dim: int
) -> PGVectorStore:
    assert_schema_binding(schema, model_name, dim)
    url = make_url(database_url)
    engine = create_engine(url.set(drivername="postgresql+psycopg2"), pool_pre_ping=True)
    async_engine = create_async_engine(url.set(drivername="postgresql+asyncpg"))
    vector_store = PGVectorStore(
        engine=engine,
        async_engine=async_engine,
        schema_name=schema,
        table_name=TABLE_NAME,
        embed_dim=dim,
        use_jsonb=True,
        hybrid_search=False,  # 内置的 tsvector 对中文无效，关键词检索走自定义 BM25 检索器
        hnsw_kwargs=dict(HNSW_KWARGS),
        indexed_metadata_keys={("doc_id", "text")},
        perform_setup=True,
        initialization_fail_on_error=True,
    )
    vector_store.get_nodes(node_ids=[_INIT_PROBE])
    return vector_store


def close_vector_store(vector_store: PGVectorStore) -> None:
    """同步环境（worker 进程、测试）里释放连接池。"""
    asyncio.run(vector_store.close())
