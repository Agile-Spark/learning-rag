from pathlib import Path

import pytest
from tests.integration.helpers import copy_sample_tree

from rag_ingest.config import load_settings
from rag_ingest.pipeline import ingest

pytestmark = pytest.mark.integration

SAMPLES = [
    ("现行制度", "舆情管理办法.pdf"),
    ("现行制度", "业务接待管理办法.pdf"),
]


def test_ingest_writes_documents_and_chunks(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, SAMPLES)
    report = ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    assert report["success"]["count"] == 2
    assert report["failed"]["count"] == 0
    assert report["documents"] == store.document_count() == 2
    assert report["chunks"] == store.chunk_count() > 0
    sample_id = None
    for entry in entries:
        if entry.name == "舆情管理办法.pdf":
            sample_id = f"002109:现行制度:舆情管理办法:{entry.date}"
    assert sample_id
    metadata = store.fetch_chunk_metadata(sample_id)
    assert metadata
    for key in (
        "source_path",
        "doc_id",
        "kind",
        "version_date",
        "content_sha256",
        "chunk_index",
        "title",
        "page",
        "company_id",
        "ocr_needed",
    ):
        assert key in metadata[0]


def test_embedder_unavailable_aborts_without_recording_failures(store, tmp_path: Path) -> None:
    from rag_ingest.protocols import EmbedderUnavailableError

    class _Broken:
        model_name = "fake"
        dim = 1024

        def embed(self, texts):
            raise EmbedderUnavailableError("模型不可用")

    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, SAMPLES)
    with pytest.raises(EmbedderUnavailableError):
        ingest(settings, store, root=str(root), entries=entries, embedder=_Broken())
    assert store.document_count() == 0
