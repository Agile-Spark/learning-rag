"""对话：POST /chat（公开 SSE）、本人历史、管理员本人轨迹、用量统计。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import aclosing
from functools import partial
from typing import Annotated, Any
from uuid import UUID

from anyio import CancelScope
from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.types import Receive, Scope, Send

from api.admin.deps import (
    get_agent,
    get_chat_semaphore,
    get_checkpointer,
    get_search_executor,
    get_settings,
)
from api.admin.public import project_event, project_history_message, project_trace
from rag_agent.agent.chat_sessions import ChatSessionService
from rag_agent.agent.checkpoints import ahistory_from_checkpointer
from rag_agent.identity.errors import ConflictError, NotFoundError
from rag_agent.observability.traces import TraceStore

logger = logging.getLogger(__name__)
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


class _ChatStreamingResponse(StreamingResponse):
    """主动监听断连，覆盖上游等模型和发送 SSE 帧时的取消。"""

    def __init__(
        self,
        events: AsyncGenerator[str, None],
        release: Callable[[bool], Awaitable[None]],
    ) -> None:
        super().__init__(
            events,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self._events = events
        self.release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = False

        async def send_frame(message: dict[str, Any]) -> None:
            nonlocal started
            await send(message)
            if message["type"] == "http.response.body" and message.get("body"):
                started = True

        stream = asyncio.create_task(self.stream_response(send_frame))
        disconnect = asyncio.create_task(self.listen_for_disconnect(receive))
        try:
            await asyncio.wait((stream, disconnect), return_when=asyncio.FIRST_COMPLETED)
            if stream.done():
                try:
                    stream.result()
                except OSError:
                    pass
            if disconnect.done():
                disconnect.result()
        finally:
            stream.cancel()
            disconnect.cancel()

            async def close() -> None:
                await asyncio.gather(stream, disconnect, return_exceptions=True)
                try:
                    await self._events.aclose()
                finally:
                    await self.release(started)

            cleanup = _schedule_cleanup(scope["app"].state.chat_cleanup_tasks, close())
            with CancelScope(shield=True):
                await asyncio.shield(cleanup)


def _schedule_cleanup(
    tasks: set[asyncio.Task[None]], work: Coroutine[Any, Any, None]
) -> asyncio.Task[None]:
    task = asyncio.create_task(work)
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


def _sse(event: dict[str, Any]) -> str | None:
    projected = project_event(event)
    if projected is None:
        return None
    data = json.dumps(projected["data"], ensure_ascii=False, default=str)
    return f"event: {projected['event']}\ndata: {data}\n\n"


def _preflight_error(status_code: int, detail: str, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail, "request_id": request_id},
        headers={"Cache-Control": "no-store", "X-Request-ID": request_id},
    )


@router.post("/chat", response_model=None)
async def chat(body: ChatRequest, request: Request) -> Response:
    sessions = _sessions(request)
    owner = _owner(request)
    executor = get_search_executor(request)
    sem = get_chat_semaphore(request)
    if sem.locked():
        return JSONResponse(
            status_code=429,
            content={"detail": "当前并发对话已达上限，请稍后再试。"},
            headers={"Retry-After": "1", "Cache-Control": "no-store"},
        )
    await sem.acquire()
    loop = asyncio.get_running_loop()
    begin = loop.run_in_executor(executor, sessions.begin, owner, body.question, body.session_id)
    cleanup: asyncio.Task[None] | None = None

    async def release(started: bool = False) -> None:
        nonlocal cleanup

        async def do_release() -> None:
            try:
                session = await begin
            except Exception:
                return
            else:
                try:
                    await loop.run_in_executor(
                        executor, partial(sessions.release, session, started=started)
                    )
                except Exception:
                    logger.exception("释放对话租约失败 request_id=%s", session.request_id)
            finally:
                sem.release()

        if cleanup is None:
            cleanup = _schedule_cleanup(request.app.state.chat_cleanup_tasks, do_release())
        await asyncio.shield(cleanup)

    try:
        authorized = await asyncio.shield(begin)
    except NotFoundError:
        await release()
        raise HTTPException(status_code=404, detail="会话不存在。") from None
    except ConflictError:
        await release()
        raise HTTPException(status_code=409, detail="该会话正在生成回答，请稍后再试。") from None
    except BaseException:
        await release()
        raise

    try:
        agent = await get_agent(request)
    except HTTPException as exc:
        await release()
        detail = exc.detail if isinstance(exc.detail, str) else "对话模型暂不可用，请稍后重试。"
        return _preflight_error(exc.status_code, detail, authorized.request_id)
    except Exception:
        await release()
        return _preflight_error(503, "对话服务暂不可用，请稍后重试。", authorized.request_id)
    except asyncio.CancelledError:
        await release()
        raise

    async def events() -> AsyncGenerator[str, None]:
        try:
            async with aclosing(
                agent.astream_chat(body.question, authorized, category=body.category)
            ) as stream:
                async for event in stream:
                    if event["event"] == "error":
                        event = {
                            **event,
                            "data": {**event["data"], "request_id": authorized.request_id},
                        }
                    if frame := _sse(event):
                        yield frame
        except Exception:
            frame = _sse(
                {
                    "event": "error",
                    "data": {
                        "code": "internal",
                        "message": "服务内部错误，请稍后重试。",
                        "request_id": authorized.request_id,
                    },
                }
            )
            if frame is not None:
                yield frame

    try:
        return _ChatStreamingResponse(events(), release)
    except Exception:
        await release()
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
async def session_messages(session_id: SessionIdPath, request: Request) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    executor = get_search_executor(request)
    sessions = _sessions(request)
    try:
        authorized = await loop.run_in_executor(
            executor, sessions.authorize_read, _owner(request), session_id
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="会话不存在。") from None
    except ConflictError:
        raise HTTPException(status_code=409, detail="该会话正在生成回答，请稍后再试。") from None
    checkpointer = get_checkpointer(request)
    messages = await ahistory_from_checkpointer(checkpointer, authorized.thread_id)
    try:
        await loop.run_in_executor(executor, sessions.require_visible, _owner(request), session_id)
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
async def delete_session(session_id: SessionIdPath, request: Request) -> Response:
    loop = asyncio.get_running_loop()
    executor = get_search_executor(request)
    sessions = _sessions(request)
    try:
        authorized = await loop.run_in_executor(
            executor, sessions.begin_delete, _owner(request), session_id
        )
    except NotFoundError:
        raise HTTPException(status_code=404, detail="会话不存在。") from None
    except ConflictError:
        raise HTTPException(status_code=409, detail="该会话正在生成回答，请稍后再试。") from None
    try:
        await sessions.afinish_delete(
            authorized, get_checkpointer(request), _traces(request), executor=executor
        )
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
