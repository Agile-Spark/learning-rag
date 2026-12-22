from rag_ingest.domain import Chunk
from rag_ingest.identity import build_doc_id, internal_control_doc_key
from rag_ingest.metadata import REQUIRED_CHUNK_KEYS, build_chunk_metadata


def test_doc_id_stable() -> None:
    first = build_doc_id("现行制度", "考勤管理制度", "2021-03-25")
    second = build_doc_id("现行制度", "考勤管理制度", "2021-03-25")
    assert first == second == "002109:现行制度:考勤管理制度:2021-03-25"


def test_internal_control_doc_key_includes_year() -> None:
    key = internal_control_doc_key(
        "2023-04-28_内部控制自我评价报告.pdf",
        "内部控制自我评价报告",
        "2023-04-28",
    )
    assert "2023" in key


def test_chunk_metadata_keys() -> None:
    chunk = Chunk(
        chunk_index=0,
        text="第一条 示例",
        metadata={"title": "示例", "chapter": "第一章", "article_no": "第一条", "page": 2},
    )
    metadata = build_chunk_metadata(
        chunk,
        source_path="xinghua-002109/现行制度/示例.pdf",
        doc_id="002109:现行制度:示例:2021-03-25",
        kind="现行制度",
        doc_key="示例",
        version_date="2021-03-25",
        content_sha256="abc",
        ocr_needed=False,
    )
    for key in REQUIRED_CHUNK_KEYS:
        assert key in metadata
