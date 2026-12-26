"""快路由：对话门，并判断是否需要规划。"""

from __future__ import annotations

import re
from typing import Any

from langgraph.runtime import Runtime

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.planning.parse import parse_fast_route
from rag_agent.agent.planning.prompts import build_fast_route_messages
from rag_agent.agent.planning.types import AUX_MAX_TOKENS
from rag_agent.agent.state import AgentState, history_of
from rag_agent.agent.tracing import degraded, traced, with_usage
from rag_agent.model_gateway.exceptions import ModelGatewayError

_CHITCHAT = re.compile(
    r"^(你好|您好|hi|hello|嗨|在吗|早上好|下午好|晚上好|谢谢|多谢|感谢|辛苦了|再见|拜拜"
    r"|你是谁|你能做什么|你可以做什么|你有什么功能)[\s!！。.,，?？~]*$",
    re.IGNORECASE,
)


def _route_update(intent: str, needs_plan: bool) -> dict[str, Any]:
    knowledge = intent == "knowledge_qa"
    return {
        "intent": intent,
        "need_retrieval": knowledge,
        "needs_plan": bool(needs_plan) if knowledge else False,
    }


@traced(
    "fast_route",
    lambda u: {
        "intent": u["intent"],
        "need_retrieval": u["need_retrieval"],
        "needs_plan": u["needs_plan"],
    },
    inputs=lambda s: {
        "question": s.get("question", ""),
        "history_messages": len(history_of(s)),
    },
)
async def fast_route(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    question = state.get("question", "")
    history = history_of(state)
    if _CHITCHAT.match(question.strip()):
        return _route_update("chitchat", False)
    try:
        result = await deps.chat.acomplete(
            build_fast_route_messages(question, history),
            temperature=0,
            max_tokens=AUX_MAX_TOKENS,
        )
    except ModelGatewayError as exc:
        fallback = _route_update("knowledge_qa", bool(history))
        return degraded(fallback, f"快路由失败，按知识问答处理：{exc}")
    parsed = parse_fast_route(result.text)
    if parsed is None:
        fallback = _route_update("knowledge_qa", bool(history))
        return with_usage(
            degraded(
                fallback,
                f"无法解析快路由结果，按知识问答处理：{result.text[:60]!r}"
                f"（finish_reason={result.finish_reason}）",
            ),
            model=result.model,
            usage=result.usage,
            estimated=result.estimated,
            usage_status=getattr(result, "usage_status", None),
            call_id=getattr(result, "call_id", None),
        )
    needs_plan = parsed["needs_plan"] or bool(history)
    return with_usage(
        _route_update(parsed["intent"], needs_plan),
        model=result.model,
        usage=result.usage,
        estimated=result.estimated,
        usage_status=getattr(result, "usage_status", None),
        call_id=getattr(result, "call_id", None),
    )
