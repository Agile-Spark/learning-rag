"""检索入口：vector / bm25 / hybrid 三种方式，以及管理后台的块预览。

返回的每个命中都带：chunk_id、doc_id、title、category、chunk_index、text、metadata，
以及 score（当前方式的主分数）、vector_rank/vector_score、bm25_rank/bm25_score
（没命中的那一路为 None）。score 的含义：vector=余弦相似度；bm25=BM25 分数；hybrid=RRF 分数。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from llama_index.core import VectorStoreIndex
from llama_index.core.llms import MockLLM
from llama_index.core.retrievers.fusion_retriever import FUSION_MODES
from llama_index.core.schema import BaseNode, MetadataMode, NodeWithScore
from llama_index.vector_stores.postgres import PGVectorStore

from rag_agent.rag.adapters.embedding import LlamaEmbedding
from rag_agent.rag.retrieval.nodes import load_document_nodes
from rag_agent.rag.retrieval.retrievers import (
    Bm25Corpus,
    DocStoreFactory,
    HydrateDocInfo,
    RoutedNodeWithScore,
    RrfFusionRetriever,
    ZhBm25Retriever,
    hydrate_node,
    rrf_merge,
)

SEARCH_MODES = ("vector", "bm25", "hybrid")
CANDIDATE_MULTIPLIER = 5
CANDIDATE_MIN = 50
CANDIDATE_MAX = 200


def candidate_count(top_k: int) -> int:
    """hybrid 每一路先取多少候选再融合。"""
    return min(max(top_k * CANDIDATE_MULTIPLIER, CANDIDATE_MIN), CANDIDATE_MAX)


def _hit(
    item: NodeWithScore,
    *,
    vector: tuple[int, float] | None,
    bm25: tuple[int, float] | None,
) -> dict[str, Any]:
    node = item.node
    metadata = dict(node.metadata)
    return {
        "chunk_id": node.node_id,
        "doc_id": metadata["doc_id"],
        "title": metadata["title"],
        "category": metadata["category"],
        "chunk_index": metadata.get("chunk_index"),
        "text": node.get_content(MetadataMode.NONE),
        "metadata": metadata,
        "score": float(item.score or 0.0),
        "vector_rank": vector[0] if vector else None,
        "vector_score": vector[1] if vector else None,
        "bm25_rank": bm25[0] if bm25 else None,
        "bm25_score": bm25[1] if bm25 else None,
    }


def fuse_hits(
    dense: list[dict[str, Any]], sparse: list[dict[str, Any]], top_k: int
) -> list[dict[str, Any]]:
    """把向量路与 BM25 路的命中按 RRF 融合（与 hybrid 模式同一套规则），取前 top_k。

    输入是 SearchService.dense / sparse 返回的命中；结果里 score 是 RRF 分数，
    vector_* / bm25_* 保留各路自己的名次与分数。
    """
    by_id: dict[str, dict[str, Any]] = {}
    for hit in [*dense, *sparse]:
        by_id.setdefault(hit["chunk_id"], hit)
    ranked = {
        0: [(hit["chunk_id"], hit["vector_score"]) for hit in dense],
        1: [(hit["chunk_id"], hit["bm25_score"]) for hit in sparse],
    }
    fused: list[dict[str, Any]] = []
    for chunk_id, score, routes in rrf_merge(ranked)[:top_k]:
        vector, bm25 = routes.get(0), routes.get(1)
        fused.append(
            {
                **by_id[chunk_id],
                "score": score,
                "vector_rank": vector[0] if vector else None,
                "vector_score": vector[1] if vector else None,
                "bm25_rank": bm25[0] if bm25 else None,
                "bm25_score": bm25[1] if bm25 else None,
            }
        )
    return fused


class SearchService:
    def __init__(
        self,
        vector_store: PGVectorStore,
        docs: DocStoreFactory,
        embed_model: Callable[[], LlamaEmbedding],
        tokenizer: str,
    ) -> None:
        self._vector_store = vector_store
        self._embed_model = embed_model  # 惰性：bm25 模式不会触发模型加载
        self._corpus = Bm25Corpus(vector_store, docs, tokenizer)
        self._hydrate = HydrateDocInfo(docs)

    def _vector_retriever(self, top_k: int):
        index = VectorStoreIndex.from_vector_store(
            self._vector_store, embed_model=self._embed_model()
        )
        return index.as_retriever(similarity_top_k=top_k)

    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        """只走向量路。命中带 vector_rank / vector_score。"""
        nodes = self._hydrate.postprocess_nodes(self._vector_retriever(top_k).retrieve(query))
        return [
            _hit(item, vector=(rank, float(item.score or 0.0)), bm25=None)
            for rank, item in enumerate(nodes, start=1)
        ]

    def sparse(self, query: str, top_k: int) -> list[dict[str, Any]]:
        """只走 BM25 路。命中带 bm25_rank / bm25_score。"""
        nodes = self._hydrate.postprocess_nodes(
            ZhBm25Retriever(self._corpus, top_k).retrieve(query)
        )
        return [
            _hit(item, vector=None, bm25=(rank, float(item.score or 0.0)))
            for rank, item in enumerate(nodes, start=1)
        ]

    def search(self, query: str, top_k: int, mode: str) -> list[dict[str, Any]]:
        if mode not in SEARCH_MODES:
            raise ValueError(f"mode 只能是 {'、'.join(SEARCH_MODES)}，收到 {mode}。")
        if mode == "vector":
            return self.dense(query, top_k)
        if mode == "bm25":
            return self.sparse(query, top_k)

        n = candidate_count(top_k)
        fusion = RrfFusionRetriever(
            [self._vector_retriever(n), ZhBm25Retriever(self._corpus, n)],
            llm=MockLLM(),  # 只做一路查询，用不到 LLM；显式给个占位，避免回退到默认的 OpenAI
            mode=FUSION_MODES.RECIPROCAL_RANK,
            similarity_top_k=top_k,
            num_queries=1,
            use_async=False,
        )
        fused = self._hydrate.postprocess_nodes(fusion.retrieve(query))
        hits = []
        for item in fused:
            routes = item.routes if isinstance(item, RoutedNodeWithScore) else {}
            hits.append(_hit(item, vector=routes.get(0), bm25=routes.get(1)))
        return hits


def chunk_page(
    vector_store: PGVectorStore, doc: dict[str, Any], page: int, page_size: int
) -> tuple[list[dict[str, Any]], int]:
    """某份文档的块（按 chunk_index），在内存里分页：PGVectorStore 的 get_nodes 不支持分页。"""
    nodes: list[BaseNode] = load_document_nodes(vector_store, doc["doc_id"])
    start = (page - 1) * page_size
    items = []
    for node in nodes[start : start + page_size]:
        hydrated = hydrate_node(node, doc)
        items.append(
            {
                "chunk_id": hydrated.node_id,
                "chunk_index": hydrated.metadata.get("chunk_index"),
                "text": hydrated.get_content(MetadataMode.NONE),
                "metadata": dict(hydrated.metadata),
            }
        )
    return items, len(nodes)
