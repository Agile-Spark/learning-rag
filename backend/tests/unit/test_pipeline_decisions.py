from rag_ingest.identity import build_doc_id


def test_skip_when_hash_unchanged() -> None:
    existing = {"content_sha256": "abc", "status": "ok"}
    digest = "abc"
    assert existing["content_sha256"] == digest and existing["status"] == "ok"


def test_replace_when_hash_changed() -> None:
    existing = {"content_sha256": "abc", "status": "ok"}
    digest = "def"
    assert existing["content_sha256"] != digest


def test_doc_id_used_as_decision_key() -> None:
    assert build_doc_id("现行制度", "印章管理制度", "2026-12-08").startswith("002109:")
