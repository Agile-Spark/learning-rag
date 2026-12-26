"""节点轨迹与流式事件。

traced 给节点包一层：记录耗时、输入（inputs，取自节点收到的 state）与输出摘要
（summarize，取自节点返回的更新），写进 state["trace"]；节点若调用了聊天模型，把用量放在
更新的 _usage 里，traced 会挪到轨迹记录上。节点抛异常时，把出错的节点名挂在异常上，
由 runtime 写入失败轨迹。emit 向 SSE 推送自定义事件（token / reset），在图外调用时静默忽略。

节点可以是 (state) 或 (state, runtime) 两种签名：依赖经 LangGraph 的 Runtime[AgentDeps]
注入。traced 按被装饰函数的位置参数数量返回显式 1 参或 2 参 wrapper，不用 *args/**kwargs，
确保 LangGraph 通过签名反射准确注入 runtime。
"""

from __future__ import annotations

import functools
import inspect
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from langgraph.config import get_stream_writer

from rag_agent.agent.state import RESET_KEY
from rag_agent.models.schemas import Usage

Node = Callable[..., dict[str, Any] | Awaitable[dict[str, Any]]]
Summarize = Callable[[dict[str, Any]], dict[str, Any]]
DescribeInput = Callable[..., dict[str, Any]]
NODE_ATTR = "agent_node"


def emit(event: dict[str, Any]) -> None:
    try:
        writer = get_stream_writer()
    except RuntimeError:  # 不在图的执行上下文里（单测直接调用节点）
        return
    writer(event)


def degraded(update: dict[str, Any], reason: str) -> dict[str, Any]:
    """节点遇到可容忍的问题（模型失败、重排失败…）改走降级逻辑时调用，会在轨迹里标出来。"""
    update["_degraded"] = reason
    return update


def with_usage(
    update: dict[str, Any],
    *,
    model: str,
    usage: Usage,
    estimated: bool = False,
    usage_status: str | None = None,
    call_id: str | None = None,
) -> dict[str, Any]:
    """把一次聊天调用的用量挂到节点更新上，由 traced 写入该步轨迹。"""
    total = usage.total_tokens or (usage.prompt_tokens + usage.completion_tokens)
    status = usage_status or ("estimated" if estimated else ("reported" if total else "unknown"))
    if status == "unknown" and total:
        status = "reported"
    if status == "unknown":
        total = 0
        usage = Usage()
        estimated = False
    update["_usage"] = {
        "model": model,
        "prompt_tokens": int(usage.prompt_tokens),
        "completion_tokens": int(usage.completion_tokens),
        "total_tokens": int(total),
        "estimated": bool(estimated),
        "usage_status": status,
    }
    if call_id is not None:
        update["_usage"]["call_id"] = call_id
    return update


def _positional_arity(func: Callable[..., Any]) -> int:
    params = inspect.signature(func).parameters.values()
    positional = (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )
    return sum(1 for param in params if param.kind in positional)


def _finalize_record(
    name: str,
    started: float,
    node_input: dict[str, Any],
    update: dict[str, Any],
    summarize: Summarize | None,
    reset: bool,
) -> dict[str, Any]:
    reason = update.pop("_degraded", None)
    usage = update.pop("_usage", None)
    record: dict[str, Any] = {
        "node": name,
        "status": "degraded" if reason else "ok",
        "duration_ms": int((time.monotonic() - started) * 1000),
        "input": node_input,
        "summary": summarize(update) if summarize else {},
    }
    if reason:
        record["reason"] = reason
    if usage:
        record["usage"] = usage
    update["trace"] = [{RESET_KEY: True}, record] if reset else [record]
    # 节点返回落库轨迹时，把本步记录补到末尾，避免 trace_record.steps 停在上一节点。
    trace_record = update.get("trace_record")
    if isinstance(trace_record, dict) and isinstance(trace_record.get("steps"), list):
        update["trace_record"] = {
            **trace_record,
            "steps": [*trace_record["steps"], record],
        }
    return update


def traced(
    name: str,
    summarize: Summarize | None = None,
    *,
    reset: bool = False,
    inputs: DescribeInput | None = None,
) -> Callable[[Node], Node]:
    def decorate(node: Node) -> Node:
        takes_runtime = _positional_arity(node) >= 2
        inputs_take_runtime = inputs is not None and _positional_arity(inputs) >= 2

        def describe(state: Mapping[str, Any], runtime: Any) -> dict[str, Any]:
            if inputs is None:
                return {}
            return inputs(state, runtime) if inputs_take_runtime else inputs(state)

        if inspect.iscoroutinefunction(node):

            async def arun(state: Mapping[str, Any], runtime: Any) -> dict[str, Any]:
                started = time.monotonic()
                try:
                    node_input = describe(state, runtime)
                    update = await (node(state, runtime) if takes_runtime else node(state))
                    return _finalize_record(name, started, node_input, update, summarize, reset)
                except Exception as exc:
                    setattr(exc, NODE_ATTR, name)
                    raise

            if takes_runtime:

                @functools.wraps(node)
                async def async_with_runtime(
                    state: Mapping[str, Any], runtime: Any
                ) -> dict[str, Any]:
                    return await arun(state, runtime)

                return async_with_runtime

            @functools.wraps(node)
            async def async_without_runtime(state: Mapping[str, Any]) -> dict[str, Any]:
                return await arun(state, None)

            return async_without_runtime

        def run(state: Mapping[str, Any], runtime: Any) -> dict[str, Any]:
            started = time.monotonic()
            try:
                node_input = describe(state, runtime)
                update = node(state, runtime) if takes_runtime else node(state)
                return _finalize_record(name, started, node_input, update, summarize, reset)
            except Exception as exc:
                setattr(exc, NODE_ATTR, name)
                raise

        if takes_runtime:

            @functools.wraps(node)
            def with_runtime(state: Mapping[str, Any], runtime: Any) -> dict[str, Any]:
                return run(state, runtime)

            return with_runtime

        @functools.wraps(node)
        def without_runtime(state: Mapping[str, Any]) -> dict[str, Any]:
            return run(state, None)

        return without_runtime

    return decorate
