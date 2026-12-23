"""对话：POST /chat（SSE 流式）、会话历史、执行轨迹、用量统计。

SSE 事件见 rag_agent.agent.runtime：meta / node / token / reset / done / error。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from api.admin.deps import AgentDep, get_settings
from rag_agent.observability.traces import TraceStore

router = APIRouter(tags=["chat"])

SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"
SessionIdPath = Annotated[str, Path(pattern=SESSION_ID_PATTERN)]


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    # 不传则新建会话，done 事件里会返回；同一个 session_id 的多轮问答共享历史
    session_id: str | None = Field(default=None, pattern=SESSION_ID_PATTERN)
    # 只在这个类别的文档里检索
    category: str = Field(default="", max_length=200)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("question 不能为空")
        return value


def _sse(events: Iterator[dict[str, Any]]) -> Iterator[str]:
    for event in events:
        data = json.dumps(event["data"], ensure_ascii=False, default=str)
        yield f"event: {event['event']}\ndata: {data}\n\n"


@router.post("/chat")
def chat(body: ChatRequest, agent: AgentDep) -> StreamingResponse:
    events = agent.stream_chat(body.question, session_id=body.session_id, category=body.category)
    return StreamingResponse(
        _sse(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/chat/sessions")
def list_sessions(
    request: Request, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> dict[str, Any]:
    settings = get_settings(request)
    sessions = TraceStore(settings.database_url, settings.schema).list_sessions(limit)
    return {"sessions": sessions}


@router.get("/chat/sessions/{session_id}/messages")
def session_messages(session_id: SessionIdPath, agent: AgentDep) -> dict[str, Any]:
    return {"session_id": session_id, "messages": agent.history(session_id)}


@router.get("/chat/sessions/{session_id}/usage")
def session_usage(session_id: SessionIdPath, request: Request) -> dict[str, Any]:
    settings = get_settings(request)
    return TraceStore(settings.database_url, settings.schema).session_usage(session_id)


@router.get("/chat/usage/stats")
def usage_stats(request: Request, days: Annotated[int, Query(ge=1, le=90)] = 30) -> dict[str, Any]:
    settings = get_settings(request)
    return TraceStore(settings.database_url, settings.schema).usage_stats(days)


@router.delete("/chat/sessions/{session_id}", status_code=204)
def delete_session(session_id: SessionIdPath, agent: AgentDep) -> Response:
    agent.delete_session(session_id)
    return Response(status_code=204)


@router.get("/chat/traces/{trace_id}")
def get_trace(
    trace_id: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")], request: Request
) -> dict[str, Any]:
    settings = get_settings(request)
    trace = TraceStore(settings.database_url, settings.schema).get(trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="轨迹不存在。")
    return trace
