"""HTTP 公开响应投影：只构造白名单字段。"""

from __future__ import annotations

from typing import Any

PUBLIC_ERROR_MESSAGES = {
    "model_unavailable": "对话模型暂不可用，请稍后重试。",
    "model_error": "对话失败，请稍后重试。",
    "internal": "服务内部错误，请稍后重试。",
}


def project_citation(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "index": item.get("index"),
        "title": item.get("title", ""),
        "category": item.get("category", ""),
        "article_no": item.get("article_no", ""),
        "page": item.get("page"),
        "text": item.get("text", ""),
    }


def project_citations(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    return [project_citation(item) for item in items if isinstance(item, dict)]


def project_history_message(item: dict[str, Any]) -> dict[str, Any]:
    message = {"role": item.get("role"), "content": item.get("content", "")}
    if item.get("role") == "assistant":
        message["citations"] = project_citations(item.get("citations"))
        message["trace_id"] = item.get("trace_id", "")
    return message


def project_event(event: dict[str, Any]) -> dict[str, Any] | None:
    name = event.get("event")
    data = event.get("data") or {}
    if name == "meta":
        return {
            "event": "meta",
            "data": {
                "request_id": data.get("request_id", ""),
                "session_id": data.get("session_id", ""),
            },
        }
    if name == "token":
        return {"event": "token", "data": {"text": data.get("text", "")}}
    if name == "reset":
        return {"event": "reset", "data": {}}
    if name == "done":
        response = data.get("response") or {}
        return {
            "event": "done",
            "data": {
                "session_id": data.get("session_id", ""),
                "trace_id": data.get("trace_id", ""),
                "latency_ms": data.get("latency_ms", 0),
                "response": {
                    "answer": response.get("answer", ""),
                    "citations": project_citations(response.get("citations")),
                    "partial": bool(response.get("partial")),
                },
            },
        }
    if name == "error":
        code = str(data.get("code") or "internal")
        return {
            "event": "error",
            "data": {
                "code": code if code in PUBLIC_ERROR_MESSAGES else "internal",
                "message": PUBLIC_ERROR_MESSAGES.get(code, PUBLIC_ERROR_MESSAGES["internal"]),
                "request_id": data.get("request_id", ""),
            },
        }
    return None


def _public_trace_error(error: Any) -> str | None:
    if error in (None, ""):
        return None
    return PUBLIC_ERROR_MESSAGES["internal"]


def project_trace(trace: dict[str, Any]) -> dict[str, Any]:
    """管理员本人轨迹：保留诊断字段，异常原文替换为稳定提示。"""
    steps = []
    for step in trace.get("steps") or []:
        if not isinstance(step, dict):
            continue
        cleaned = {
            "node": step.get("node"),
            "status": step.get("status"),
            "duration_ms": step.get("duration_ms"),
            "summary": step.get("summary") or {},
        }
        if "reason" in step:
            cleaned["reason"] = step["reason"]
        if "usage" in step:
            cleaned["usage"] = step["usage"]
        if "input" in step:
            cleaned["input"] = step["input"]
        steps.append(cleaned)
    return {
        "trace_id": trace.get("trace_id"),
        "session_id": trace.get("session_id"),
        "question": trace.get("question"),
        "intent": trace.get("intent"),
        "status": trace.get("status"),
        "answer": trace.get("answer"),
        "error": _public_trace_error(trace.get("error")),
        "steps": steps,
        "latency_ms": trace.get("latency_ms"),
        "created_at": trace.get("created_at"),
    }
