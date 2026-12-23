"""执行一条已校验的取证动作。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.planning.types import TOP_K
from rag_agent.agent.tools.documents import documents_as_hits, list_documents, resolve_titles
from rag_agent.agent.tools.filters import allowed_doc_ids
from rag_agent.agent.tools.passages import search_passages


def run_action(
    deps: AgentDeps, action: dict[str, Any], *, category: str, top_k: int = TOP_K
) -> dict[str, Any]:
    action_type = action.get("type")
    scope = category or str(action.get("category") or "")
    if action_type == "list_documents":
        docs = list_documents(
            deps,
            category=scope,
            title_keywords=list(action.get("title_keywords") or []),
        )
        hits = documents_as_hits(docs)
        return {"ok": bool(hits), "hits": hits, "documents": docs}

    query = str(action.get("query") or "")
    requested = list(action.get("doc_ids") or [])
    if action_type == "search_in_docs":
        titles = list(action.get("titles") or [])
        requested = requested or resolve_titles(deps, titles, category=scope)
        allowed = allowed_doc_ids(deps, category=scope, requested=requested or None)
        if not allowed:
            return {"ok": False, "hits": [], "documents": []}
        hits = search_passages(deps, query, top_k=top_k, category=scope, doc_ids=allowed)
        return {"ok": bool(hits), "hits": hits, "documents": []}

    hits = search_passages(deps, query, top_k=top_k, category=scope, doc_ids=requested or None)
    return {"ok": bool(hits), "hits": hits, "documents": []}


def action_key(action: dict[str, Any]) -> str:
    titles = ",".join(action.get("titles") or [])
    keywords = ",".join(action.get("title_keywords") or [])
    doc_ids = ",".join(action.get("doc_ids") or [])
    return "|".join(
        [
            str(action.get("type", "")),
            str(action.get("query", "")).strip(),
            titles,
            str(action.get("category", "")),
            keywords,
            doc_ids,
        ]
    )
