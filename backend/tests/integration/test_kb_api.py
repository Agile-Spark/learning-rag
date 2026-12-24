from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.integration.conftest import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    TEST_ORIGIN,
    BrowserClient,
    InlineWorker,
    ensure_admin,
)
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import ARTICLE_PAGES, GENERIC_PAGES, make_pdf

from rag_agent.config import Settings
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.migrate import advisory_key
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.knowledge.jobs import recover_stale

pytestmark = pytest.mark.integration


def _pdf_bytes(tmp_path: Path, pages: list[str], name: str = "x.pdf") -> bytes:
    return make_pdf(tmp_path / name, pages).read_bytes()


def _upload(
    client: TestClient, content: bytes, name: str, category: str = "", title: str | None = None
):
    data = {"category": category}
    if title:
        data["title"] = title
    return client.post("/documents", files={"file": (name, content, "application/pdf")}, data=data)


def _process(client: TestClient, *doc_ids: str):
    return client.post("/documents/process", json={"doc_ids": list(doc_ids)})


def _unique_article_pdf(tmp_path: Path, marker: str) -> bytes:
    pages = [ARTICLE_PAGES[0] + f"\n第四条 编号{marker}。"]
    return _pdf_bytes(tmp_path, pages, f"{marker}.pdf")


# ---- 鉴权与健康检查 ----


def test_auth_required_except_health(kb_settings: Settings, worker: InlineWorker) -> None:
    from api.admin.app import create_app
    from rag_agent.identity.bootstrap import bootstrap_admin

    bootstrap_admin(
        kb_settings.database_url, kb_settings.schema, username=ADMIN_USER, password=ADMIN_PASSWORD
    )
    app = create_app(kb_settings, spawn_worker=worker, embedder_factory=lambda _s: FakeEmbedder())
    with TestClient(app) as anonymous:
        assert anonymous.get("/health").status_code == 200
        assert anonymous.get("/documents").status_code == 401
        assert anonymous.get("/settings").status_code == 401
        bad = anonymous.get("/documents", headers={"Authorization": "Bearer nope"})
        assert bad.status_code == 401
        basic = anonymous.get("/documents", headers={"Authorization": "Basic test-token"})
        assert basic.status_code == 401
        leftover = anonymous.get("/api/documents", headers={"Authorization": "Bearer test-token"})
        assert leftover.status_code == 401
        browser = BrowserClient(anonymous)
        assert browser.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        assert browser.get("/api/documents").status_code == 200
        assert TEST_ORIGIN


def test_settings_endpoint(client: TestClient) -> None:
    body = client.get("/settings").json()
    assert body["name"] == "测试库"
    assert body["description"] == "测试描述"
    assert body["embedding_model"] == "BAAI/bge-m3"
    assert body["embedding_dim"] == 1024
    assert body["splitter_profile"] == "auto"
    assert body["documents"] == 0
    assert body["busy"] is False
    assert "admin_token" not in body


# ---- 上传 ----


def test_upload_and_list(client: TestClient, kb_settings: Settings, tmp_path: Path) -> None:
    content = _pdf_bytes(tmp_path, ARTICLE_PAGES)
    response = _upload(client, content, "考勤管理制度.pdf", category="制度")
    assert response.status_code == 201
    doc = response.json()
    assert doc["title"] == "考勤管理制度"
    assert doc["category"] == "制度"
    assert doc["status"] == "pending"
    assert doc["size"] == len(content)
    assert "storage_key" not in doc
    assert (kb_settings.upload_dir / f"{doc['doc_id']}.pdf").read_bytes() == content
    listing = client.get("/documents").json()
    assert listing["total"] == 1
    assert listing["status_counts"]["pending"] == 1
    assert client.get("/documents", params={"status": "ok"}).json()["total"] == 0
    assert client.get("/documents", params={"status": "bogus"}).status_code == 422
    assert client.get(f"/documents/{doc['doc_id']}").json()["doc_id"] == doc["doc_id"]
    assert client.get("/documents/missing").status_code == 404


def test_upload_custom_title_and_path_traversal_name(client: TestClient, tmp_path: Path) -> None:
    content = _pdf_bytes(tmp_path, GENERIC_PAGES)
    doc = _upload(client, content, "../../evil.pdf", title="自定义标题").json()
    assert doc["title"] == "自定义标题"
    assert doc["original_name"] == "evil.pdf"


