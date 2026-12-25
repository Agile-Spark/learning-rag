"""Agentic：受限 ReAct 取证循环，结束后把证据交回统一生成。"""

from __future__ import annotations

import time
from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.evidence_audit import audit_evidence, documents_mode, key_conditions
from rag_agent.agent.planning.parse import parse_agentic_decision
from rag_agent.agent.planning.prompts import build_agentic_messages
from rag_agent.agent.planning.types import (
    AGENTIC_TIMEOUT_S,
    AUX_MAX_TOKENS,
    CONSECUTIVE_DUP_LIMIT,
    MAX_AGENTIC_ITERS,
    MAX_AGENTIC_TOOLS,
    OBSERVATION_CHARS,
    TOP_K,
)
from rag_agent.agent.state import AgentState, history_of
from rag_agent.agent.tools.actions import action_key, run_action
from rag_agent.agent.tracing import degraded, traced, with_usage
from rag_agent.model_gateway.exceptions import ModelGatewayError


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= OBSERVATION_CHARS else text[:OBSERVATION_CHARS] + "…"


def _observe(name: str, result: dict[str, Any]) -> str:
    if name == "list_documents":
        titles = "、".join(doc["title"] for doc in result.get("documents") or []) or "无"
        return _clip(f"list_documents → {titles}")
    snippets = []
    for hit in (result.get("hits") or [])[:3]:
        snippets.append(f"《{hit.get('title', '')}》{str(hit.get('text', ''))[:80]}")
    body = "；".join(snippets) if snippets else "无命中"
    return _clip(f"{name} → {body}")


def make_execute_agentic(deps: AgentDeps):
    @traced(
        "execute_agentic",
        lambda u: {
            "steps": len(u.get("react_steps") or []),
            "hits": len(u.get("reranked_results") or []),
            "next_action": u.get("next_action", ""),
        },
        inputs=lambda s: {"question": s.get("question", ""), "mode": s.get("mode", "")},
    )
    def execute_agentic(state: AgentState) -> dict[str, Any]:
        question = state.get("rewritten_query") or state.get("question", "")
        history = history_of(state)
        category = state.get("category", "")
        started = time.monotonic()
        observations: list[str] = []
        steps: list[dict[str, Any]] = []
        hits: list[dict[str, Any]] = []
        seen_chunks: set[str] = set()
        seen_calls: set[str] = set()
        tool_calls = 0
        consecutive_dups = 0
        last_usage = None
        degraded_reason = ""

        for index in range(1, MAX_AGENTIC_ITERS + 1):
            if time.monotonic() - started >= AGENTIC_TIMEOUT_S:
                observations.append("已达到时间预算，停止取证。")
                break
            try:
                result = deps.chat.complete(
                    build_agentic_messages(question, observations, history),
                    temperature=0,
                    max_tokens=AUX_MAX_TOKENS,
                )
            except ModelGatewayError as exc:
                degraded_reason = f"Agentic 决策失败：{exc}"
                break
            last_usage = result
            decision = parse_agentic_decision(result.text) or {"action": "finish"}
            if decision["action"] == "finish":
                steps.append({"iteration": index, "action": "finish"})
                break
            if tool_calls >= MAX_AGENTIC_TOOLS:
                observations.append("已达到工具调用上限，停止取证。")
                break
            action = {
                "id": f"t{index}",
                "type": decision["name"],
                "query": decision.get("query") or question,
                "titles": decision.get("titles") or [],
                "category": decision.get("category") or category,
                "title_keywords": decision.get("title_keywords") or [],
                "doc_ids": [],
            }
            key = action_key(action)
            if key in seen_calls:
                consecutive_dups += 1
                observations.append("该调用已执行过，请换关键词或直接结束。")
                steps.append({"iteration": index, "action": "duplicate", "tool": action["type"]})
                if consecutive_dups >= CONSECUTIVE_DUP_LIMIT:
                    observations.append("连续重复调用，强制结束取证。")
                    break
                continue
            consecutive_dups = 0
            seen_calls.add(key)
            tool_calls += 1
            payload = run_action(deps, action, category=category, top_k=TOP_K)
            for hit in payload.get("hits") or []:
                chunk_id = str(hit.get("chunk_id"))
                if chunk_id not in seen_chunks:
                    seen_chunks.add(chunk_id)
                    hits.append(hit)
            observation = _observe(action["type"], payload)
            observations.append(observation)
            steps.append(
                {
                    "iteration": index,
                    "action": "tool",
                    "tool": action["type"],
                    "ok": payload["ok"],
                }
            )

        # Agentic 的取证预算在循环里已经用完，这里只做最终判定，不再发起新检索。
        signals = (state.get("need") or {}).get("signals") or {}
        audit = audit_evidence(
            state.get("question", "") or question,
            hits,
            query=question,
            threshold=deps.settings.agent_evidence_threshold,
            conditions=key_conditions(state.get("need")),
            attempts=max(tool_calls, 1),
            max_attempts=MAX_AGENTIC_TOOLS,
            allow_retry=False,
            underspecified=bool(signals.get("underspecified")),
            documents=documents_mode(state.get("need")),
        )
        verdict = audit["verdict"]
        action = audit["next_action"]
        update: dict[str, Any] = {
            "reranked_results": hits,
            "react_steps": steps,
            "evidence_score": audit["relevance"],
            "evidence_sufficient": verdict in ("sufficient", "partial"),
            "evidence_audit": audit,
            "partial": verdict == "partial",
            "coverage_gaps": audit["gaps"],
            "next_action": action,
        }
        if action in ("refuse", "clarify"):
            update["evidence_sufficient"] = False
            update["partial"] = False
            update["fixed_reply"] = "no_evidence" if action == "refuse" else "clarify"
        if degraded_reason:
            update = degraded(update, degraded_reason)
        if last_usage is None:
            return update
        return with_usage(
            update,
            model=last_usage.model,
            usage=last_usage.usage,
            estimated=last_usage.estimated,
        )

    return execute_agentic
