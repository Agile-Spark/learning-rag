"""文档管理：上传、列表、详情、改元数据、删除、触发处理、查看块。"""

from __future__ import annotations

import hashlib
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from api.admin.deps import StorageDep, StoreDep, VectorStoreDep, get_settings
from rag_agent.document.identity import new_doc_id
from rag_agent.document.uploads import (
    clean_text_field,
    is_pdf_name,
    looks_like_pdf,
    title_from_filename,
)
from rag_agent.infrastructure.db.migrate import STATUSES
from rag_agent.knowledge import jobs
from rag_agent.knowledge.documents import BusyError, DocumentsNotFoundError, DocumentStore
from rag_agent.rag.retrieval.search import chunk_page

router = APIRouter(tags=["documents"])

READ_BLOCK = 1024 * 1024
BUSY_MESSAGE = "已有任务在执行，请等当前任务完成后再触发。"


class ProcessRequest(BaseModel):
    doc_ids: list[str] = Field(min_length=1, max_length=2000)


class PatchRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    category: str | None = Field(default=None, max_length=200)


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _doc_json(doc: dict[str, Any]) -> dict[str, Any]:
    return {key: _iso(value) for key, value in doc.items() if key != "storage_key"}


def _get_doc_or_404(store: DocumentStore, doc_id: str) -> dict[str, Any]:
    doc = store.get_document(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在。")
    return doc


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
    settings = get_settings(request)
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
