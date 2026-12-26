"""聊天调用的 Token 用量：优先用供应商返回的 usage，缺失时用 LiteLLM 本地分词估算。"""

from __future__ import annotations

from typing import Any, Literal

from rag_agent.models.schemas import ChatMessage, Usage

UsageStatus = Literal["reported", "estimated", "unknown"]


def usage_from(obj: Any) -> Usage:
    """从 LiteLLM 的 usage 对象取值；缺字段按 0。"""
    if obj is None:
        return Usage()
    prompt = int(getattr(obj, "prompt_tokens", 0) or 0)
    completion = int(getattr(obj, "completion_tokens", 0) or 0)
    total = int(getattr(obj, "total_tokens", 0) or 0) or (prompt + completion)
    return Usage(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)


def has_usage(usage: Usage) -> bool:
    return usage.total_tokens > 0 or usage.prompt_tokens > 0 or usage.completion_tokens > 0


def estimate_usage(model: str, messages: list[ChatMessage], completion: str) -> Usage:
    """供应商没返回用量时的本地估算。分词失败时返回全 0，由调用方决定是否采用。"""
    from litellm import token_counter

    prompt = int(
        token_counter(
            model=model,
            messages=[{"role": m.role, "content": m.content} for m in messages],
        )
        or 0
    )
    output = int(token_counter(model=model, text=completion) or 0) if completion else 0
    return Usage(prompt_tokens=prompt, completion_tokens=output, total_tokens=prompt + output)


def finalize_usage(
    model: str,
    messages: list[ChatMessage],
    completion: str,
    reported: Usage,
) -> tuple[Usage, bool]:
    """返回 (用量, 是否估算)。有供应商数字就原样用；否则尝试本地估算。"""
    if has_usage(reported):
        total = reported.total_tokens or (reported.prompt_tokens + reported.completion_tokens)
        return (
            Usage(
                prompt_tokens=reported.prompt_tokens,
                completion_tokens=reported.completion_tokens,
                total_tokens=total,
            ),
            False,
        )
    try:
        estimated = estimate_usage(model, messages, completion)
    except Exception:
        return Usage(), False
    if has_usage(estimated):
        return estimated, True
    return Usage(), False


def finalize_usage_with_status(
    model: str,
    messages: list[ChatMessage],
    completion: str,
    reported: Usage,
) -> tuple[Usage, bool, UsageStatus]:
    if has_usage(reported):
        total = reported.total_tokens or (reported.prompt_tokens + reported.completion_tokens)
        return (
            Usage(reported.prompt_tokens, reported.completion_tokens, total),
            False,
            "reported",
        )
    try:
        estimated = estimate_usage(model, messages, completion)
    except Exception:
        return Usage(), False, "unknown"
    if has_usage(estimated):
        return estimated, True, "estimated"
    return Usage(), False, "unknown"
