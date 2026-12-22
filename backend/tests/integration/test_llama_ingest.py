"""LlamaIndex 入库流程：删旧写新、向量化失败不动旧数据、节点结构。"""

from __future__ import annotations

from pathlib import Path

import pytest
from llama_index.core.schema import MetadataMode
from llama_index.core.vector_stores.types import MetadataFilter, MetadataFilters
from llama_index.vector_stores.postgres import PGVectorStore
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import ARTICLE_PAGES, make_pdf

from rag_agent.rag.adapters.embedding import LlamaEmbedding
from rag_agent.rag.ingestion.pipeline import ingest_pdf

pytestmark = pytest.mark.integration


def _ingest(path: Path, store: PGVectorStore, doc_id: str = "d1", embedder=None):
    return ingest_pdf(
        path,
        doc_id=doc_id,
        profile="auto",
        company_id="T01",
        embed_model=LlamaEmbedding(embedder or FakeEmbedder()),
        vector_store=store,
    )


def _stored(store: PGVectorStore, doc_id: str = "d1"):
    filters = MetadataFilters(filters=[MetadataFilter(key="doc_id", value=doc_id)])
    return sorted(store.get_nodes(filters=filters), key=lambda n: n.metadata["chunk_index"])


def test_ingest_writes_nodes_with_expected_shape(vector_store: PGVectorStore, tmp_path: Path):
    path = make_pdf(tmp_path / "a.pdf", ARTICLE_PAGES)
    result = _ingest(path, vector_store)
    nodes = _stored(vector_store)
    assert result.chunk_count == len(nodes) > 0
    assert result.splitter == "articles"
    assert [n.node_id for n in nodes] == [f"d1:{i}" for i in range(len(nodes))]
    first = nodes[0]
    assert first.ref_doc_id == "d1"
    assert first.metadata["company_id"] == "T01"
    assert first.embedding is not None and len(first.embedding) == 1024
    # 标题与类别不进向量库，检索后再回填
    assert "title" not in first.metadata and "category" not in first.metadata
    assert first.get_content(MetadataMode.EMBED) == first.text


def test_reingest_replaces_instead_of_duplicating(vector_store: PGVectorStore, tmp_path: Path):
    path = make_pdf(tmp_path / "a.pdf", ARTICLE_PAGES)
    first = _ingest(path, vector_store)
    second = _ingest(path, vector_store)
    assert second.chunk_count == first.chunk_count
    assert len(_stored(vector_store)) == first.chunk_count


def test_reingest_with_fewer_chunks_leaves_no_stale_nodes(
    vector_store: PGVectorStore, tmp_path: Path
):
    long_pdf = make_pdf(tmp_path / "long.pdf", ARTICLE_PAGES)
    short_pdf = make_pdf(tmp_path / "short.pdf", ["第一章 总则\n第一条 只有这一条。"])
    before = _ingest(long_pdf, vector_store)
    after = _ingest(short_pdf, vector_store)
    assert after.chunk_count < before.chunk_count
    assert len(_stored(vector_store)) == after.chunk_count


def test_embedding_failure_keeps_old_nodes(vector_store: PGVectorStore, tmp_path: Path):
    path = make_pdf(tmp_path / "a.pdf", ARTICLE_PAGES)
    count = _ingest(path, vector_store).chunk_count

    class Boom(FakeEmbedder):
        def embed(self, texts):
            raise RuntimeError("模型挂了")

    with pytest.raises(RuntimeError, match="模型挂了"):
        _ingest(path, vector_store, embedder=Boom())
    assert len(_stored(vector_store)) == count


def test_documents_do_not_affect_each_other(vector_store: PGVectorStore, tmp_path: Path):
    path = make_pdf(tmp_path / "a.pdf", ARTICLE_PAGES)
    _ingest(path, vector_store, "d1")
    _ingest(path, vector_store, "d2")
    vector_store.delete("d1")
    assert _stored(vector_store, "d1") == []
    assert _stored(vector_store, "d2")


def test_blank_pdf_raises(vector_store: PGVectorStore, tmp_path: Path):
    path = make_pdf(tmp_path / "blank.pdf", [" "])
    with pytest.raises(ValueError, match="未解析到可用文本"):
        _ingest(path, vector_store)
