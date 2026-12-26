"""检索前置过滤：只接受服务端确认过的类别与文档 id。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.deps import AgentDeps, run_in_search_executor


def indexed_documents(deps: AgentDeps) -> list[dict[str, Any]]:
    with deps.docs() as docs:
        if hasattr(docs, "list_indexed_documents"):
            return list(docs.list_indexed_documents())
        return []


def allowed_doc_ids(
    deps: AgentDeps, *, category: str = "", requested: list[str] | None = None
) -> list[str] | None:
    """返回允许检索的 doc_id。None 表示不按文档过滤。"""
    docs = indexed_documents(deps)
    allowed = [
        str(doc["doc_id"])
        for doc in docs
        if doc.get("status", "ok") == "ok" and int(doc.get("chunk_count") or 1) > 0
    ]
    if category:
        allowed = [
            str(doc["doc_id"])
            for doc in docs
            if str(doc.get("category", "")) == category and str(doc["doc_id"]) in set(allowed)
        ]
        if not docs:
            with deps.docs() as store:
                allowed = list(store.doc_ids_in_category(category))
    if requested:
        wanted = set(requested)
        allowed = [doc_id for doc_id in allowed if doc_id in wanted]
        return allowed
    if category:
        return allowed
    return None


def apply_filters(hits: list[dict[str, Any]], doc_ids: list[str] | None) -> list[dict[str, Any]]:
    if doc_ids is None:
        return hits
    allowed = set(doc_ids)
    return [hit for hit in hits if hit.get("doc_id") in allowed]


async def aindexed_documents(deps: AgentDeps) -> list[dict[str, Any]]:
    return await run_in_search_executor(deps, indexed_documents, deps)


async def aallowed_doc_ids(
    deps: AgentDeps, *, category: str = "", requested: list[str] | None = None
) -> list[str] | None:
    return await run_in_search_executor(
        deps, allowed_doc_ids, deps, category=category, requested=requested
    )
