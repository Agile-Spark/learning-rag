"""解析快路由、规划与 Agentic 决策。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.planning.types import EVIDENCE_KINDS, INTENTS, MODES, TASKS
from rag_agent.rag.generation.prompts import extract_json


def parse_fast_route(text: str) -> dict[str, Any] | None:
    data = extract_json(text)
    if data is None:
        intent = text.strip().strip('"')
        return {"intent": intent, "needs_plan": False} if intent in INTENTS else None
    intent = str(data.get("intent", "")).strip()
    if intent not in INTENTS:
        return None
    needs_plan = bool(data.get("needs_plan")) if intent == "knowledge_qa" else False
    return {"intent": intent, "needs_plan": needs_plan}


def parse_plan_draft(text: str) -> dict[str, Any] | None:
    data = extract_json(text)
    if not data:
        return None
    task = str(data.get("task", "")).strip()
    kind = str(data.get("evidence_kind", "")).strip()
    mode = str(data.get("mode", "")).strip()
    if task and task not in TASKS:
        return None
    if kind and kind not in EVIDENCE_KINDS:
        return None
    if mode and mode not in MODES:
        return None
    return data


def parse_agentic_decision(text: str) -> dict[str, Any] | None:
    data = extract_json(text)
    if not data:
        return None
    action = str(data.get("action", "")).strip()
    if action == "finish":
        return {"action": "finish"}
    if action != "tool":
        return None
    name = str(data.get("name", "")).strip()
    if name not in ("search_passages", "list_documents", "search_in_docs"):
        return None
    return {
        "action": "tool",
        "name": name,
        "query": str(data.get("query", "")).strip(),
        "titles": [str(t).strip() for t in data.get("titles") or [] if str(t).strip()],
        "category": str(data.get("category", "")).strip(),
        "title_keywords": [
            str(t).strip() for t in data.get("title_keywords") or [] if str(t).strip()
        ],
    }
