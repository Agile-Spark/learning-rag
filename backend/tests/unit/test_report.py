from rag_ingest.report import build_report


def test_report_fields() -> None:
    report = build_report(
        success=["a"],
        skipped=["b"],
        failed=[{"doc_id": "c", "path": "c.pdf", "error": "boom"}],
        deleted=["d"],
        documents=3,
        chunks=10,
    )
    assert report["success"]["count"] == 1
    assert report["skipped"]["items"] == ["b"]
    assert report["failed"]["count"] == 1
    assert report["deleted"]["count"] == 1
    assert report["documents"] == 3
    assert report["chunks"] == 10
