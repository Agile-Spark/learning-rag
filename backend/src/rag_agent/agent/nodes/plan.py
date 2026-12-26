"""规划：Standard 默认计划，以及需要时的一次结构化规划。"""

from __future__ import annotations

from typing import Any

from langgraph.runtime import Runtime

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.planning.parse import parse_plan_draft
from rag_agent.agent.planning.prompts import build_plan_messages
from rag_agent.agent.planning.types import AUX_MAX_TOKENS
from rag_agent.agent.planning.validate import default_standard_plan, validate_plan
from rag_agent.agent.state import AgentState, history_of
from rag_agent.agent.tools.filters import aallowed_doc_ids
from rag_agent.agent.tracing import degraded, traced, with_usage
from rag_agent.model_gateway.exceptions import ModelGatewayError


async def _filters(deps: AgentDeps, category: str) -> dict[str, Any]:
    if not category:
        return {}
    doc_ids = await aallowed_doc_ids(deps, category=category)
    return {"category": category, "doc_ids": doc_ids or []}


async def _plan_update(deps: AgentDeps, plan: dict[str, Any], category: str) -> dict[str, Any]:
    config = dict(plan["retrieval_config"])
    config["rerank"] = bool(deps.settings.agent_rerank and deps.reranker is not None)
    return {
        "plan": plan,
        "mode": plan["mode"],
        "need": plan["need"],
        "rewritten_query": plan["rewritten_query"],
        "knowledge_ids": [deps.settings.kb_name],
        "retrieval_config": config,
        "filters": await _filters(deps, category),
        "actions": plan["actions"],
    }


@traced(
    "prepare_standard",
    lambda u: {
        "mode": u["mode"],
        "query": u["retrieval_config"]["query"],
        "retry": u["retrieval_config"]["retry"],
    },
    inputs=lambda s: {
        "question": s.get("question", ""),
        "retry": s.get("retrieval_retry", 0),
    },
)
async def prepare_standard(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    retry = state.get("retrieval_retry", 0)
    question = state.get("question", "")
    rewritten = state.get("rewritten_query") or question
    query = question if retry else rewritten
    plan = default_standard_plan(query, retry=retry)
    plan["need"] = state.get("need") or plan["need"]
    return await _plan_update(deps, plan, state.get("category", ""))


@traced(
    "plan_request",
    lambda u: {
        "mode": u["mode"],
        "task": (u.get("need") or {}).get("task", ""),
        "actions": len(u.get("actions") or []),
        "query": u["rewritten_query"],
    },
    inputs=lambda s: {
        "question": s.get("question", ""),
        "history_messages": len(history_of(s)),
        "category": s.get("category", ""),
    },
)
async def plan_request(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    question = state.get("question", "")
    history = history_of(state)
    category = state.get("category", "")
    retry = state.get("retrieval_retry", 0)
    try:
        result = await (deps.rewrite_chat or deps.chat).acomplete(
            build_plan_messages(question, history),
            temperature=0,
            max_tokens=AUX_MAX_TOKENS,
        )
    except ModelGatewayError as exc:
        plan = validate_plan(
            None, question=question, rewritten=question, category=category, retry=retry
        )
        return degraded(
            await _plan_update(deps, plan, category),
            f"规划失败，回退 Standard：{exc}",
        )
    draft = parse_plan_draft(result.text)
    rewritten = question
    if draft and str(draft.get("rewritten_query") or "").strip():
        rewritten = str(draft["rewritten_query"]).strip()
    elif history:
        rewritten = question
    plan = validate_plan(
        draft,
        question=question,
        rewritten=rewritten if not retry else question,
        category=category,
        retry=retry,
    )
    update = await _plan_update(deps, plan, category)
    if draft is None:
        return with_usage(
            degraded(update, f"无法解析规划结果，回退 Standard：{result.text[:60]!r}"),
            model=result.model,
            usage=result.usage,
            estimated=result.estimated,
            usage_status=getattr(result, "usage_status", None),
            call_id=getattr(result, "call_id", None),
        )
    return with_usage(
        update,
        model=result.model,
        usage=result.usage,
        estimated=result.estimated,
        usage_status=getattr(result, "usage_status", None),
        call_id=getattr(result, "call_id", None),
    )
