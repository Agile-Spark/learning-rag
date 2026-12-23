"""节点轨迹与流式事件。

traced 给节点包一层：记录耗时、输入（inputs，取自节点收到的 state）与输出摘要
（summarize，取自节点返回的更新），写进 state["trace"]；节点若调用了聊天模型，把用量放在
更新的 _usage 里，traced 会挪到轨迹记录上。节点抛异常时，把出错的节点名挂在异常上，
由 runtime 写入失败轨迹。emit 向 SSE 推送自定义事件（token / reset），在图外调用时静默忽略。
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from typing import Any, Protocol

from langgraph.config import get_stream_writer

from rag_agent.agent.state import RESET_KEY, AgentState
from rag_agent.models.schemas import Usage


class Node(Protocol):
    def __call__(self, state: AgentState) -> dict[str, Any]: ...


Summarize = Callable[[dict[str, Any]], dict[str, Any]]
DescribeInput = Callable[[AgentState], dict[str, Any]]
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
) -> dict[str, Any]:
    """把一次聊天调用的用量挂到节点更新上，由 traced 写入该步轨迹。"""
    total = usage.total_tokens or (usage.prompt_tokens + usage.completion_tokens)
    update["_usage"] = {
        "model": model,
        "prompt_tokens": int(usage.prompt_tokens),
        "completion_tokens": int(usage.completion_tokens),
        "total_tokens": int(total),
        "estimated": bool(estimated),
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
        @functools.wraps(node)
        def wrapper(state: AgentState) -> dict[str, Any]:
            started = time.monotonic()
            node_input = inputs(state) if inputs else {}
            try:
                update = node(state)
            except Exception as exc:
                setattr(exc, NODE_ATTR, name)
                raise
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
            return update

        return wrapper

    return decorate
