"""R12 真实模型验证（pytest -m model，默认不跑）。

近义召回只如实记录命中率与未命中项，不设通过线：总体通过线尚未由主人确定。
"""

from __future__ import annotations

import math
import statistics

import pytest
from tests.support.r12_queries import R12_CASES, TOP_K

from rag_ingest.config import EMBEDDING_DIM
from rag_ingest.pipeline import ingest

pytestmark = pytest.mark.model

SAMPLE_TEXTS = [
    "第五条 员工应当遵守考勤纪律",
    "董事会负责制定内部控制制度",
    "印章使用需要登记审批",
    "公司对外担保必须经董事会或股东大会审议。",
    "出差人员应当在职务级别对应的住宿费标准限额内选择宾馆住宿。",
]
EXPECTED_DOCUMENTS = 64
M1_CHUNKS = 2440  # M1 在 ingest_fake_1024 的块数，切分未改动，应一致
TOKEN_LIMIT = 8192
# 「明显小于 8192」在测试里的量化：最大 token 数不超过上限的一半。
TOKEN_CEILING = TOKEN_LIMIT // 2


def _norm(vector: list[float]) -> float:
    return math.sqrt(sum(v * v for v in vector))


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (_norm(a) * _norm(b))


def test_vectors_are_1024_dim_and_l2_normalized(embedder, record) -> None:
    vectors = embedder.embed(SAMPLE_TEXTS)
    norms = [_norm(v) for v in vectors]
    record("vectors", {"device": embedder.device, "dim": len(vectors[0]), "norms": norms})
    assert len(vectors) == len(SAMPLE_TEXTS)
    for vector, norm in zip(vectors, norms, strict=True):
        assert len(vector) == EMBEDDING_DIM
        assert abs(norm - 1.0) < 1e-4


def test_mps_and_cpu_output_same_dimension(settings, record) -> None:
    torch = pytest.importorskip("torch")
    pytest.importorskip("sentence_transformers")
    if not torch.backends.mps.is_available():
        pytest.skip("本机 MPS 不可用")
    from rag_ingest.embedders.local import BgeM3Embedder

    results: dict[str, list[list[float]]] = {}
    for device in ("mps", "cpu"):
        instance = BgeM3Embedder(settings.model_path, device=device, batch_size=8)
        results[device] = instance.embed(SAMPLE_TEXTS)
        assert instance.device == device
    dims = {device: {len(v) for v in vectors} for device, vectors in results.items()}
    cosines = [_cosine(a, b) for a, b in zip(results["mps"], results["cpu"], strict=True)]
    record("mps_vs_cpu", {"dims": {k: sorted(v) for k, v in dims.items()}, "cosines": cosines})
    assert dims["mps"] == dims["cpu"] == {EMBEDDING_DIM}
    # 余弦相似度仅供参考，不设阈值。


def test_chunk_token_counts_well_below_limit(embedder, real_store, record) -> None:
    with real_store.conn.cursor() as cur:
        cur.execute(f"SELECT text FROM {real_store.schema}.chunks")
        texts = [row[0] for row in cur.fetchall()]
    counts = sorted(embedder.token_counts(texts))
    quantiles = statistics.quantiles(counts, n=100, method="inclusive")
    stats = {
        "chunks": len(counts),
        "min": counts[0],
        "max": counts[-1],
        "mean": round(statistics.fmean(counts), 1),
        "p50": quantiles[49],
        "p90": quantiles[89],
        "p95": quantiles[94],
        "p99": quantiles[98],
        "limit": TOKEN_LIMIT,
        "ceiling_used_by_test": TOKEN_CEILING,
    }
    record("token_counts", stats)
    assert len(counts) == real_store.chunk_count()
    assert counts[-1] < TOKEN_CEILING


def test_store_counts_match_run_report(settings, embedder, real_store, tmp_path, record) -> None:
    """重跑 ingest 应全部 skipped；报告里的文档数、块数须与 SQL 直接计数一致。"""
    report = ingest(settings, real_store, embedder=embedder)
    with real_store.conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FROM {real_store.schema}.documents")
        documents = cur.fetchone()[0]
        cur.execute(f"SELECT COUNT(*) FROM {real_store.schema}.chunks")
        chunks = cur.fetchone()[0]
    record(
        "counts",
        {
            "report_documents": report["documents"],
            "report_chunks": report["chunks"],
            "sql_documents": documents,
            "sql_chunks": chunks,
            "skipped": report["skipped"]["count"],
            "m1_chunks": M1_CHUNKS,
        },
    )
    assert report["failed"]["count"] == 0
    assert report["skipped"]["count"] == EXPECTED_DOCUMENTS
    assert report["success"]["count"] == 0
    assert report["documents"] == documents == EXPECTED_DOCUMENTS
    assert report["chunks"] == chunks == M1_CHUNKS


def test_r12_recall_records_hit_rate(embedder, real_store, record) -> None:
    """判定：期望（制度，条号）出现在 top 5 内即命中。只记录，不对命中率设阈值。"""
    rows = []
    for case in R12_CASES:
        hits = real_store.search(embedder.embed([case.query])[0], TOP_K)
        top = [
            {
                "rank": rank,
                "score": round(float(hit["score"]), 4),
                "doc_key": hit["metadata"].get("doc_key"),
                "article_no": hit["metadata"].get("article_no"),
            }
            for rank, hit in enumerate(hits, start=1)
        ]
        match_rank = next(
            (
                item["rank"]
                for item in top
                if item["doc_key"] == case.doc_key and item["article_no"] == case.article_no
            ),
            None,
        )
        doc_rank = next((item["rank"] for item in top if item["doc_key"] == case.doc_key), None)
        rows.append(
            {
                "query": case.query,
                "expected_doc_key": case.doc_key,
                "expected_article_no": case.article_no,
                "hit": match_rank is not None,
                "hit_rank": match_rank,
                "doc_only_rank": doc_rank,
                "top5": top,
            }
        )
        assert len(hits) == TOP_K
        assert [h["score"] for h in hits] == sorted((h["score"] for h in hits), reverse=True)
    hit_count = sum(1 for row in rows if row["hit"])
    summary = {
        "total": len(rows),
        "hits": hit_count,
        "hit_rate": round(hit_count / len(rows), 3),
        "top_k": TOP_K,
        "rows": rows,
    }
    record("recall", summary)
    print(f"R12 近义召回：{hit_count}/{len(rows)} 命中（top {TOP_K}，制度与条号均须一致）")
    for row in rows:
        if not row["hit"]:
            print(
                "未命中：",
                row["query"],
                "期望",
                row["expected_doc_key"],
                row["expected_article_no"],
            )
            for item in row["top5"]:
                print("   ", item)
