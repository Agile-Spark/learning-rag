from pathlib import Path

import pymupdf
import pytest
from tests.integration.helpers import copy_sample_tree

from rag_ingest.config import load_settings
from rag_ingest.pipeline import ingest
from rag_ingest.store.pgvector import StoreError

pytestmark = pytest.mark.integration


def _rewrite_pdf(path: Path) -> None:
    doc = pymupdf.open(path)
    page = doc[0]
    page.insert_text((72, 72), "REPLACE-TEST")
    tmp = path.with_suffix(".tmp.pdf")
    doc.save(tmp)
    doc.close()
    tmp.replace(path)


def test_content_change_replaces_chunks(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, [("现行制度", "舆情管理办法.pdf")])
    ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    doc_id = f"002109:现行制度:舆情管理办法:{entries[0].date}"
    old_ids = store.list_chunk_ids(doc_id)
    old_hash = store.get_document(doc_id)["content_sha256"]
    _rewrite_pdf(root / "现行制度" / "舆情管理办法.pdf")
    report = ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    new_ids = store.list_chunk_ids(doc_id)
    new_hash = store.get_document(doc_id)["content_sha256"]
    assert report["success"]["count"] == 1
    assert new_hash != old_hash
    metadata = store.fetch_chunk_metadata(doc_id)
    assert metadata
    assert metadata[0]["content_sha256"] == new_hash
    assert store.chunk_count() == len(new_ids)
    assert old_ids


def test_replace_failure_rolls_back(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, [("现行制度", "舆情管理办法.pdf")])
    ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    doc_id = f"002109:现行制度:舆情管理办法:{entries[0].date}"
    old_ids = store.list_chunk_ids(doc_id)
    old_hash = store.get_document(doc_id)["content_sha256"]
    document = store.get_document(doc_id)
    assert document is not None
    with pytest.raises(StoreError, match="injected failure"):
        store.replace_document(
            {
                **document,
                "content_sha256": "changed",
                "embedding_model": "fake",
                "embedding_dim": 1024,
                "status": "ok",
            },
            [
                {
                    "chunk_id": f"{doc_id}:0",
                    "chunk_index": 0,
                    "text": "new",
                    "metadata": {"chunk_index": 0},
                    "embedding": [0.0] * 1024,
                }
            ],
            fail_after_delete=True,
        )
    restored = store.get_document(doc_id)
    assert restored is not None
    assert restored["content_sha256"] == old_hash
    assert store.list_chunk_ids(doc_id) == old_ids
