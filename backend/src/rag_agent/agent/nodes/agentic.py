"""Agentic：受限 ReAct 取证循环（隔离子图的三个叶子节点）。

每个节点都是顶层 (state, runtime) 函数：agentic_decide 做一次决策，agentic_tool 执行一次
取证动作，agentic_audit 把累计证据交给统一审计。循环、迭代/工具预算、连续重复与墙钟超时
由子图状态与条件边驱动，不再在节点内手写循环。
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from langgraph.runtime import Runtime

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.evidence_audit import audit_evidence, documents_mode, key_conditions
from rag_agent.agent.planning.parse import parse_agentic_decision
from rag_agent.agent.planning.prompts import build_agentic_messages
from rag_agent.agent.planning.types import (
    AGENTIC_TIMEOUT_S,
    AGENTIC_TOOL_FAILURE_LIMIT,
    AUX_MAX_TOKENS,
    CONSECUTIVE_DUP_LIMIT,
    MAX_AGENTIC_ITERS,
    MAX_AGENTIC_TOOLS,
    OBSERVATION_CHARS,
    TOP_K,
)
from rag_agent.agent.state import history_of
from rag_agent.agent.tools.actions import action_key, aexecute_action
from rag_agent.agent.tracing import degraded, traced, with_usage
from rag_agent.model_gateway.exceptions import ModelGatewayError

if TYPE_CHECKING:
    from rag_agent.agent.graphs.agentic import AgenticState

STOP_FINISH = "finish"
STOP_TIMEOUT = "timeout"
STOP_MAX_ITERS = "max_iters"
STOP_MAX_TOOLS = "max_tools"
STOP_DUPLICATES = "duplicate_limit"
STOP_MODEL_ERROR = "model_error"
STOP_TOOL_ERROR = "tool_error"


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


def _decide_summary(update: dict[str, Any]) -> dict[str, Any]:
    action = update.get("pending_action")
    return {
        "iteration": update.get("iteration", 0),
        "stop_reason": update.get("stop_reason", ""),
        "tool": action.get("type", "") if action else "",
        "tool_calls": update.get("tool_calls", 0),
    }


@traced(
    "agentic_decide",
    _decide_summary,
    inputs=lambda s: {
        "question": s.get("rewritten_query") or s.get("question", ""),
        "iteration": s.get("iteration", 0),
        "tool_calls": s.get("tool_calls", 0),
    },
)
async def agentic_decide(state: AgenticState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    question = state.get("rewritten_query") or state.get("question", "")
    history = history_of(state)
    category = state.get("category", "")
    now = time.time()
    deadline_at = float(state.get("deadline_at") or 0.0)
    if not deadline_at:
        deadline_at = now + AGENTIC_TIMEOUT_S
    iteration = int(state.get("iteration", 0))
    tool_calls = int(state.get("tool_calls", 0))
    update: dict[str, Any] = {
        "deadline_at": deadline_at,
        "iteration": iteration,
        "tool_calls": tool_calls,
        "pending_action": None,
    }
    if now >= deadline_at:
        update["stop_reason"] = STOP_TIMEOUT
        return update
    if iteration >= MAX_AGENTIC_ITERS:
        update["stop_reason"] = STOP_MAX_ITERS
        return update

    iteration += 1
    update["iteration"] = iteration
    observations = list(state.get("observations") or [])
    try:
        result = await deps.chat.acomplete(
            build_agentic_messages(question, observations, history),
            temperature=0,
            max_tokens=AUX_MAX_TOKENS,
        )
    except ModelGatewayError as exc:
        update["stop_reason"] = STOP_MODEL_ERROR
        return degraded(update, f"Agentic 决策失败：{exc}")

    decision = parse_agentic_decision(result.text) or {"action": "finish"}
    if decision["action"] == "finish":
        update["stop_reason"] = STOP_FINISH
        return with_usage(
            update,
            model=result.model,
            usage=result.usage,
            estimated=result.estimated,
            usage_status=getattr(result, "usage_status", None),
            call_id=getattr(result, "call_id", None),
        )
    if tool_calls >= MAX_AGENTIC_TOOLS:
        update["stop_reason"] = STOP_MAX_TOOLS
        return with_usage(
            update,
            model=result.model,
            usage=result.usage,
            estimated=result.estimated,
            usage_status=getattr(result, "usage_status", None),
            call_id=getattr(result, "call_id", None),
        )

    action = {
        "id": f"t{iteration}",
        "type": decision["name"],
        "query": question if decision["query"] == "" else decision["query"],
        "category": category if decision["category"] == "" else decision["category"],
        "titles": decision["titles"],
        "title_keywords": decision["title_keywords"],
        "doc_ids": decision["doc_ids"],
    }
    key = action_key(action)
    seen_calls = list(state.get("seen_calls") or [])
    if key in seen_calls:
        consecutive_dups = int(state.get("consecutive_dups", 0)) + 1
        observations.append("该调用已执行过，请换关键词或直接结束。")
        update["consecutive_dups"] = consecutive_dups
        update["observations"] = observations
        if consecutive_dups >= CONSECUTIVE_DUP_LIMIT:
            observations.append("连续重复调用，强制结束取证。")
            update["stop_reason"] = STOP_DUPLICATES
        else:
            update["stop_reason"] = ""
        return with_usage(
            update,
            model=result.model,
            usage=result.usage,
            estimated=result.estimated,
            usage_status=getattr(result, "usage_status", None),
            call_id=getattr(result, "call_id", None),
        )

    if key is not None:
        seen_calls.append(key)
    update["consecutive_dups"] = 0
    update["seen_calls"] = seen_calls
    update["tool_calls"] = tool_calls + 1
    update["pending_action"] = action
    update["stop_reason"] = ""
    return with_usage(
        update,
        model=result.model,
        usage=result.usage,
        estimated=result.estimated,
        usage_status=getattr(result, "usage_status", None),
        call_id=getattr(result, "call_id", None),
    )


def _tool_summary(update: dict[str, Any]) -> dict[str, Any]:
    return {
        "hits": len(update.get("hits") or []),
        "observations": len(update.get("observations") or []),
        "stop_reason": update.get("stop_reason", ""),
        "error_code": update.get("error_code"),
    }


@traced(
    "agentic_tool",
    _tool_summary,
    inputs=lambda s: {
        "tool": (s.get("pending_action") or {}).get("type", ""),
        "query": (s.get("pending_action") or {}).get("query", ""),
    },
)
async def agentic_tool(state: AgenticState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    action = dict(state.get("pending_action") or {})
    category = state.get("category", "")
    deadline_at = float(state.get("deadline_at") or 0.0)
    if deadline_at > 0 and time.time() >= deadline_at:
        return {"pending_action": None, "stop_reason": STOP_TIMEOUT}
    payload = await aexecute_action(deps, action, category=category, top_k=TOP_K)
    hits = list(state.get("hits") or [])
    seen = set(state.get("seen_chunks") or [])
    for hit in payload.get("hits") or []:
        chunk_id = str(hit.get("chunk_id"))
        if chunk_id not in seen:
            seen.add(chunk_id)
            hits.append(hit)
    observations = list(state.get("observations") or [])
    error_code = payload.get("error_code")
    failures = int(state.get("consecutive_tool_failures") or 0)
    successes = int(state.get("tool_successes") or 0)
    errors = list(state.get("tool_errors") or [])
    update: dict[str, Any] = {
        "hits": hits,
        "seen_chunks": sorted(seen),
        "observations": observations,
        "pending_action": None,
        "stop_reason": "",
    }
    if error_code is None:
        observations.append(_observe(action.get("type", ""), payload))
        update["consecutive_tool_failures"] = 0
        update["tool_successes"] = successes + 1
        return update
    failures += 1
    errors.append(
        {
            "tool": action.get("type", ""),
            "error_code": error_code,
            "retryable": bool(payload.get("retryable")),
        }
    )
    observations.append(f"{action.get('type', '')} 执行失败（{error_code}）")
    update.update(
        {
            "consecutive_tool_failures": failures,
            "tool_errors": errors,
            "error_code": error_code,
        }
    )
    if not payload.get("retryable") or failures >= AGENTIC_TOOL_FAILURE_LIMIT:
        update["stop_reason"] = STOP_TOOL_ERROR
    return degraded(update, f"{action.get('type', '')} 执行失败：{error_code}")


def _audit_summary(update: dict[str, Any]) -> dict[str, Any]:
    audit = update["evidence_audit"]
    return {
        "hits": len(update["reranked_results"]),
        "next_action": update["next_action"],
        "verdict": audit["verdict"],
        "conflicts": len(audit["conflicts"]),
        **{key: audit[key] for key in ("tool_errors", "error_codes") if key in audit},
    }


@traced(
    "agentic_audit",
    _audit_summary,
    inputs=lambda s: {
        "hits": len(s.get("hits") or []),
        "tool_calls": s.get("tool_calls", 0),
        "stop_reason": s.get("stop_reason", ""),
    },
)
async def agentic_audit(state: AgenticState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    question = state.get("rewritten_query") or state.get("question", "")
    hits = list(state.get("hits") or [])
    tool_errors = list(state.get("tool_errors") or [])
    tool_successes = int(state.get("tool_successes") or 0)
    tool_calls = int(state.get("tool_calls", 0))
    need = state.get("need") or {}
    signals = need.get("signals") or {}
    if not hits and tool_errors and tool_successes == 0:
        codes = [item.get("error_code") for item in tool_errors]
        return {
            "reranked_results": [],
            "evidence_score": 0.0,
            "evidence_sufficient": False,
            "evidence_audit": {
                "verdict": "tool_unavailable",
                "next_action": "tool_unavailable",
                "relevance": 0.0,
                "gaps": [],
                "conflicts": [],
                "tool_errors": len(tool_errors),
                "error_codes": codes,
            },
            "partial": False,
            "coverage_gaps": [],
            "next_action": "tool_unavailable",
            "fixed_reply": "tool_unavailable",
        }
    audit = audit_evidence(
        state.get("question", "") or question,
        hits,
        query=question,
        threshold=deps.settings.agent_evidence_threshold,
        conditions=key_conditions(need),
        attempts=max(tool_calls, 1),
        max_attempts=MAX_AGENTIC_TOOLS,
        allow_retry=False,
        underspecified=bool(signals.get("underspecified")),
        documents=documents_mode(need),
    )
    verdict = audit["verdict"]
    action = audit["next_action"]
    gaps = list(audit["gaps"])
    update: dict[str, Any] = {
        "reranked_results": hits,
        "evidence_score": audit["relevance"],
        "evidence_sufficient": verdict in ("sufficient", "partial"),
        "evidence_audit": audit,
        "partial": verdict == "partial",
        "coverage_gaps": gaps,
        "next_action": action,
    }
    if action in ("refuse", "clarify"):
        update["evidence_sufficient"] = False
        update["partial"] = False
        update["fixed_reply"] = "no_evidence" if action == "refuse" else "clarify"
    elif tool_errors:
        update["partial"] = True
        for item in tool_errors:
            gap = f"部分检索工具暂不可用（{item.get('error_code')}）"
            if gap not in gaps:
                gaps.append(gap)
        update["coverage_gaps"] = gaps
    return update
