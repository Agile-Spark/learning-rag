"""FastAPI：知识库管理后台接口。

oss 前端的 Vite 代理会去掉 /api 前缀，所以同一组路由同时挂在根路径和 /api 下。
除 /health 外，所有接口都要 admin token（Authorization: Bearer <token>）。
"""

from __future__ import annotations

import hashlib
import hmac
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Annotated, Any, Literal

import psycopg
from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from llama_index.vector_stores.postgres import PGVectorStore
from pydantic import BaseModel, Field

from rag_ingest import jobs
from rag_ingest.config import (
    EMBEDDING_DIM,
    REAL_MODEL_NAME,
    Settings,
    backend_dir,
    load_settings,
)
from rag_ingest.db.connect import connect
from rag_ingest.db.migrate import STATUSES, migrate
from rag_ingest.embedders.local import BgeM3Embedder
from rag_ingest.identity import new_doc_id
from rag_ingest.llama.embedding import LlamaEmbedding
from rag_ingest.llama.search import SearchService, chunk_page
from rag_ingest.llama.store import build_vector_store
from rag_ingest.protocols import Embedder, EmbedderUnavailableError
from rag_ingest.storage import LocalStorage, Storage
from rag_ingest.store.documents import BusyError, DocumentsNotFoundError, DocumentStore
from rag_ingest.uploads import (
    clean_text_field,
    is_pdf_name,
    looks_like_pdf,
    title_from_filename,
)

READ_BLOCK = 1024 * 1024
BUSY_MESSAGE = "已有任务在执行，请等当前任务完成后再触发。"


# ---- 请求体 ----


class ProcessRequest(BaseModel):
    doc_ids: list[str] = Field(min_length=1, max_length=2000)


class PatchRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=200)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=50)
    # 默认 vector 以保持旧调用方行为不变；管理后台页面显式选择 hybrid。
    mode: Literal["vector", "bm25", "hybrid"] = "vector"


# ---- 依赖 ----


def _settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        raise HTTPException(status_code=503, detail="服务尚未完成初始化。")
    return settings


def require_token(request: Request) -> None:
    settings = _settings(request)
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode("utf-8"), settings.admin_token.encode("utf-8")
    ):
        raise HTTPException(
            status_code=401,
            detail="缺少或无效的 admin token。",
            headers={"WWW-Authenticate": "Bearer"},
        )


@contextmanager
def open_documents(settings: Settings) -> Iterator[DocumentStore]:
    conn = connect(settings.database_url)
    try:
        yield DocumentStore(conn, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM)
    finally:
        conn.close()


def get_store(request: Request) -> Iterator[DocumentStore]:
    with open_documents(_settings(request)) as store:
        yield store


def get_vector_store(request: Request) -> PGVectorStore:
    vector_store = getattr(request.app.state, "vector_store", None)
    if vector_store is None:
        raise HTTPException(status_code=503, detail="服务尚未完成初始化。")
    return vector_store


def get_storage(request: Request) -> Storage:
    storage = getattr(request.app.state, "storage", None)
    if storage is None:
        storage = LocalStorage(_settings(request).upload_dir)
        request.app.state.storage = storage
    return storage


def _embedder(app: FastAPI) -> Embedder:
    with app.state.embedder_lock:
        if app.state.embedder is None:
            app.state.embedder = app.state.embedder_factory(app.state.settings)
        return app.state.embedder


def get_search_service(request: Request) -> SearchService:
    app = request.app
    with app.state.search_lock:
        if app.state.search is None:
            settings = _settings(request)
            app.state.search = SearchService(
                get_vector_store(request),
                lambda: open_documents(settings),
                lambda: LlamaEmbedding(_embedder(app)),
                settings.bm25_tokenizer,
            )
        return app.state.search


StoreDep = Annotated[DocumentStore, Depends(get_store)]
VectorStoreDep = Annotated[PGVectorStore, Depends(get_vector_store)]
StorageDep = Annotated[Storage, Depends(get_storage)]


# ---- worker 启动 ----


def spawn_worker_process() -> None:
    """按需启动一个 worker 子进程，处理完所有 queued 文档后退出。"""
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "rag_ingest.worker"],
        cwd=backend_dir(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        start_new_session=True,
    )
    threading.Thread(target=proc.wait, daemon=True).start()  # 回收子进程，避免僵尸进程


def _default_embedder(settings: Settings) -> Embedder:
    return BgeM3Embedder(
        settings.model_path, device=settings.embed_device, batch_size=settings.embed_batch_size
    )