def test_upload_duplicate_is_rejected(client: TestClient, tmp_path: Path) -> None:
    content = _pdf_bytes(tmp_path, ARTICLE_PAGES)
    first = _upload(client, content, "a.pdf")
    second = _upload(client, content, "b.pdf")
    assert first.status_code == 201
    assert second.status_code == 409
    assert first.json()["doc_id"] in second.json()["detail"]
    assert client.get("/documents").json()["total"] == 1


def test_upload_validation(client: TestClient, kb_settings: Settings, tmp_path: Path) -> None:
    assert _upload(client, b"hello", "a.txt").status_code == 400
    assert _upload(client, b"PK\x03\x04 not pdf", "a.pdf").status_code == 400
    assert _upload(client, b"", "a.pdf").status_code == 400
    too_big = b"%PDF-1.4\n" + b"0" * (1024 * 1024 + 10)
    assert _upload(client, too_big, "big.pdf").status_code == 413
    assert client.get("/documents").json()["total"] == 0
    leftovers = [p for p in kb_settings.upload_dir.iterdir() if p.is_file()]
    assert leftovers == []
    assert list((kb_settings.upload_dir / ".tmp").iterdir()) == []


# ---- 批量处理 ----


def test_process_batch_one_worker(client: TestClient, worker: InlineWorker, tmp_path: Path) -> None:
    ids = []
    for marker, pages in (("甲", None), ("乙", None), ("丙", GENERIC_PAGES)):
        content = (
            _pdf_bytes(tmp_path, pages, f"{marker}.pdf")
            if pages
            else _unique_article_pdf(tmp_path, marker)
        )
        ids.append(_upload(client, content, f"{marker}.pdf", category="类").json()["doc_id"])
    response = _process(client, *ids)
    assert response.status_code == 202
    assert response.json() == {"queued": 3, "doc_ids": ids}
    assert worker.calls == 1  # 一个 worker 循环处理多份
    assert worker.summaries[0]["ok"] == 3
    docs = {d["doc_id"]: d for d in client.get("/documents").json()["items"]}
    assert all(docs[i]["status"] == "ok" for i in ids)
    assert docs[ids[2]]["splitter"] == "generic"
    assert docs[ids[0]]["splitter"] == "articles"
    assert all(docs[i]["chunk_count"] > 0 for i in ids)
    chunks = client.get(f"/documents/{ids[0]}/chunks").json()
    assert chunks["total"] == docs[ids[0]]["chunk_count"]
    first = chunks["items"][0]
    assert first["metadata"]["category"] == "类"
    assert first["metadata"]["company_id"] == "T01"
    assert client.get("/documents/nope/chunks").status_code == 404


def test_process_unknown_and_empty(client: TestClient, worker: InlineWorker) -> None:
    assert _process(client, "missing").status_code == 404
    assert client.post("/documents/process", json={"doc_ids": []}).status_code == 422
    assert worker.calls == 0


def test_process_rejected_while_worker_running(
    client: TestClient, worker: InlineWorker, kb_settings: Settings, tmp_path: Path
) -> None:
    doc = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf").json()
    holder = connect(kb_settings.database_url)
    try:
        with holder.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_lock(%s)", (advisory_key("worker", kb_settings.schema),)
            )
        holder.commit()
        response = _process(client, doc["doc_id"])
        assert response.status_code == 409
        assert "已有任务" in response.json()["detail"]
        assert client.get("/settings").json()["busy"] is True
        assert client.get(f"/documents/{doc['doc_id']}").json()["status"] == "pending"
        assert worker.calls == 0
    finally:
        holder.close()
    assert _process(client, doc["doc_id"]).status_code == 202


def test_process_rejected_while_documents_queued(
    client: TestClient, worker: InlineWorker, tmp_path: Path
) -> None:
    worker.enabled = False  # worker 还没起来，文档停在 queued
    a = _upload(client, _unique_article_pdf(tmp_path, "A"), "a.pdf").json()["doc_id"]
    b = _upload(client, _unique_article_pdf(tmp_path, "B"), "b.pdf").json()["doc_id"]
    assert _process(client, a).status_code == 202
    assert client.get(f"/documents/{a}").json()["status"] == "queued"
    assert _process(client, b).status_code == 409
    assert client.get(f"/documents/{b}").json()["status"] == "pending"


