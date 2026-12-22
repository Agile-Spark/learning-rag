"""检索组件：中文 BM25 检索器、按节点 id 的 RRF 融合、检索后回填文档信息。

- 向量检索直接用 LlamaIndex 的 VectorStoreIndex.as_retriever（见 search.py）。
- LlamaIndex 内置的 BM25 / PGVectorStore 的 hybrid 都不适合中文，所以关键词路是自己的
  Bm25Index + 中文分词，包装成 BaseRetriever 后就能和别的检索器一起融合。
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from typing import Any

from llama_index.core.postprocessor.types import BaseNodePostprocessor
from llama_index.core.retrievers import BaseRetriever, QueryFusionRetriever
from llama_index.core.schema import (
    BaseNode,
    MetadataMode,
    NodeWithScore,
    QueryBundle,
)
from llama_index.vector_stores.postgres import PGVectorStore
from pydantic import Field, PrivateAttr

from rag_agent.knowledge.documents import DocumentStore
from rag_agent.rag.retrieval.bm25 import Bm25Index
from rag_agent.rag.retrieval.nodes import load_document_nodes
from rag_agent.rag.retrieval.tokenizer import DEFAULT_TOKENIZER, get_tokenizer

DocStoreFactory = Callable[[], AbstractContextManager[DocumentStore]]

RRF_K = 60.0  # RRF 论文推荐值，对离群名次的抑制强度

# 每一路的名次与原始分数：key 是检索路的下标，value 是 (名次, 原始分数)
Routes = dict[int, tuple[int, float]]


def rrf_merge(
    ranked: Mapping[int, Sequence[tuple[str, float]]],
) -> list[tuple[str, float, Routes]]:
    """倒数排名融合（RRF）的纯函数实现。

    ranked 的 key 是检索路的下标，value 是该路 (id, 原始分数) 列表（顺序无关，内部按分数降序重排）。
    按 id 合并；名次从 1 开始，分数 1/(k+名次)；返回 (id, 融合分数, 各路名次与分数)，
    融合分数相同按 id 排，保证结果稳定。
    """
    fused: dict[str, float] = {}
    routes: dict[str, Routes] = {}
    for route, items in ranked.items():
        for rank, (item_id, score) in enumerate(
            sorted(items, key=lambda pair: pair[1], reverse=True), start=1
        ):
            fused[item_id] = fused.get(item_id, 0.0) + 1.0 / (RRF_K + rank)
            routes.setdefault(item_id, {}).setdefault(route, (rank, float(score)))
    ordered_ids = sorted(fused, key=lambda item_id: (-fused[item_id], item_id))
    return [(item_id, fused[item_id], routes[item_id]) for item_id in ordered_ids]


class Bm25Corpus:
    """内存 BM25 语料：节点来自向量库，标题来自 documents，数据版本变了才重建。

    worker 是独立进程，入库、删除、改标题都发生在别的进程里，所以每次检索前先用一条
    轻量 SQL 取语料版本，变了才重新加载。
    """

    def __init__(
        self,
        vector_store: PGVectorStore,
        docs: DocStoreFactory,
        tokenizer: str = DEFAULT_TOKENIZER,
    ) -> None:
        self._tokenize = get_tokenizer(tokenizer)
        self._vector_store = vector_store
        self._docs = docs
        self._lock = threading.Lock()
        self._version: tuple[int, str] | None = None
        self._index = Bm25Index([])
        self._nodes: list[BaseNode] = []

    def _index_text(self, title: str, node: BaseNode) -> str:
        # 标题放进索引：制度名（如「印章管理制度」）往往不在条文里重复出现。
        return f"{title}\n{node.get_content(MetadataMode.NONE)}"

    def snapshot(self) -> tuple[Bm25Index, list[BaseNode]]:
        with self._lock:
            with self._docs() as docs:
                version = docs.corpus_version()
                if self._version is None or version != self._version:
                    indexed = docs.list_indexed_documents()
                    nodes: list[BaseNode] = []
                    titles: list[str] = []
                    for doc in indexed:
                        for node in load_document_nodes(self._vector_store, doc["doc_id"]):
                            nodes.append(node)
                            titles.append(doc["title"])
                    self._index = Bm25Index(
                        [
                            self._tokenize(self._index_text(title, node))
                            for title, node in zip(titles, nodes, strict=True)
                        ]
                    )
                    self._nodes = nodes
                    self._version = version
            return self._index, self._nodes

    def tokenize(self, text: str) -> list[str]:
        return self._tokenize(text)


class ZhBm25Retriever(BaseRetriever):
    def __init__(self, corpus: Bm25Corpus, similarity_top_k: int = 5) -> None:
        self._corpus = corpus
        self._top_k = similarity_top_k
        super().__init__()

    def _retrieve(self, query_bundle: QueryBundle) -> list[NodeWithScore]:
        index, nodes = self._corpus.snapshot()
        hits = index.search(self._corpus.tokenize(query_bundle.query_str), self._top_k)
        return [NodeWithScore(node=nodes[i], score=score) for i, score in hits]


class RoutedNodeWithScore(NodeWithScore):
    """融合结果：除了 RRF 分数，还带着各路检索自己的名次与分数。

    routes 的 key 是检索器在融合器里的下标，value 是 (名次, 原始分数)；没命中的那一路不出现。
    """

    routes: Routes = Field(default_factory=dict)


class RrfFusionRetriever(QueryFusionRetriever):
    """倒数排名融合（RRF），与 LlamaIndex 内置 reciprocal_rerank 的差别：

    - 按 node_id 合并，而不是按内容哈希，不同文档里碰巧相同的条文不会被并成一条；
    - 名次从 1 开始，分数 1/(k+名次)，与 RRF 论文一致（内置实现从 0 开始）；
    - 不修改子检索器返回的对象，并保留每一路的名次与分数，调试页面据此展示。
    """

    def _reciprocal_rerank_fusion(
        self, results: dict[tuple[str, int], list[NodeWithScore]]
    ) -> list[NodeWithScore]:
        best: dict[str, NodeWithScore] = {}
        ranked: dict[int, list[tuple[str, float]]] = {}
        for (_, retriever_index), nodes_with_scores in results.items():
            for item in nodes_with_scores:
                best.setdefault(item.node.node_id, item)
                ranked.setdefault(retriever_index, []).append(
                    (item.node.node_id, float(item.score or 0.0))
                )
        return [
            RoutedNodeWithScore(node=best[node_id].node, score=score, routes=routes)
            for node_id, score, routes in rrf_merge(ranked)
        ]


class HydrateDocInfo(BaseNodePostprocessor):
    """标题、类别、来源文件名、内容哈希只存在 documents 表，检索结果出来后再回填。

    这样改标题 / 类别不需要重新向量化，也不会出现向量库里的旧标题。
    库里已找不到文档的节点（理论上不该出现）直接丢弃。
    """

    _docs: Any = PrivateAttr()

    def __init__(self, docs: DocStoreFactory) -> None:
        super().__init__()
        self._docs = docs

    @classmethod
    def class_name(cls) -> str:
        return "HydrateDocInfo"

    def _postprocess_nodes(
        self, nodes: list[NodeWithScore], query_bundle: QueryBundle | None = None
    ) -> list[NodeWithScore]:
        if not nodes:
            return nodes
        doc_ids = list({str(item.node.ref_doc_id) for item in nodes})
        with self._docs() as docs:
            by_id = docs.get_documents_by_ids(doc_ids)
        result: list[NodeWithScore] = []
        for item in nodes:
            doc = by_id.get(str(item.node.ref_doc_id))
            if doc is None:
                continue
            result.append(item.model_copy(update={"node": hydrate_node(item.node, doc)}))
        return result


def hydrate_node(node: BaseNode, doc: dict[str, Any]) -> BaseNode:
    """返回带完整元数据的节点副本（不改原对象，BM25 语料里的节点是共享的）。"""
    metadata = {
        **node.metadata,
        "source": doc["original_name"],
        "doc_id": doc["doc_id"],
        "category": doc["category"],
        "content_sha256": doc["content_sha256"],
        "title": doc["title"],
    }
    return node.model_copy(update={"metadata": metadata})