# ---- 路由 ----

router = APIRouter(dependencies=[Depends(require_token)])


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _doc_json(doc: dict[str, Any]) -> dict[str, Any]:
    return {key: _iso(value) for key, value in doc.items() if key != "storage_key"}


def _round_or_none(value: float | None) -> float | None:
    return None if value is None else round(float(value), 4)


def _get_doc_or_404(store: DocumentStore, doc_id: str) -> dict[str, Any]:
    doc = store.get_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在。")
    return doc


@router.get("/settings")
def get_settings(request: Request, store: StoreDep) -> dict[str, Any]:
    settings = _settings(request)
    return {
        "name": settings.kb_name,
        "description": settings.kb_description,
        "splitter_profile": settings.splitter_profile,
        "company_id": settings.company_id,
        "embedding_model": REAL_MODEL_NAME,
        "embedding_dim": EMBEDDING_DIM,
        "max_upload_mb": settings.max_upload_mb,
        "documents": store.document_count(),
        "chunks": store.chunk_total(),
        "status_counts": store.status_counts(),
        "busy": jobs.worker_running(store.conn, store.schema),
    }


@router.get("/documents")
def list_documents(
    store: StoreDep, status: str | None = None, page: int = 1, page_size: int = 20
) -> dict[str, Any]:
    if status is not None and status not in STATUSES:
        raise HTTPException(status_code=422, detail=f"status 只能是 {'、'.join(STATUSES)}。")
    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)
    items, total = store.list_documents(
        status=status, limit=page_size, offset=(page - 1) * page_size
    )
    return {
        "items": [_doc_json(item) for item in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "status_counts": store.status_counts(),
        "busy": jobs.worker_running(store.conn, store.schema),
    }


@router.post("/documents", status_code=201)
def upload_document(
    request: Request,
    store: StoreDep,
    storage: StorageDep,
    file: Annotated[UploadFile, File()],
    title: Annotated[str | None, Form()] = None,
    category: Annotated[str, Form()] = "",
) -> dict[str, Any]:
    settings = _settings(request)
    original_name = file.filename or ""
    if not is_pdf_name(original_name):
        raise HTTPException(status_code=400, detail="只接受 PDF 文件。")
    limit = settings.max_upload_mb * 1024 * 1024
    temp = storage.new_temp()
    digest = hashlib.sha256()
    size = 0
    try:
        with temp.open("wb") as out:
            while block := file.file.read(READ_BLOCK):
                if size == 0 and not looks_like_pdf(block):
                    raise HTTPException(status_code=400, detail="文件内容不是有效的 PDF。")
                size += len(block)
                if size > limit:
                    raise HTTPException(
                        status_code=413, detail=f"文件超过上限 {settings.max_upload_mb} MB。"
                    )
                digest.update(block)
                out.write(block)
        if size == 0:
            raise HTTPException(status_code=400, detail="文件为空。")
        sha = digest.hexdigest()
        existing = store.get_document_by_sha(sha)
        if existing is not None:
            raise HTTPException(
                status_code=409, detail=f"文件已存在：{existing['title']}（{existing['doc_id']}）。"
            )
        doc_id = new_doc_id()
        key = f"{doc_id}.pdf"
        storage.adopt(temp, key)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    document = {
        "doc_id": doc_id,
        "title": clean_text_field(title or "") or title_from_filename(original_name),
        "category": clean_text_field(category),
        "original_name": title_from_filename(original_name) + ".pdf",
        "storage_key": key,
        "size": size,
        "content_sha256": sha,
    }
    try:
        store.create_document(document)
    except psycopg.errors.UniqueViolation:
        storage.delete(key)
        raise HTTPException(status_code=409, detail="文件已存在。") from None
    except Exception:
        storage.delete(key)
        raise
    return _doc_json(_get_doc_or_404(store, doc_id))


@router.post("/documents/process", status_code=202)
def process_documents(body: ProcessRequest, request: Request, store: StoreDep) -> dict[str, Any]:
    doc_ids = list(dict.fromkeys(body.doc_ids))
    try:
        jobs.enqueue(store, doc_ids)
    except BusyError:
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE) from None
    except DocumentsNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    try:
        request.app.state.spawn_worker()
    except Exception as exc:  # noqa: BLE001
        store.fail_queued(f"worker 启动失败：{exc}")
        raise HTTPException(status_code=500, detail=f"worker 启动失败：{exc}") from None
    return {"queued": len(doc_ids), "doc_ids": doc_ids}


