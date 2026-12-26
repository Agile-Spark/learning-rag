"""对话：POST /chat（公开 SSE）、本人历史、管理员本人轨迹、用量统计。"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from api.admin.deps import get_agent, get_checkpointer, get_settings
from api.admin.public import project_event, project_history_message, project_trace
from rag_agent.agent.chat_sessions import ChatSessionService
from rag_agent.agent.checkpoints import history_from_checkpointer
from rag_agent.identity.errors import ConflictError, NotFoundError
from rag_agent.observability.traces import TraceStore

router = APIRouter(tags=["chat"])

SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"
SessionIdPath = Annotated[str, Path(pattern=SESSION_ID_PATTERN)]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, pattern=SESSION_ID_PATTERN)
    category: str = Field(default="", max_length=200)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("question 不能为空")
        return value

    @model_validator(mode="before")
    @classmethod
    def _session_id_rules(cls, data: Any) -> Any:
        if isinstance(data, dict) and "session_id" in data and data["session_id"] is None:
            raise ValueError("session_id 不能为 null")
        if isinstance(data, dict) and data.get("session_id") == "":
            raise ValueError("session_id 不能为空")
        return data


def _sessions(request: Request) -> ChatSessionService:
    settings = get_settings(request)
    return ChatSessionService(
        settings.database_url,
        settings.schema,
        lease_ttl_seconds=settings.chat_session_lease_ttl_seconds,
        lease_keeper=getattr(request.app.state, "lease_keeper", None),
        pool=getattr(request.app.state, "db_pool", None),
    )


def _traces(request: Request) -> TraceStore:
    settings = get_settings(request)
    return TraceStore(
        settings.database_url, settings.schema, pool=getattr(request.app.state, "db_pool", None)
    )


def _owner(request: Request) -> UUID:
    return request.state.principal.user_id


class _ChatEventStream:
    """即使生成器从未迭代，关闭或释放对象时也要收尾占用。"""

    def __init__(
        self,
        events: Iterator[dict[str, Any]],
        release: Callable[[bool], None],
    ) -> None:
        self._events = events
        self._release = release
        self._started = False
        self._closed = False

    def __iter__(self) -> _ChatEventStream:
        return self

    def __next__(self) -> str:
        self._started = True
        try:
            event = next(self._events)
        except StopIteration:
            self.close()
            raise
        projected = project_event(event)
        while projected is None:
            try:
                event = next(self._events)
            except StopIteration:
                self.close()
                raise
            projected = project_event(event)
        data = json.dumps(projected["data"], ensure_ascii=False, default=str)
        return f"event: {projected['event']}\ndata: {data}\n\n"

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        closer = getattr(self._events, "close", None)
        try:
            if closer is not None:
                closer()
        finally:
            self._release(self._started)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001
            return


def _preflight_error(status_code: int, detail: str, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail, "request_id": request_id},
        headers={"Cache-Control": "no-store", "X-Request-ID": request_id},
    )


@router.post("/chat", response_model=None)
def chat(body: ChatRequest, request: Request) -> Response:
    sessions = _sessions(request)
    try:
        authorized = sessions.begin(_owner(request), body.question, body.session_id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="会话不存在。") from None
    except ConflictError:
        raise HTTPException(status_code=409, detail="该会话正在生成回答，请稍后再试。") from None

    started = False
    released = False

    def release(was_started: bool) -> None:
        nonlocal released
        if released:
            return
        released = True
        sessions.release(authorized, started=was_started)

    try:
        agent = get_agent(request)
    except HTTPException as exc:
        release(False)
        detail = exc.detail if isinstance(exc.detail, str) else "对话模型暂不可用，请稍后重试。"
        return _preflight_error(exc.status_code, detail, authorized.request_id)
    except Exception:
        release(False)
        return _preflight_error(503, "对话服务暂不可用，请稍后重试。", authorized.request_id)

    def events() -> Iterator[dict[str, Any]]:
        nonlocal started
        try:
            stream = agent.stream_chat(body.question, authorized, category=body.category)
            for event in stream:
                started = True
                if event["event"] == "error":
                    event = {
                        **event,
                        "data": {**event["data"], "request_id": authorized.request_id},
                    }
                yield event
        except GeneratorExit:
            raise
        except Exception:
            started = True
            yield {
                "event": "error",
                "data": {
                    "code": "internal",
                    "message": "服务内部错误，请稍后重试。",
                    "request_id": authorized.request_id,
                },
            }
        finally:
            release(started)

    stream = _ChatEventStream(events(), release)
    try:
        return StreamingResponse(
            stream,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )
    except Exception:
        stream.close()
        return _preflight_error(500, "服务内部错误，请稍后重试。", authorized.request_id)


@router.get("/chat/sessions")
def list_sessions(
    request: Request, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> dict[str, Any]:
    owner = _owner(request)
    rows = _sessions(request).list_visible(owner, limit)
    traces = _traces(request)
    sessions = []
    for row in rows:
        totals = traces.owned_totals(row["session_id"], str(owner))
        sessions.append(
            {
                "session_id": row["session_id"],
                "title": row["title"],
                "created_at": row["created_at"].isoformat(),
                "updated_at": row["updated_at"].isoformat(),
                **totals,
            }
        )
    return {"sessions": sessions}


@router.get("/chat/sessions/{session_id}/messages")
def session_messages(session_id: SessionIdPath, request: Request) -> dict[str, Any]:
    sessions = _sessions(request)
    try:
        authorized = sessions.authorize_read(_owner(request), session_id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="会话不存在。") from None
    except ConflictError:
        raise HTTPException(status_code=409, detail="该会话正在生成回答，请稍后再试。") from None
    checkpointer = get_checkpointer(request)
    messages = history_from_checkpointer(checkpointer, authorized.thread_id)
    try:
        sessions.require_visible(_owner(request), session_id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="会话不存在。") from None
    return {
        "session_id": session_id,
        "messages": [project_history_message(item) for item in messages],
    }


@router.get("/chat/sessions/{session_id}/usage")
def session_usage(session_id: SessionIdPath, request: Request) -> dict[str, Any]:
    try:
        _sessions(request).authorize_usage(_owner(request), session_id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="会话不存在。") from None
    except ConflictError:
        raise HTTPException(status_code=409, detail="该会话正在生成回答，请稍后再试。") from None
    return _traces(request).session_usage(session_id, str(_owner(request)))


@router.get("/chat/usage/stats")
def usage_stats(request: Request, days: Annotated[int, Query(ge=1, le=90)] = 30) -> dict[str, Any]:
    if not request.state.principal.is_admin:
        raise HTTPException(status_code=403, detail="没有权限查看全局用量。")
    return _traces(request).usage_stats(days)


@router.delete("/chat/sessions/{session_id}", status_code=204)
def delete_session(session_id: SessionIdPath, request: Request) -> Response:
    sessions = _sessions(request)
    try:
        authorized = sessions.begin_delete(_owner(request), session_id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail="会话不存在。") from None
    except ConflictError:
        raise HTTPException(status_code=409, detail="该会话正在生成回答，请稍后再试。") from None
    try:
        sessions.finish_delete(authorized, get_checkpointer(request), _traces(request))
    except Exception:
        raise HTTPException(status_code=503, detail="删除未完成，请稍后重试。") from None
    return Response(status_code=204)


@router.get("/chat/traces/{trace_id}")
def get_trace(
    trace_id: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")], request: Request
) -> dict[str, Any]:
    principal = request.state.principal
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="没有权限查看调试轨迹。")
    trace = _traces(request).get_owned(trace_id, principal.user_id_text)
    if trace is None:
        raise HTTPException(status_code=404, detail="轨迹不存在。")
    return project_trace(trace)
