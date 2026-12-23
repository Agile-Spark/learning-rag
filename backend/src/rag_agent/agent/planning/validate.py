"""把模型计划校验成可执行动作；非法则回退 Standard。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.planning.types import (
    ACTION_TYPES,
    CANDIDATE_K,
    EVIDENCE_KINDS,
    FUSION_K,
    MAX_ACTIONS,
    MODES,
    RETRY_EXTRA_CANDIDATES,
    RETRY_EXTRA_TOP_K,
    TASKS,
    TOP_K,
)


def default_need() -> dict[str, Any]:
    return {
        "task": "lookup",
        "targets": [],
        "scope": {"category": "", "title_keywords": []},
        "constraints": [],
        "evidence_kind": "passages",
        "signals": {
            "multi_doc": False,
            "multi_condition": False,
            "depends_on_history": False,
            "underspecified": False,
            "needs_iteration": False,
        },
    }


def default_standard_plan(query: str, *, retry: int = 0) -> dict[str, Any]:
    return {
        "mode": "standard",
        "rewritten_query": query,
        "need": default_need(),
        "actions": [{"id": "a1", "type": "search_passages", "query": query, "titles": []}],
        "retrieval_config": _retrieval_config(query, retry),
    }


def _retrieval_config(query: str, retry: int) -> dict[str, Any]:
    return {
        "query": query,
        "mode": "hybrid",
        "top_k": TOP_K + RETRY_EXTRA_TOP_K * retry,
        "candidate_k": CANDIDATE_K + RETRY_EXTRA_CANDIDATES * retry,
        "fusion_k": FUSION_K,
        "retry": retry,
    }


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def normalize_need(draft: dict[str, Any] | None, *, category: str) -> dict[str, Any]:
    need = default_need()
    if not draft:
        if category:
            need["scope"]["category"] = category
        return need
    task = str(draft.get("task", "")).strip()
    kind = str(draft.get("evidence_kind", "")).strip()
    if task in TASKS:
        need["task"] = task
    if kind in EVIDENCE_KINDS:
        need["evidence_kind"] = kind
    need["targets"] = _as_str_list(draft.get("targets"))
    need["constraints"] = _as_str_list(draft.get("constraints"))
    scope = draft.get("scope") if isinstance(draft.get("scope"), dict) else {}
    need["scope"] = {
        "category": category or str(scope.get("category", "")).strip(),
        "title_keywords": _as_str_list(scope.get("title_keywords")),
    }
    signals = draft.get("signals") if isinstance(draft.get("signals"), dict) else {}
    for key in need["signals"]:
        need["signals"][key] = bool(signals.get(key))
    return need


def _normalize_action(raw: Any, index: int, fallback_query: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    action_type = str(raw.get("type", "")).strip()
    if action_type not in ACTION_TYPES:
        return None
    action = {
        "id": str(raw.get("id") or f"a{index}"),
        "type": action_type,
        "query": str(raw.get("query") or fallback_query).strip() or fallback_query,
        "titles": _as_str_list(raw.get("titles")),
        "category": str(raw.get("category", "")).strip(),
        "title_keywords": _as_str_list(raw.get("title_keywords")),
        "doc_ids": _as_str_list(raw.get("doc_ids")),
    }
    return action


def choose_mode(need: dict[str, Any], requested: str) -> str:
    signals = need.get("signals") or {}
    if requested == "agentic" and signals.get("needs_iteration"):
        return "agentic"
    if requested == "agentic":
        return "adaptive"
    if requested in MODES:
        return requested
    task = need.get("task")
    kind = need.get("evidence_kind")
    if task == "lookup" and kind == "passages" and not signals.get("multi_doc"):
        return "standard"
    return "adaptive"


def validate_plan(
    draft: dict[str, Any] | None,
    *,
    question: str,
    rewritten: str,
    category: str,
    retry: int = 0,
) -> dict[str, Any]:
    query = rewritten or question
    if not draft:
        plan = default_standard_plan(query, retry=retry)
        plan["need"] = normalize_need(None, category=category)
        return plan

    need = normalize_need(draft, category=category)
    requested = str(draft.get("mode", "")).strip()
    mode = choose_mode(need, requested)
    actions: list[dict[str, Any]] = []
    for index, raw in enumerate(draft.get("actions") or [], start=1):
        action = _normalize_action(raw, index, query)
        if action is not None:
            actions.append(action)
        if len(actions) >= MAX_ACTIONS:
            break
    if not actions:
        if need["evidence_kind"] == "documents" or need["task"] == "enumerate":
            actions = [
                {
                    "id": "a1",
                    "type": "list_documents",
                    "query": query,
                    "titles": [],
                    "category": need["scope"]["category"],
                    "title_keywords": need["scope"]["title_keywords"],
                    "doc_ids": [],
                }
            ]
            mode = "adaptive" if mode == "standard" else mode
        elif need["targets"]:
            actions = [
                {
                    "id": f"a{i}",
                    "type": "search_in_docs",
                    "query": f"{title} {query}".strip(),
                    "titles": [title],
                    "category": need["scope"]["category"],
                    "title_keywords": [],
                    "doc_ids": [],
                }
                for i, title in enumerate(need["targets"][:MAX_ACTIONS], start=1)
            ]
            if mode == "standard":
                mode = "adaptive"
        else:
            return default_standard_plan(query, retry=retry) | {
                "need": need,
                "rewritten_query": query,
            }

    if mode == "standard":
        actions = [
            {
                "id": "a1",
                "type": "search_passages",
                "query": query,
                "titles": [],
                "category": category,
                "title_keywords": [],
                "doc_ids": [],
            }
        ]

    return {
        "mode": mode,
        "rewritten_query": str(draft.get("rewritten_query") or query).strip() or query,
        "need": need,
        "actions": actions,
        "retrieval_config": _retrieval_config(
            str(draft.get("rewritten_query") or query).strip() or query, retry
        ),
    }
