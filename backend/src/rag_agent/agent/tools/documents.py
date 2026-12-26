"""文档元数据查询：列举、按标题定位。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.deps import AgentDeps, run_in_search_executor
from rag_agent.agent.tools.filters import indexed_documents


def list_documents(
    deps: AgentDeps, *, category: str = "", title_keywords: list[str] | None = None
) -> list[dict[str, Any]]:
    keywords = [k for k in (title_keywords or []) if k]
    items = []
    for doc in indexed_documents(deps):
        if category and str(doc.get("category", "")) != category:
            continue
        title = str(doc.get("title", ""))
        if keywords and not all(key in title for key in keywords):
            continue
        items.append(
            {
                "doc_id": doc["doc_id"],
                "title": title,
                "category": doc.get("category", ""),
            }
        )
    return items


def resolve_titles(deps: AgentDeps, titles: list[str], *, category: str = "") -> list[str]:
    if not titles:
        return []
    docs = list_documents(deps, category=category)
    found: list[str] = []
    for title in titles:
        for doc in docs:
            name = str(doc["title"])
            if title == name or title in name or name in title:
                if doc["doc_id"] not in found:
                    found.append(str(doc["doc_id"]))
                break
    return found


def documents_as_hits(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hits = []
    for index, doc in enumerate(documents, start=1):
        title = str(doc.get("title", ""))
        hits.append(
            {
                "chunk_id": f"{doc['doc_id']}:meta",
                "doc_id": doc["doc_id"],
                "title": title,
                "category": doc.get("category", ""),
                "chunk_index": 0,
                "text": f"文档标题：{title}；类别：{doc.get('category', '')}",
                "metadata": {},
                "score": 1.0,
                "vector_rank": index,
                "vector_score": 1.0,
                "bm25_rank": None,
                "bm25_score": None,
            }
        )
    return hits


async def alist_documents(
    deps: AgentDeps, *, category: str = "", title_keywords: list[str] | None = None
) -> list[dict[str, Any]]:
    return await run_in_search_executor(
        deps, list_documents, deps, category=category, title_keywords=title_keywords
    )


async def aresolve_titles(deps: AgentDeps, titles: list[str], *, category: str = "") -> list[str]:
    return await run_in_search_executor(deps, resolve_titles, deps, titles, category=category)
