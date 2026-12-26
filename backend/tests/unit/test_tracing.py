from __future__ import annotations

import asyncio
import inspect
from typing import Any

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from typing_extensions import TypedDict

from rag_agent.agent.state import RESET_KEY
from rag_agent.agent.tracing import NODE_ATTR, degraded, traced, with_usage
from rag_agent.models.schemas import Usage


class GraphState(TypedDict):
    value: int
    trace: list


def _update(value: int) -> dict[str, Any]:
    return with_usage(
        degraded({"value": value, "trace_record": {"steps": [{"node": "prior"}]}}, "fallback"),
        model="chat",
        usage=Usage(5, 3),
        estimated=True,
    )


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize("takes_runtime", [False, True])
async def test_traced_preserves_signature_and_records_update(is_async, takes_runtime) -> None:
    def sync_one(state):
        return _update(state["value"])

    def sync_two(state, runtime):
        return _update(state["value"] + runtime.context)

    async def async_one(state):
        return _update(state["value"])

    async def async_two(state, runtime):
        return _update(state["value"] + runtime.context)

    def describe_one(state):
        return {"value": state["value"]}

    def describe_two(state, runtime):
        return {"value": state["value"], "context": runtime.context}

    if is_async:
        node = async_two if takes_runtime else async_one
    else:
        node = sync_two if takes_runtime else sync_one
    wrapped = traced(
        "test",
        summarize=lambda update: {"value": update["value"]},
        reset=True,
        inputs=describe_two if takes_runtime else describe_one,
    )(node)
    assert inspect.signature(wrapped) == inspect.signature(node)
    assert tuple(inspect.signature(wrapped, follow_wrapped=False).parameters) == (
        ("state", "runtime") if takes_runtime else ("state",)
    )
    assert inspect.iscoroutinefunction(wrapped) == is_async

    args = ({"value": 4}, Runtime(context=3)) if takes_runtime else ({"value": 4},)
    result = await wrapped(*args) if is_async else wrapped(*args)
    reset, record = result["trace"]
    assert reset == {RESET_KEY: True}
    assert isinstance(record.pop("duration_ms"), int)
    assert record == {
        "node": "test",
        "status": "degraded",
        "input": {"value": 4, "context": 3} if takes_runtime else {"value": 4},
        "summary": {"value": 7 if takes_runtime else 4},
        "reason": "fallback",
        "usage": {
            "model": "chat",
            "prompt_tokens": 5,
            "completion_tokens": 3,
            "total_tokens": 8,
            "estimated": True,
            "usage_status": "estimated",
        },
    }
    assert result["trace_record"]["steps"] == [{"node": "prior"}, record]
    assert "_degraded" not in result and "_usage" not in result


async def test_traced_async_runtime_is_injected_by_langgraph() -> None:
    @traced("act")
    async def act(state: GraphState, runtime: Runtime[int]) -> dict[str, Any]:
        return {"value": state["value"] + runtime.context}

    graph = StateGraph(GraphState, context_schema=int)
    graph.add_node("act", act)
    graph.add_edge(START, "act")
    graph.add_edge("act", END)
    result = await graph.compile().ainvoke({"value": 1}, context=2)
    assert result["value"] == 3
    assert result["trace"][0]["node"] == "act"


async def test_traced_tags_sync_and_async_errors_and_propagates_cancellation() -> None:
    @traced("sync")
    def sync_node(state):
        raise ValueError("sync failure")

    @traced("async")
    async def async_node(state):
        raise ValueError("async failure")

    @traced("cancel")
    async def cancelled_node(state):
        raise asyncio.CancelledError

    with pytest.raises(ValueError, match="sync failure") as sync_error:
        sync_node({})
    assert getattr(sync_error.value, NODE_ATTR) == "sync"
    with pytest.raises(ValueError, match="async failure") as async_error:
        await async_node({})
    assert getattr(async_error.value, NODE_ATTR) == "async"
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await cancelled_node({})
    assert not hasattr(cancelled.value, NODE_ATTR)