@router.get("/documents/{doc_id}")
def get_document(doc_id: str, store: StoreDep) -> dict[str, Any]:
    return _doc_json(_get_doc_or_404(store, doc_id))


@router.patch("/documents/{doc_id}")
def patch_document(doc_id: str, body: PatchRequest, store: StoreDep) -> dict[str, Any]:
    title = clean_text_field(body.title) if body.title is not None else None
    category = clean_text_field(body.category) if body.category is not None else None
    if title is None and category is None:
        raise HTTPException(status_code=422, detail="至少提供 title 或 category。")
    if title is not None and not title:
        raise HTTPException(status_code=422, detail="title 不能为空。")
    if not store.update_metadata(doc_id, title=title, category=category):
        raise HTTPException(status_code=404, detail="文档不存在。")
    return _doc_json(_get_doc_or_404(store, doc_id))


@router.delete("/documents/{doc_id}", status_code=204)
def delete_document(
    doc_id: str, store: StoreDep, vector_store: VectorStoreDep, storage: StorageDep
) -> None:
    doc = _get_doc_or_404(store, doc_id)
    if doc["status"] in ("queued", "processing"):
        raise HTTPException(status_code=409, detail="该文档正在处理中，不能删除。")
    vector_store.delete(doc_id)  # 先删向量，再删文档记录：向量删除失败时文档仍在，可以重试
    store.delete_document(doc_id)
    storage.delete(doc["storage_key"])


@router.get("/documents/{doc_id}/chunks")
def list_chunks(
    doc_id: str,
    store: StoreDep,
    vector_store: VectorStoreDep,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    doc = _get_doc_or_404(store, doc_id)
    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)
    items, total = chunk_page(vector_store, doc, page, page_size)
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/search")
def search(
    body: SearchRequest, service: Annotated[SearchService, Depends(get_search_service)]
) -> dict[str, Any]:
    """调试检索：只返回 top_k 块与分数，不做问答。mode：vector | bm25 | hybrid（RRF 融合）。"""
    try:
        hits = service.search(body.query, body.top_k, body.mode)
    except EmbedderUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return {
        "query": body.query,
        "top_k": body.top_k,
        "mode": body.mode,
        "results": [
            {
                "rank": rank,
                "score": round(float(hit["score"]), 4),
                "vector_rank": hit["vector_rank"],
                "vector_score": _round_or_none(hit["vector_score"]),
                "bm25_rank": hit["bm25_rank"],
                "bm25_score": _round_or_none(hit["bm25_score"]),
                "doc_id": hit["doc_id"],
                "title": hit["title"],
                "category": hit["category"],
                "article_no": hit["metadata"].get("article_no", ""),
                "page": hit["metadata"].get("page"),
                "chunk_id": hit["chunk_id"],
                "text": hit["text"],
                "metadata": hit["metadata"],
            }
            for rank, hit in enumerate(hits, start=1)
        ],
    }


# ---- 应用 ----


def create_app(
    settings: Settings | None = None,
    *,
    spawn_worker: Callable[[], None] | None = None,
    embedder_factory: Callable[[Settings], Embedder] | None = None,
    storage: Storage | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.settings is None:
            app.state.settings = load_settings()
        loaded: Settings = app.state.settings
        conn = connect(loaded.database_url)
        try:
            migrate(conn, loaded.schema)  # 库内 DDL 跟着应用启动走；缺 vector 扩展会在此报错
            store = DocumentStore(
                conn, loaded.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
            )
            jobs.recover_stale(store)
        finally:
            conn.close()
        # 引擎是惰性的，这里不会连库；向量表在第一次读写时由 PGVectorStore 自动建好。
        vector_store = build_vector_store(
            loaded.database_url, loaded.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
        )
        app.state.vector_store = vector_store
        try:
            yield
        finally:
            await vector_store.close()

    app = FastAPI(title="rag-ingest", lifespan=lifespan)
    app.state.settings = settings
    app.state.storage = storage
    app.state.spawn_worker = spawn_worker or spawn_worker_process
    app.state.embedder_factory = embedder_factory or _default_embedder
    app.state.embedder = None
    app.state.embedder_lock = threading.Lock()
    app.state.vector_store = None
    app.state.search = None
    app.state.search_lock = threading.Lock()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/health")
    def health_with_api_prefix() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(router)
    app.include_router(router, prefix="/api")
    return app


app = create_app()
