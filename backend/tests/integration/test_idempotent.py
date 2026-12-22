from pathlib import Path

import pytest
from tests.integration.helpers import copy_sample_tree

from rag_ingest.config import load_settings
from rag_ingest.pipeline import ingest

pytestmark = pytest.mark.integration


def test_second_ingest_skips_unchanged(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, [("现行制度", "舆情管理办法.pdf")])
    first = ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    docs = store.document_count()
    chunks = store.chunk_count()
    second = ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    assert first["success"]["count"] == 1
    assert second["skipped"]["count"] == 1
    assert second["success"]["count"] == 0
    assert store.document_count() == docs
    assert store.chunk_count() == chunks