def test_one_failure_does_not_stop_batch(
    client: TestClient, worker: InlineWorker, tmp_path: Path
) -> None:
    bad = _upload(client, b"%PDF-1.4\nthis is not really a pdf", "bad.pdf").json()["doc_id"]
    good = _upload(client, _unique_article_pdf(tmp_path, "G"), "good.pdf").json()["doc_id"]
    assert _process(client, bad, good).status_code == 202
    assert worker.summaries[0]["ok"] == 1
    assert worker.summaries[0]["failed"] == 1
    bad_doc = client.get(f"/documents/{bad}").json()
    assert bad_doc["status"] == "failed"
    assert bad_doc["error"]
    assert client.get(f"/documents/{bad}/chunks").json()["total"] == 0
    assert client.get(f"/documents/{good}").json()["status"] == "ok"


def test_missing_file_marks_failed(
    client: TestClient, worker: InlineWorker, kb_settings: Settings, tmp_path: Path
) -> None:
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf").json()["doc_id"]
    (kb_settings.upload_dir / f"{doc_id}.pdf").unlink()
    assert _process(client, doc_id).status_code == 202
    doc = client.get(f"/documents/{doc_id}").json()
    assert doc["status"] == "failed"
    assert "文件不存在" in doc["error"]


def test_reprocess_replaces_chunks(client: TestClient, tmp_path: Path) -> None:
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf").json()["doc_id"]
    _process(client, doc_id)
    before = client.get(f"/documents/{doc_id}").json()["chunk_count"]
    assert before > 0
    assert _process(client, doc_id).status_code == 202
    after = client.get(f"/documents/{doc_id}").json()
    assert after["chunk_count"] == before
    assert after["status"] == "ok"


# ---- 崩溃恢复 ----


def test_stale_queued_documents_are_recovered(
    client: TestClient, worker: InlineWorker, kb_settings: Settings, tmp_path: Path
) -> None:
    worker.enabled = False
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf").json()["doc_id"]
    _process(client, doc_id)
    conn = connect(kb_settings.database_url)
    try:
        store = DocumentStore(conn, kb_settings.schema, model_name="fake", dim=1024)
        assert recover_stale(store) == 0  # 宽限期内不动
        assert recover_stale(store, grace_seconds=0) == 1
    finally:
        conn.close()
    doc = client.get(f"/documents/{doc_id}").json()
    assert doc["status"] == "failed"
    assert doc["error"] == "worker 异常中断"
    worker.enabled = True
    assert _process(client, doc_id).status_code == 202
    assert client.get(f"/documents/{doc_id}").json()["status"] == "ok"


def test_worker_start_failure_rolls_back_queue(kb_settings: Settings, tmp_path: Path) -> None:
    from api.admin.app import create_app

    def boom() -> None:
        raise OSError("no python")

    ensure_admin(kb_settings)
    app = create_app(kb_settings, spawn_worker=boom, embedder_factory=lambda _s: FakeEmbedder())
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        assert client.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf").json()["doc_id"]
        response = _process(client, doc_id)
        assert response.status_code == 500
        doc = client.get(f"/documents/{doc_id}").json()
        assert doc["status"] == "failed"
        assert "worker 启动失败" in doc["error"]


