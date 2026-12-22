from pathlib import Path

import pytest
from tests.integration.helpers import copy_sample_tree

from rag_ingest.config import load_settings
from rag_ingest.pipeline import PipelineError, ingest

pytestmark = pytest.mark.integration

SAMPLES = [
    ("现行制度", "舆情管理办法.pdf"),
    ("现行制度", "市值管理制度.pdf"),
]


def test_removed_file_is_deleted_on_rerun(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, SAMPLES)
    ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    remaining = [entry for entry in entries if entry.name != "市值管理制度.pdf"]
    (root / "现行制度" / "市值管理制度.pdf").unlink()
    report = ingest(settings, store, root=str(root), entries=remaining, embedder=fake_embedder)
    deleted_date = next(e.date for e in entries if e.name == "市值管理制度.pdf")
    deleted_id = f"002109:现行制度:市值管理制度:{deleted_date}"
    assert deleted_id in report["deleted"]["items"]
    assert store.get_document(deleted_id) is None
    assert store.list_chunk_ids(deleted_id) == []


def test_missing_root_does_not_delete(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, [("现行制度", "舆情管理办法.pdf")])
    ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    before = store.document_count()
    with pytest.raises(PipelineError, match="不存在"):
        ingest(
            settings,
            store,
            root=str(tmp_path / "no-such-root"),
            entries=entries,
            embedder=fake_embedder,
        )
    assert store.document_count() == before


def test_empty_root_does_not_delete(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, [("现行制度", "舆情管理办法.pdf")])
    ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    empty = tmp_path / "empty-root"
    empty.mkdir()
    before = store.document_count()
    with pytest.raises(PipelineError, match="为空"):
        ingest(settings, store, root=str(empty), entries=entries, embedder=fake_embedder)
    assert store.document_count() == before


def test_other_source_root_not_deleted(store, fake_embedder, tmp_path: Path) -> None:
    settings = load_settings()
    root, entries = copy_sample_tree(tmp_path, [("现行制度", "舆情管理办法.pdf")])
    ingest(settings, store, root=str(root), entries=entries, embedder=fake_embedder)
    doc_id = f"002109:现行制度:舆情管理办法:{entries[0].date}"
    document = store.get_document(doc_id)
    assert document is not None
    # 手工改成另一个来源根，模拟范围外文档
    with store.conn.cursor() as cur:
        from psycopg import sql

        cur.execute(
            sql.SQL("UPDATE {}.documents SET source_root = %s WHERE doc_id = %s").format(
                sql.Identifier(store.schema)
            ),
            ("/other/root", doc_id),
        )
    store.conn.commit()
    other_root, other_entries = copy_sample_tree(
        tmp_path / "other", [("现行制度", "市值管理制度.pdf")]
    )
    ingest(settings, store, root=str(other_root), entries=other_entries, embedder=fake_embedder)
    assert store.get_document(doc_id) is not None
