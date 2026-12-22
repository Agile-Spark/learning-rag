"""从向量库按文档读取节点，不读向量列。

PGVectorStore.get_nodes 会把 1024 维向量一并取出；BM25 建索引和块预览都用不到，
所以这里直接查 data_chunks 的 text 与 metadata_ 两列，再用 LlamaIndex 自己的函数还原节点。
"""

from __future__ import annotations

from llama_index.core.schema import BaseNode
from llama_index.core.vector_stores.utils import metadata_dict_to_node
from llama_index.vector_stores.postgres import PGVectorStore
from sqlalchemy import text


def load_document_nodes(vector_store: PGVectorStore, doc_id: str) -> list[BaseNode]:
    """取某份文档的全部节点（无 embedding），按 chunk_index 排序。"""
    engine = vector_store.client  # build_vector_store 已完成初始化
    assert engine is not None
    quote = engine.dialect.identifier_preparer.quote
    table = f"{quote(vector_store.schema_name)}.{quote('data_' + vector_store.table_name)}"
    statement = text(
        f"SELECT node_id, text, metadata_ FROM {table} WHERE metadata_->>'doc_id' = :doc_id"
    )
    with engine.connect() as conn:
        rows = conn.execute(statement, {"doc_id": doc_id}).fetchall()
    nodes: list[BaseNode] = []
    for row in rows:
        node = metadata_dict_to_node(row.metadata_)
        node.set_content(str(row.text))
        nodes.append(node)
    nodes.sort(key=lambda node: int(node.metadata.get("chunk_index", 0)))
    return nodes