def test_startup_recovers_stale_and_migrates(
    kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    from api.admin.app import create_app

    ensure_admin(kb_settings)
    worker.enabled = False
    app = create_app(kb_settings, spawn_worker=worker, embedder_factory=lambda _s: FakeEmbedder())
    with TestClient(app) as inner:
        first = BrowserClient(inner)
        assert first.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        doc_id = _upload(first, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf").json()["doc_id"]
        _process(first, doc_id)
    conn = connect(kb_settings.database_url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f'UPDATE "{kb_settings.schema}".documents SET updated_at = NOW() - interval '
                "'10 minutes'"
            )
        conn.commit()
    finally:
        conn.close()
    app2 = create_app(kb_settings, spawn_worker=worker, embedder_factory=lambda _s: FakeEmbedder())
    with TestClient(app2) as inner:
        second = BrowserClient(inner)
        assert second.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        assert second.get(f"/documents/{doc_id}").json()["status"] == "failed"


# ---- 删除、修改 ----


def test_delete_document(
    client: TestClient, kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf").json()["doc_id"]
    _process(client, doc_id)
    path = kb_settings.upload_dir / f"{doc_id}.pdf"
    assert path.exists()
    assert client.delete(f"/documents/{doc_id}").status_code == 204
    assert not path.exists()
    assert client.get(f"/documents/{doc_id}").status_code == 404
    assert client.get("/settings").json()["chunks"] == 0
    assert client.delete(f"/documents/{doc_id}").status_code == 404


def test_cannot_delete_active_document(
    client: TestClient, worker: InlineWorker, tmp_path: Path
) -> None:
    worker.enabled = False
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf").json()["doc_id"]
    _process(client, doc_id)
    response = client.delete(f"/documents/{doc_id}")
    assert response.status_code == 409
    assert client.get(f"/documents/{doc_id}").status_code == 200


def test_patch_metadata_updates_chunks(client: TestClient, tmp_path: Path) -> None:
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf", category="旧").json()[
        "doc_id"
    ]
    _process(client, doc_id)
    response = client.patch(f"/documents/{doc_id}", json={"title": "新标题", "category": "新类"})
    assert response.status_code == 200
    assert response.json()["title"] == "新标题"
    chunks = client.get(f"/documents/{doc_id}/chunks").json()["items"]
    assert all(c["metadata"]["title"] == "新标题" for c in chunks)
    assert all(c["metadata"]["category"] == "新类" for c in chunks)
    assert client.patch(f"/documents/{doc_id}", json={}).status_code == 422
    assert client.patch(f"/documents/{doc_id}", json={"title": "  "}).status_code == 422
    assert client.patch("/documents/missing", json={"title": "x"}).status_code == 404


# ---- 检索 ----


def test_search_returns_best_chunk(client: TestClient, tmp_path: Path) -> None:
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf", category="制度").json()[
        "doc_id"
    ]
    _process(client, doc_id)
    chunk = client.get(f"/documents/{doc_id}/chunks").json()["items"][0]
    response = client.post("/search", json={"query": chunk["text"], "top_k": 3})
    assert response.status_code == 200
    results = response.json()["results"]
    assert results[0]["chunk_id"] == chunk["chunk_id"]
    assert results[0]["score"] > 0.99
    assert results[0]["category"] == "制度"
    assert results[0]["rank"] == 1
    assert results[0]["metadata"] == chunk["metadata"]
    assert client.post("/search", json={"query": ""}).status_code == 422
    assert response.json()["mode"] == "vector"  # 不传 mode 时保持旧行为


@pytest.mark.parametrize("mode", ["bm25", "hybrid"])
def test_search_bm25_and_hybrid_modes(client: TestClient, tmp_path: Path, mode: str) -> None:
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf", category="制度").json()[
        "doc_id"
    ]
    _process(client, doc_id)
    chunk = client.get(f"/documents/{doc_id}/chunks").json()["items"][0]
    response = client.post("/search", json={"query": chunk["text"], "top_k": 3, "mode": mode})
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == mode
    first = body["results"][0]
    assert first["chunk_id"] == chunk["chunk_id"]
    assert first["bm25_rank"] == 1
    assert first["metadata"] == chunk["metadata"]
    if mode == "hybrid":
        assert first["vector_rank"] == 1
    else:
        assert first["vector_rank"] is None
    assert client.post("/search", json={"query": "x", "mode": "nope"}).status_code == 422


def test_bm25_index_follows_data_changes(client: TestClient, tmp_path: Path) -> None:
    """worker 在别的进程里改了数据，API 进程内存里的 BM25 索引要能感知。"""
    doc_id = _upload(client, _pdf_bytes(tmp_path, ARTICLE_PAGES), "a.pdf", title="旧标题").json()[
        "doc_id"
    ]
    _process(client, doc_id)
    query = {"query": "旧标题", "top_k": 3, "mode": "bm25"}
    assert client.post("/search", json=query).json()["results"]
    client.patch(f"/documents/{doc_id}", json={"title": "全新名称"})
    assert client.post("/search", json=query).json()["results"] == []
    renamed = client.post("/search", json={**query, "query": "全新名称"}).json()["results"]
    assert renamed and renamed[0]["title"] == "全新名称"
    client.delete(f"/documents/{doc_id}")
    assert client.post("/search", json={**query, "query": "全新名称"}).json()["results"] == []
