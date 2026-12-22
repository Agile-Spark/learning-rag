from pathlib import Path

import pytest
from tests.integration.helpers import copy_sample_tree

from rag_ingest.config import load_settings
from rag_ingest.pipeline import ingest

pytestmark = pytest.mark.integration


def test_one_corrupt_file_does_not_stop_others(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(
        tmp_path,
        [("现行制度", "舆情管理办法.pdf"), ("现行制度", "市值管理制度.pdf")],
    )
    bad = root / "现行制度" / "市值管理制度.pdf"
    bad.write_bytes(b"this is not a pdf")
    report = ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    assert report["failed"]["count"] == 1
    assert report["success"]["count"] == 1
    good_date = next(e.date for e in entries if e.name == "舆情管理办法.pdf")
    bad_date = next(e.date for e in entries if e.name == "市值管理制度.pdf")
    good_id = f"002109:现行制度:舆情管理办法:{good_date}"
    bad_id = f"002109:现行制度:市值管理制度:{bad_date}"
    assert store.get_document(good_id)["status"] == "ok"
    failed = store.get_document(bad_id)
    assert failed is not None
    assert failed["status"] == "failed"
    assert failed["error"]
