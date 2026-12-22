"""分词 / BM25 / RRF 融合 / BM25 语料缓存（全部离线，不依赖数据库和模型）。"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import pytest
from llama_index.core.llms import MockLLM
from llama_index.core.retrievers import BaseRetriever
from llama_index.core.retrievers.fusion_retriever import FUSION_MODES
from llama_index.core.schema import NodeWithScore, TextNode

from rag_agent.rag.retrieval.bm25 import Bm25Index
from rag_agent.rag.retrieval.retrievers import (
    Bm25Corpus,
    RoutedNodeWithScore,
    RrfFusionRetriever,
    ZhBm25Retriever,
)
from rag_agent.rag.retrieval.search import candidate_count
from rag_agent.rag.retrieval.tokenizer import get_tokenizer, tokenize_bigram, tokenize_jieba

# ---- 分词 ----


def test_jieba_splits_words_and_drops_stopwords_and_punctuation() -> None:
    tokens = tokenize_jieba("员工迟到怎么处理？")
    assert "员工" in tokens
    assert "迟到" in tokens
    assert "处理" in tokens
    assert "怎么" not in tokens
    assert "？" not in tokens


def test_bigram_tokens() -> None:
    assert tokenize_bigram("员工迟到") == ["员工", "工迟", "迟到"]
    assert tokenize_bigram("第5条 ABC") == ["第", "5", "条", "abc"]
    assert tokenize_bigram("好") == ["好"]


def test_unknown_tokenizer_rejected() -> None:
    with pytest.raises(ValueError, match="未知分词器"):
        get_tokenizer("nope")


# ---- BM25 ----


def _index() -> Bm25Index:
    return Bm25Index(
        [
            ["员工", "迟到", "处罚"],
            ["员工", "请假", "审批"],
            ["印章", "管理", "审批"],
        ]
    )


def test_bm25_ranks_matching_documents_first() -> None:
    hits = _index().search(["迟到", "处罚"], top_k=3)
    assert [i for i, _ in hits] == [0]
    assert hits[0][1] > 0


def test_bm25_rare_term_outweighs_common_term() -> None:
    # 「审批」出现在 2 篇，「印章」只在 1 篇：同时查询时印章文档应排第一。
    hits = _index().search(["审批", "印章"], top_k=3)
    assert hits[0][0] == 2


def test_bm25_no_match_and_empty() -> None:
    assert _index().search(["不存在"], top_k=3) == []
    assert Bm25Index([]).search(["员工"], top_k=3) == []
    assert _index().search([], top_k=3) == []


def test_bm25_top_k_and_deterministic_ties() -> None:
    index = Bm25Index([["a"], ["a"], ["a"]])
    assert [i for i, _ in index.search(["a"], top_k=2)] == [0, 1]


# ---- RRF 融合 ----


class StaticRetriever(BaseRetriever):
    def __init__(self, items: list[NodeWithScore]) -> None:
        self._items = items
        super().__init__()

    def _retrieve(self, query_bundle: Any) -> list[NodeWithScore]:
        return list(self._items)


def _item(node_id: str, score: float, text: str | None = None) -> NodeWithScore:
    return NodeWithScore(node=TextNode(id_=node_id, text=text or node_id), score=score)


def _fusion(*routes: list[NodeWithScore], top_k: int = 10) -> RrfFusionRetriever:
    return RrfFusionRetriever(
        [StaticRetriever(route) for route in routes],
        llm=MockLLM(),
        mode=FUSION_MODES.RECIPROCAL_RANK,
        similarity_top_k=top_k,
        num_queries=1,
        use_async=False,
    )


def test_rrf_rewards_agreement_between_rankings() -> None:
    hits = _fusion(
        [_item("a", 0.9), _item("b", 0.8), _item("c", 0.7)],
        [_item("b", 5.0), _item("a", 4.0), _item("d", 3.0)],
    ).retrieve("q")
    scores = {h.node.node_id: h.score for h in hits}
    assert scores["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["a"] > scores["c"]
    assert scores["c"] == pytest.approx(scores["d"])  # 各自只在一路排第 3
    assert set(scores) == {"a", "b", "c", "d"}


def test_rrf_keeps_chunks_with_identical_text_but_different_ids() -> None:
    same = "本制度自发布之日起施行。"
    hits = _fusion([_item("d1:3", 0.9, same), _item("d2:5", 0.8, same)]).retrieve("q")
    assert {h.node.node_id for h in hits} == {"d1:3", "d2:5"}


def test_rrf_reports_each_route_rank_and_score() -> None:
    hits = _fusion(
        [_item("c3", 0.9), _item("c1", 0.8)],  # 路 0：向量
        [_item("c1", 7.5)],  # 路 1：BM25
    ).retrieve("q")
    assert [h.node.node_id for h in hits] == ["c1", "c3"]
    first = hits[0]
    assert isinstance(first, RoutedNodeWithScore)
    assert first.routes == {0: (2, 0.8), 1: (1, 7.5)}
    assert hits[1].routes == {0: (1, 0.9)}  # type: ignore[attr-defined]


def test_rrf_does_not_mutate_sub_retriever_results() -> None:
    route = [_item("a", 0.9)]
    _fusion(route).retrieve("q")
    assert route[0].score == 0.9


def test_rrf_respects_top_k() -> None:
    hits = _fusion([_item(f"n{i}", 1 - i / 10) for i in range(5)], top_k=2).retrieve("q")
    assert [h.node.node_id for h in hits] == ["n0", "n1"]


def test_candidate_count_bounds() -> None:
    assert candidate_count(1) == 50
    assert candidate_count(20) == 100
    assert candidate_count(50) == 200


# ---- BM25 语料（节点来自向量库，标题来自 documents） ----


def _node(doc_id: str, index: int, text: str) -> TextNode:
    return TextNode(id_=f"{doc_id}:{index}", text=text, metadata={"chunk_index": index})


class FakeVectorStore:
    """节点读取由 monkeypatch 的 load_document_nodes 代替，这里只负责计数。"""

    def __init__(self, nodes: dict[str, list[TextNode]]) -> None:
        self.nodes = nodes
        self.loads = 0


@pytest.fixture(autouse=True)
def _patch_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    def load(vector_store: FakeVectorStore, doc_id: str) -> list[TextNode]:
        vector_store.loads += 1
        return list(vector_store.nodes[doc_id])

    monkeypatch.setattr("rag_agent.rag.retrieval.retrievers.load_document_nodes", load)


class FakeDocs:
    def __init__(self, titles: dict[str, str]) -> None:
        self.titles = titles
        self.stamp = "v1"

    def corpus_version(self) -> tuple[int, str]:
        return (len(self.titles), self.stamp)

    def list_indexed_documents(self) -> list[dict[str, Any]]:
        return [{"doc_id": d, "title": t} for d, t in self.titles.items()]


def _corpus(vector_store: FakeVectorStore, docs: FakeDocs) -> Bm25Corpus:
    @contextmanager
    def open_docs():
        yield docs

    return Bm25Corpus(vector_store, open_docs)  # type: ignore[arg-type]


def test_bm25_retriever_finds_by_text_and_by_title() -> None:
    vector_store = FakeVectorStore(
        {
            "d1": [_node("d1", 0, "员工迟到超过三十分钟按旷工半天处理。")],
            "d2": [_node("d2", 0, "公章不得带出办公楼使用。")],
        }
    )
    corpus = _corpus(vector_store, FakeDocs({"d1": "考勤管理制度", "d2": "印章管理制度"}))
    by_text = ZhBm25Retriever(corpus, 3).retrieve("员工迟到怎么处理")
    assert by_text[0].node.node_id == "d1:0"
    by_title = ZhBm25Retriever(corpus, 3).retrieve("印章管理制度")
    assert by_title[0].node.node_id == "d2:0"


def test_bm25_corpus_reloads_only_when_version_changes() -> None:
    vector_store = FakeVectorStore({"d1": [_node("d1", 0, "员工迟到")]})
    docs = FakeDocs({"d1": "考勤"})
    corpus = _corpus(vector_store, docs)
    ZhBm25Retriever(corpus, 3).retrieve("员工")
    ZhBm25Retriever(corpus, 3).retrieve("迟到")
    assert vector_store.loads == 1
    docs.stamp = "v2"  # 例如改了标题
    ZhBm25Retriever(corpus, 3).retrieve("员工")
    assert vector_store.loads == 2


def test_bm25_corpus_empty_returns_nothing() -> None:
    corpus = _corpus(FakeVectorStore({}), FakeDocs({}))
    assert ZhBm25Retriever(corpus, 3).retrieve("员工") == []
