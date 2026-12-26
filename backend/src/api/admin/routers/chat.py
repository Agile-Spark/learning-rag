"""对话：POST /chat（公开 SSE）、本人历史、管理员本人轨迹、用量统计。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Coroutine
from contextlib import aclosing
from functools import partial
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.types import Message, Receive, Scope, Send

from api.admin.deps import (
    get_agent,
    get_chat_semaphore,
    get_checkpointer,
    get_search_executor,
    get_settings,
)
from api.admin.public import project_event, project_history_message, project_trace
from rag_agent.agent.authorized import AuthorizedChat
from rag_agent.agent.chat_sessions import ChatSessionService
from rag_agent.agent.checkpoints import ahistory_from_checkpointer
from rag_agent.agent.runtime import CANCELLED_TRACE_TIMEOUT_SECONDS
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


def _track_chat_task(request: Request, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
    tasks: set[asyncio.Task[None]] = request.app.state.chat_tasks
    task = asyncio.create_task(work)
    tasks.add(task)

    def finished(task: asyncio.Task[None]) -> None:
        tasks.discard(task)
        # 请求取消后，仍需取出后台删除可能产生的异常。
        if not task.cancelled():
            task.exception()

    task.add_done_callback(finished)
    return task


class _ChatResponse(Response):
    """在同一个 ASGI 生命周期内预检、监听断连、发送与释放会话。"""

    def __init__(self, body: ChatRequest, request: Request) -> None:
        super().__init__()
        self.body_params = body
        self.request = request

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = self.request
        if request.app.state.chat_stopping:
            await _stopping_response()(scope, receive, send)
            return
        sem = get_chat_semaphore(request)
        if sem.locked():
            response = JSONResponse(
                status_code=429,
                content={"detail": "当前并发对话已达上限，请稍后再试。"},
                headers={"Retry-After": "1", "Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return

        sessions = _sessions(request)
        lease_keeper = getattr(request.app.state, "lease_keeper", None)
        owner = _owner(request)
        executor = get_search_executor(request)
        loop = asyncio.get_running_loop()
        await sem.acquire()
        begin = loop.run_in_executor(
            executor, sessions.begin, owner, self.body_params.question, self.body_params.session_id
        )
        started = False
        release_task: asyncio.Task[bool] | None = None

        async def do_release() -> bool:
            try:
                authorized = await begin
            except Exception:
                return False
            else:
                try:
                    if lease_keeper is not None:
                        await loop.run_in_executor(
                            executor,
                            lease_keeper.unregister,
                            authorized.session_id,
                            authorized.request_id,
                        )
                except Exception:
                    logger.exception("注销对话租约失败 request_id=%s", authorized.request_id)
                try:
                    return await loop.run_in_executor(
                        executor,
                        partial(
                            sessions.release,
                            authorized,
                            started=started,
                            unregister_lease=False,
                        ),
                    )
                except Exception:
                    logger.exception("释放对话租约失败 request_id=%s", authorized.request_id)
                    return False
            finally:
                sem.release()

        async def release() -> bool:
            nonlocal release_task
            if release_task is None:
                release_task = asyncio.create_task(do_release())
            return await asyncio.shield(release_task)

        terminal_frame = b""

        async def send_frame(message: Message) -> None:
            nonlocal started, terminal_frame
            is_body = message["type"] == "http.response.body"
            if is_body:
                payload = message.get("body", b"")
                if started and payload.startswith((b"event: done\n", b"event: error\n")):
                    # 客户端可在终止事件后立即续问。等迭代器退出和 CAS 释放后再发送。
                    terminal_frame = payload
                    return
                if not message.get("more_body"):
                    released = await release()
                    if terminal_frame.startswith(b"event: done\n") and not released:
                        frame = _sse(
                            {
                                "event": "error",
                                "data": {
                                    "code": "internal",
                                    "message": "服务内部错误，请稍后重试。",
                                    "request_id": begin.result().request_id,
                                },
                            }
                        )
                        terminal_frame = (frame or "").encode()
                    if terminal_frame:
                        message = {**message, "body": terminal_frame}
            if disconnect.done():
                raise OSError("client disconnected")
            await send(message)
            if is_body and message.get("body") and not started:
                # Uvicorn 可能丢弃断连期间的 send 并正常返回。
                if disconnect.done():
                    raise OSError("client disconnected")
                started = True

        closing_stream = False

        async def serve() -> None:
            nonlocal closing_stream
            try:
                authorized = await asyncio.shield(begin)
            except NotFoundError:
                await release()
                raise HTTPException(status_code=404, detail="会话不存在。") from None
            except ConflictError:
                await release()
                raise HTTPException(
                    status_code=409, detail="该会话正在生成回答，请稍后再试。"
                ) from None

            response = await _prepare_chat(request, self.body_params, authorized)
            if isinstance(response, JSONResponse):
                await release()
                await response(scope, receive, send)
                return
            async with aclosing(response.body_iterator):
                try:
                    await response.stream_response(send_frame)
                except OSError:
                    # ASGI send 可能先于 receive 报告断连。
                    disconnect.cancel()
                finally:
                    closing_stream = True

        async def listen() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass

        disconnect = asyncio.create_task(listen())
        stream = asyncio.create_task(serve())

        def consume_stream_result(task: asyncio.Task[None]) -> None:
            if not task.cancelled():
                task.exception()

        stream.add_done_callback(consume_stream_result)

        async def finish() -> None:
            try:
                await asyncio.wait((stream, disconnect), return_when=asyncio.FIRST_COMPLETED)
                if stream.done():
                    stream.result()
                if not disconnect.cancelled() and disconnect.done():
                    disconnect.result()
            finally:
                if not closing_stream:
                    stream.cancel()
                disconnect.cancel()
                # wait() 在超时后不等待被取消的图任务再次完成取消。
                done, _ = await asyncio.wait({stream}, timeout=CANCELLED_TRACE_TIMEOUT_SECONDS)
                if not done:
                    logger.warning("断连清理超时 session_id=%s", self.body_params.session_id)
                    stream.cancel()
                await release()

        # 在事件循环让出执行权前登记整个生命周期，停机时也能等到尚未开始的释放。
        task = _track_chat_task(request, finish())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            disconnect.cancel()
            await asyncio.shield(task)
            raise


def _stopping_response() -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "服务正在关闭，请稍后重试。"})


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
    return _ChatResponse(body, request)


async def _prepare_chat(
    request: Request, body: ChatRequest, authorized: AuthorizedChat
) -> StreamingResponse | JSONResponse:
    try:
        agent = await get_agent(request)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "对话模型暂不可用，请稍后重试。"
        return _preflight_error(exc.status_code, detail, authorized.request_id)
    except Exception:
        return _preflight_error(503, "对话服务暂不可用，请稍后重试。", authorized.request_id)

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
        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    except Exception:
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
    if request.app.state.chat_stopping:
        return _stopping_response()
    loop = asyncio.get_running_loop()
    executor = get_search_executor(request)
    sessions = _sessions(request)
    checkpointer = get_checkpointer(request)
    traces = _traces(request)
    owner = _owner(request)

    async def delete() -> None:
        try:
            authorized = await loop.run_in_executor(
                executor, sessions.begin_delete, owner, session_id
            )
        except NotFoundError:
            raise HTTPException(status_code=404, detail="会话不存在。") from None
        except ConflictError:
            raise HTTPException(
                status_code=409, detail="该会话正在生成回答，请稍后再试。"
            ) from None
        try:
            await sessions.afinish_delete(authorized, checkpointer, traces, executor=executor)
        except Exception:
            raise HTTPException(status_code=503, detail="删除未完成，请稍后重试。") from None

    task = _track_chat_task(request, delete())
    await asyncio.shield(task)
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
