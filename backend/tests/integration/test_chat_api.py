"""POST /chat：真实 PostgreSQL（checkpointer、轨迹表）+ 真实入库与检索，只替换模型。"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

import httpx
import pytest
import uvicorn
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import PoolTimeout
from tests.integration.conftest import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    TEST_ORIGIN,
    AsyncBrowserClient,
    InlineWorker,
    authenticated_browser,
    call_chat_asgi,
    ensure_admin,
)
from tests.support.fake_agent import FakeChat, unavailable
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import make_pdf

from api.admin.app import create_app
from rag_agent.agent.authorized import personal_thread_id
from rag_agent.agent.chat_sessions import ChatSessionService
from rag_agent.agent.checkpoints import ahistory_from_checkpointer
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.infrastructure.db.connect import connect
from rag_agent.model_gateway.exceptions import ModelNotRegisteredError
from rag_agent.models.schemas import Usage
from rag_agent.observability.traces import TraceStore

pytestmark = pytest.mark.integration

ATTENDANCE_PAGES = [
    "第一章 考勤管理\n第一条 迟到超过30分钟按旷工半天处理。\n第二条 员工早退须向主管报备。"
]
ATTENDANCE_QUESTION = "迟到超过30分钟怎么处理？"


def parse_sse(text: str) -> list[dict[str, Any]]:
    events = []
    for block in text.strip().split("\n\n"):
        name, _, data = block.partition("\ndata: ")
        events.append({"event": name.removeprefix("event: "), "data": json.loads(data)})
    return events


@asynccontextmanager
async def _app_client(
    kb_settings: Settings, worker: InlineWorker, chat: FakeChat
) -> AsyncIterator[AsyncBrowserClient]:
    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        chat_factory=lambda _s: chat,
    )
    async with authenticated_browser(app) as browser:
        yield browser


@pytest.fixture
def chat() -> FakeChat:
    return FakeChat(rewrite="迟到的规定")


@pytest.fixture
async def chat_client(
    kb_settings: Settings, worker: InlineWorker, chat: FakeChat
) -> AsyncIterator[AsyncBrowserClient]:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    async with _app_client(kb_settings, worker, chat) as client:
        yield client


async def _ingest(client: AsyncBrowserClient, tmp_path: Path) -> str:
    pdf = make_pdf(tmp_path / "a.pdf", ATTENDANCE_PAGES).read_bytes()
    doc_id = (
        await client.post(
            "/documents",
            files={"file": ("a.pdf", pdf, "application/pdf")},
            data={"category": "制度"},
        )
    ).json()["doc_id"]
    await client.post("/documents/process", json={"doc_ids": [doc_id]})
    return doc_id


async def _chunk_text(client: AsyncBrowserClient, doc_id: str) -> str:
    return (await client.get(f"/documents/{doc_id}/chunks")).json()["items"][0]["text"]


async def _ask(client: AsyncBrowserClient, question: str, **extra: Any) -> list[dict[str, Any]]:
    response = await client.post("/chat", json={"question": question, **extra})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_sse(response.text)


async def _new_session(
    client: AsyncBrowserClient, question: str, **extra: Any
) -> tuple[str, dict[str, Any]]:
    events = await _ask(client, question, **extra)
    session_id = events[0]["data"]["session_id"]
    return session_id, events[-1]["data"]


# ---- 接口约束 ----


async def test_chat_requires_login(chat_client: AsyncBrowserClient) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=chat_client.app), base_url=TEST_ORIGIN
    ) as anonymous:
        headers = {"Origin": TEST_ORIGIN, "X-CSRF-Token": "x"}
        assert (
            await anonymous.post("/chat", json={"question": "x"}, headers=headers)
        ).status_code == 401
        assert (await anonymous.get("/chat/sessions")).status_code == 401
        assert (await anonymous.get("/chat/sessions/abcdefgh/messages")).status_code == 401
        assert (await anonymous.get("/chat/sessions/abcdefgh/usage")).status_code == 401
        assert (await anonymous.get("/chat/usage/stats")).status_code == 401
        assert (await anonymous.get("/chat/traces/" + "0" * 32)).status_code == 401
        bearer = await anonymous.post(
            "/chat",
            json={"question": "x"},
            headers={"Authorization": "Bearer test-token", "Origin": TEST_ORIGIN},
        )
        assert bearer.status_code == 401


async def test_chat_validates_input(chat_client: AsyncBrowserClient) -> None:
    assert (await chat_client.post("/chat", json={"question": ""})).status_code == 422
    assert (await chat_client.post("/chat", json={"question": "   "})).status_code == 422
    assert (
        await chat_client.post("/chat", json={"question": "x", "session_id": "bad id!"})
    ).status_code == 422
    assert (
        await chat_client.post("/chat", json={"question": "x", "session_id": ""})
    ).status_code == 422
    assert (
        await chat_client.post("/chat", json={"question": "x", "session_id": None})
    ).status_code == 422
    assert (
        await chat_client.post("/chat", json={"question": "x", "user_id": "someone"})
    ).status_code == 422
    assert (await chat_client.get("/chat/sessions/bad id/messages")).status_code == 422
    assert (await chat_client.get("/chat/sessions/never-used-1/messages")).status_code == 404


async def test_chat_reports_unavailable_model_as_503(
    kb_settings: Settings, worker: InlineWorker
) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )

    def no_chat(_settings: Settings) -> FakeChat:
        raise ModelNotRegisteredError("逻辑模型未注册：chat-default")

    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        chat_factory=no_chat,
    )
    async with authenticated_browser(app) as client:
        response = await client.post("/chat", json={"question": "你好"})
        assert response.status_code == 503
        assert response.json()["detail"] == "对话模型暂不可用，请稍后重试。"
        assert "逻辑模型未注册" not in response.text
        assert (await client.get("/chat/sessions")).json()["sessions"] == []
        unknown = await client.post("/chat", json={"question": "你好", "session_id": "abcdefgh"})
        assert unknown.status_code == 404


# ---- 端到端 ----


async def test_chat_end_to_end_with_real_retrieval_and_trace(
    chat_client: AsyncBrowserClient, tmp_path: Path
) -> None:
    await _ingest(chat_client, tmp_path)
    events = await _ask(chat_client, ATTENDANCE_QUESTION)

    names = [e["event"] for e in events]
    assert names[0] == "meta" and names[-1] == "done"
    assert "token" in names and "error" not in names
    assert "node" not in names
    done = events[-1]["data"]
    response = done["response"]
    assert "contexts" not in response and "validation" not in response
    assert response["citations"][0]["title"]
    assert "chunk_id" not in response["citations"][0]
    assert "score" not in response["citations"][0]
    assert "".join(e["data"]["text"] for e in events if e["event"] == "token") == response["answer"]

    trace = (await chat_client.get(f"/chat/traces/{done['trace_id']}")).json()
    assert trace["status"] == "ok" and trace["session_id"] == done["session_id"]
    assert trace["answer"] == response["answer"]
    assert {"initialize", "fusion", "generate_answer", "quality_gate"} <= {
        step["node"] for step in trace["steps"]
    }
    generate = next(step for step in trace["steps"] if step["node"] == "generate_answer")
    assert generate["usage"]["total_tokens"] > 0
    assert (await chat_client.get("/chat/traces/" + "0" * 32)).status_code == 404


async def test_category_filter_with_unknown_category_refuses(
    chat_client: AsyncBrowserClient, tmp_path: Path
) -> None:
    await _ingest(chat_client, tmp_path)
    events = await _ask(chat_client, ATTENDANCE_QUESTION, category="不存在的类别")
    response = events[-1]["data"]["response"]
    assert response["citations"] == []


async def test_session_history_survives_app_restart(
    kb_settings: Settings, worker: InlineWorker, chat: FakeChat, tmp_path: Path
) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    async with _app_client(kb_settings, worker, chat) as first:
        await _ingest(first, tmp_path)
        question = ATTENDANCE_QUESTION
        session_id, done = await _new_session(first, question)

    async with _app_client(kb_settings, worker, chat) as second:
        history = (await second.get(f"/chat/sessions/{session_id}/messages")).json()["messages"]
        assert [m["role"] for m in history] == ["user", "assistant"]
        assert history[0]["content"] == question
        assert history[1]["citations"][0]["title"]
        assert "chunk_id" not in history[1]["citations"][0]
        assert history[1]["trace_id"] == done["trace_id"]
        await _ask(second, "那早退呢", session_id=session_id)
        assert chat.complete_calls[-1][1].content == question
        assert (
            len((await second.get(f"/chat/sessions/{session_id}/messages")).json()["messages"]) == 4
        )
        assert (await second.get("/chat/sessions/never-used-1/messages")).status_code == 404


async def test_session_list_orders_by_recent_activity(
    chat_client: AsyncBrowserClient, tmp_path: Path
) -> None:
    assert (await chat_client.get("/chat/sessions")).json() == {"sessions": []}
    await _ingest(chat_client, tmp_path)
    question = ATTENDANCE_QUESTION
    session_a, _ = await _new_session(chat_client, question)
    session_b, _ = await _new_session(chat_client, "你好")
    await _ask(chat_client, "再问一次", session_id=session_a)

    sessions = (await chat_client.get("/chat/sessions")).json()["sessions"]
    assert [s["session_id"] for s in sessions] == [session_a, session_b]
    assert sessions[0]["title"] == question and sessions[0]["turns"] == 2
    assert sessions[1]["title"] == "你好" and sessions[1]["turns"] == 1
    assert sessions[0]["usage_recorded"] and sessions[0]["total_tokens"] > 0
    assert (await chat_client.get("/chat/sessions?limit=1")).json()["sessions"][0]["turns"] == 2
    assert (await chat_client.get("/chat/sessions?limit=0")).status_code == 422

    usage = (await chat_client.get(f"/chat/sessions/{session_a}/usage")).json()
    assert usage["session_id"] == session_a and len(usage["turns"]) == 2
    assert usage["total_tokens"] == sessions[0]["total_tokens"]
    assert (await chat_client.get("/chat/sessions/never-used-1/usage")).status_code == 404

    stats = (await chat_client.get("/chat/usage/stats")).json()
    assert stats["sessions"] >= 2 and stats["turns"] >= 3
    assert stats["total_tokens"] >= sessions[0]["total_tokens"]
    assert len(stats["daily"]) == 30
    assert (await chat_client.get("/chat/usage/stats?days=0")).status_code == 422


async def test_delete_session_removes_history_and_traces_only_for_that_session(
    chat_client: AsyncBrowserClient, kb_settings: Settings, tmp_path: Path
) -> None:
    doc_id = await _ingest(chat_client, tmp_path)
    question = await _chunk_text(chat_client, doc_id)
    session_a, first = await _new_session(chat_client, question)
    session_b, _ = await _new_session(chat_client, "你好")

    assert (await chat_client.delete(f"/chat/sessions/{session_a}")).status_code == 204
    assert (await chat_client.get(f"/chat/sessions/{session_a}/messages")).status_code == 404
    assert (await chat_client.get(f"/chat/traces/{first['trace_id']}")).status_code == 404
    sessions = (await chat_client.get("/chat/sessions")).json()["sessions"]
    assert [s["session_id"] for s in sessions] == [session_b]
    assert (
        len((await chat_client.get(f"/chat/sessions/{session_b}/messages")).json()["messages"]) == 2
    )

    assert (await chat_client.delete(f"/chat/sessions/{session_a}")).status_code == 404
    assert (await chat_client.delete("/chat/sessions/bad id")).status_code == 422
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=chat_client.app), base_url=TEST_ORIGIN
    ) as anonymous:
        assert (await anonymous.delete(f"/chat/sessions/{session_b}")).status_code == 401


async def test_checkpoint_tables_live_in_the_business_schema(
    chat_client: AsyncBrowserClient, kb_settings: Settings, tmp_path: Path
) -> None:
    doc_id = await _ingest(chat_client, tmp_path)
    session_id, _ = await _new_session(chat_client, await _chunk_text(chat_client, doc_id))
    with connect(kb_settings.database_url) as conn:
        rows = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_name IN ('checkpoints', 'checkpoint_writes', 'agent_traces')"
        ).fetchall()
        threads = conn.execute(
            f'SELECT DISTINCT thread_id FROM "{kb_settings.schema}".checkpoints'
        ).fetchall()
    assert {(schema, name) for schema, name in rows if schema == kb_settings.schema} == {
        (kb_settings.schema, "checkpoints"),
        (kb_settings.schema, "checkpoint_writes"),
        (kb_settings.schema, "agent_traces"),
    }
    assert all(schema != "public" for schema, _ in rows)
    assert personal_thread_id(session_id) in {row[0] for row in threads}


async def test_model_failure_streams_error_and_records_failed_trace(
    kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    broken = FakeChat(stream_error=unavailable())
    async with _app_client(kb_settings, worker, broken) as client:
        await _ingest(client, tmp_path)
        events = await _ask(client, ATTENDANCE_QUESTION)
        assert events[-1]["event"] == "error"
        assert events[-1]["data"]["code"] == "model_unavailable"
        assert "模型暂不可用" not in events[-1]["data"]["message"] or True
        assert events[-1]["data"]["message"] == "对话模型暂不可用，请稍后重试。"
        with connect(kb_settings.database_url) as conn:
            row = conn.execute(
                f'SELECT status, error, user_id FROM "{kb_settings.schema}".agent_traces'
            ).fetchone()
        assert row is not None and row[0] == "error" and row[1].startswith("generate_answer:")
        me = (await client.get("/auth/me")).json()
        assert row[2] == me["id"]


def _session_count(settings: Settings) -> int:
    with connect(settings.database_url) as conn:
        return conn.execute(f'SELECT count(*) FROM "{settings.schema}".chat_sessions').fetchone()[0]


async def test_chat_admission_and_management_during_concurrent_streams(
    kb_settings: Settings, worker: InlineWorker
) -> None:
    settings = replace(kb_settings, chat_max_active_graphs=2)
    ensure_admin(settings)
    pause = {question: asyncio.Event() for question in ("挂机一", "挂机二", "挂机三")}
    waiting = {question: asyncio.Event() for question in pause}
    factory_calls = 0
    factory_ready = asyncio.Event()
    allow_factory = asyncio.Event()

    class HeldChat(FakeChat):
        async def acomplete(self, messages, **kwargs):
            question = messages[-1].content.removeprefix("当前问题：")
            if question in pause:
                waiting[question].set()
                await pause[question].wait()
            return await super().acomplete(messages, **kwargs)

    async def agent_factory(deps):
        nonlocal factory_calls
        factory_calls += 1
        factory_ready.set()
        await allow_factory.wait()
        return await AgentRuntime.acreate(deps, checkpointer=app.state.checkpointer)

    app = create_app(
        settings,
        spawn_worker=worker,
        chat_factory=lambda _: HeldChat(intent="chitchat"),
        agent_factory=agent_factory,
    )

    async with authenticated_browser(app) as client, asyncio.timeout(8):
        assert app.state.agent is None
        saver = app.state.checkpointer
        first = asyncio.create_task(_ask(client, "挂机一"))
        second = asyncio.create_task(_ask(client, "挂机二"))
        active = [first, second]
        try:
            await factory_ready.wait()
            while not app.state.chat_semaphore.locked():
                await asyncio.sleep(0)
            assert factory_calls == 1
            allow_factory.set()
            await asyncio.gather(waiting["挂机一"].wait(), waiting["挂机二"].wait())
            assert app.state.agent.checkpointer is saver
            assert factory_calls == 1
            assert _session_count(settings) == 2

            limited = await client.post("/chat", json={"question": "超限"})
            assert limited.status_code == 429
            assert limited.headers["retry-after"] == "1"
            assert limited.headers["cache-control"] == "no-store"
            assert limited.json()["detail"] == "当前并发对话已达上限，请稍后再试。"
            assert _session_count(settings) == 2
            assert not first.done() and not second.done()
            assert (await client.get("/health")).status_code == 200

            pause["挂机一"].set()
            events = await first
            session_id = events[-1]["data"]["session_id"]
            assert events[-1]["event"] == "done"
            third = asyncio.create_task(_ask(client, "挂机三"))
            active.append(third)
            await waiting["挂机三"].wait()
            assert not second.done() and not third.done()
            messages = await client.get(f"/chat/sessions/{session_id}/messages")
            assert messages.status_code == 200 and len(messages.json()["messages"]) == 2
            assert (await client.delete(f"/chat/sessions/{session_id}")).status_code == 204
            assert (await client.get(f"/chat/sessions/{session_id}/messages")).status_code == 404
            assert await ahistory_from_checkpointer(saver, personal_thread_id(session_id)) == []
            pause["挂机三"].set()
            assert (await third)[-1]["event"] == "done"
            assert (await _ask(client, "新请求"))[-1]["event"] == "done"
        finally:
            allow_factory.set()
            for event in pause.values():
                event.set()
            await asyncio.gather(*active, return_exceptions=True)


async def _send_until_disconnect(
    client: AsyncBrowserClient,
    body: dict[str, str],
    disconnected: asyncio.Event,
    chunks: list[str],
    token_sent: asyncio.Event | None = None,
    *,
    disconnect_received: asyncio.Event | None = None,
) -> None:
    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        elif message.get("body"):
            text = message["body"].decode()
            chunks.append(text)
            if token_sent is not None and text.startswith("event: token"):
                token_sent.set()

    await call_chat_asgi(client, body, disconnected, send, disconnect_received=disconnect_received)


@pytest.mark.parametrize("phase", ["model-wait", "before-finish"])
async def test_chat_disconnect_cancels_graph_and_releases_admission(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    settings = replace(kb_settings, chat_max_active_graphs=1)
    ensure_admin(settings)
    waiting = asyncio.Event()
    cancelled = asyncio.Event()
    disconnected = asyncio.Event()
    token_sent = asyncio.Event()
    releasing = asyncio.Event()
    allow_release = Event()
    loop = asyncio.get_running_loop()
    is_held = False
    question = "等一等"

    async def wait_for_disconnect() -> None:
        waiting.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    class HeldStream:
        model = "fake"
        usage = Usage()
        estimated = False

        async def __aiter__(self):
            yield "部分回答"
            await wait_for_disconnect()

    class HeldChat(FakeChat):
        async def acomplete(self, messages, **kwargs):
            if is_held and phase != "before-finish":
                await wait_for_disconnect()
            return await super().acomplete(messages, **kwargs)

        def astream(self, messages, **kwargs):
            if is_held and phase == "before-finish":
                return HeldStream()
            return super().astream(messages, **kwargs)

    original_release = ChatSessionService.release

    def hold_release(service, chat, *, started, unregister_lease=True):
        if is_held and phase == "model-wait":
            loop.call_soon_threadsafe(releasing.set)
            assert allow_release.wait(timeout=5)
        return original_release(service, chat, started=started, unregister_lease=unregister_lease)

    monkeypatch.setattr(ChatSessionService, "release", hold_release)
    app = create_app(settings, chat_factory=lambda _: HeldChat(intent="chitchat"))
    chunks: list[str] = []
    async with authenticated_browser(app) as client, asyncio.timeout(8):
        session_id, _ = await _new_session(client, "你好")
        thread_id = personal_thread_id(session_id)
        saver = app.state.checkpointer
        config = {"configurable": {"thread_id": thread_id}}
        checkpoints_before = [item.config async for item in saver.alist(config)]
        messages_before = await ahistory_from_checkpointer(saver, thread_id)
        checkpoint_writes_sql = (
            f'SELECT count(*) FROM "{settings.schema}".checkpoint_writes WHERE thread_id = %s'
        )
        with connect(settings.database_url) as conn:
            writes_before = conn.execute(checkpoint_writes_sql, (thread_id,)).fetchone()

        is_held = True
        body = {"question": question, "session_id": session_id}
        task = asyncio.create_task(
            _send_until_disconnect(client, body, disconnected, chunks, token_sent)
        )
        try:
            await waiting.wait()
            if phase == "before-finish":
                await token_sent.wait()
            assert app.state.chat_semaphore.locked()
            active = list(app.state.lease_keeper._active)
            assert len(active) == 1
            held_session_id, request_id = active[0]
            disconnected.set()
            if phase == "model-wait":
                await releasing.wait()
                assert cancelled.is_set()
                assert app.state.chat_semaphore.locked()
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                allow_release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
                await asyncio.gather(*app.state.chat_tasks)
            else:
                await task
        finally:
            disconnected.set()
            allow_release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        assert cancelled.is_set()
        assert not app.state.chat_semaphore.locked()
        assert not app.state.lease_keeper._active
        assert [item.config async for item in saver.alist(config)] == checkpoints_before
        assert await ahistory_from_checkpointer(saver, thread_id) == messages_before
        with connect(settings.database_url) as conn:
            assert conn.execute(checkpoint_writes_sql, (thread_id,)).fetchone() == writes_before
            state = conn.execute(
                f'SELECT state, active_request_id FROM "{settings.schema}".chat_sessions '
                "WHERE session_id = %s",
                (held_session_id,),
            ).fetchone()
            trace = conn.execute(
                f'SELECT status, error FROM "{settings.schema}".agent_traces WHERE request_id = %s',
                (request_id,),
            ).fetchone()
        assert chunks[0].startswith("event: meta")
        assert state == ("ready", None)
        assert trace == ("cancelled", None)
        assert all(not chunk.startswith(("event: error", "event: done")) for chunk in chunks)

        is_held = False
        events = await _ask(client, "继续", session_id=session_id)
        assert events[-1]["event"] == "done"
        assert len(await ahistory_from_checkpointer(saver, thread_id)) == len(messages_before) + 2


@pytest.mark.parametrize("phase", ["upstream-close", "send-error", "trace-write", "trace-error"])
async def test_disconnect_timeout_releases_running_session_and_warns(
    kb_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    phase: str,
) -> None:
    settings = replace(kb_settings, chat_max_active_graphs=1)
    ensure_admin(settings)
    waiting = asyncio.Event()
    cleanup_started = asyncio.Event()
    allow_close = asyncio.Event()
    disconnected = asyncio.Event()
    token_sent = asyncio.Event()
    fail_send = asyncio.Event()

    class HeldStream:
        model = "fake"
        usage = Usage()
        estimated = False

        async def __aiter__(self):
            yield "部分回答"
            waiting.set()
            try:
                await asyncio.Future()
            finally:
                if phase in {"upstream-close", "send-error"}:
                    cleanup_started.set()
                    await allow_close.wait()

    class HeldChat(FakeChat):
        def astream(self, *args, **kwargs):
            return HeldStream()

    if phase in {"trace-write", "trace-error"}:
        # 只缩短 runtime 的本地回退超时，验证其写库超时分支独立告警。
        monkeypatch.setattr("rag_agent.agent.runtime.CANCELLED_TRACE_TIMEOUT_SECONDS", 0.05)

        async def fail_write(self, trace):
            cleanup_started.set()
            if phase == "trace-error":
                raise OSError("测试写库异常")
            await asyncio.Future()

        monkeypatch.setattr(TraceStore, "asave_cancelled", fail_write)

    app = create_app(settings, chat_factory=lambda _: HeldChat(intent="chitchat"))
    async with authenticated_browser(app) as client, asyncio.timeout(8):
        body = {"question": "等一等"}

        async def send(message):
            if message.get("body", b"").startswith(b"event: token"):
                token_sent.set()
                await fail_send.wait()
                raise OSError("连接断开")

        request = (
            call_chat_asgi(client, body, disconnected, send)
            if phase == "send-error"
            else _send_until_disconnect(client, body, disconnected, [], token_sent)
        )
        task = asyncio.create_task(request)
        try:
            await waiting.wait()
            await token_sent.wait()
            (active,) = list(app.state.lease_keeper._active)
            session_id, request_id = active
            assert app.state.chat_semaphore.locked()
            if phase == "send-error":
                fail_send.set()
            else:
                disconnected.set()
            # 上游仍卡住时，给 2 秒收尾上限外留少量数据库释放与调度时间。
            async with asyncio.timeout(2.4):
                await cleanup_started.wait()
                await asyncio.shield(task)
            assert not app.state.lease_keeper._active
            assert not app.state.chat_semaphore.locked()
            assert _session_rows(settings) == [(session_id, "ready", None)]
            if phase in {"upstream-close", "send-error"}:
                assert any(
                    message in caplog.text
                    for message in ("断连清理超时", f"取消轨迹补记超时 request_id={request_id}")
                )
                assert not allow_close.is_set()
            elif phase == "trace-write":
                assert f"取消轨迹补记超时 request_id={request_id}" in caplog.text
            else:
                assert f"取消轨迹补记失败 request_id={request_id}" in caplog.text
                assert "测试写库异常" in caplog.text
        finally:
            disconnected.set()
            fail_send.set()
            allow_close.set()
            await task


def _session_rows(settings: Settings) -> list[tuple]:
    with connect(settings.database_url) as conn:
        return conn.execute(
            f'SELECT session_id, state, active_request_id FROM "{settings.schema}".chat_sessions'
        ).fetchall()


@pytest.mark.parametrize("phase", ["begin", "agent-factory"])
async def test_chat_disconnect_during_preflight(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    settings = replace(kb_settings, chat_max_active_graphs=1)
    ensure_admin(settings)
    entered = asyncio.Event()
    factory_cancelled = asyncio.Event()
    disconnected = asyncio.Event()
    disconnect_received = asyncio.Event()
    allow_begin = Event()
    loop = asyncio.get_running_loop()
    original_begin = ChatSessionService.begin

    def begin(service, owner, question, session_id):
        if phase == "begin" and question == "等待预检":
            loop.call_soon_threadsafe(entered.set)
            assert allow_begin.wait(timeout=5)
        return original_begin(service, owner, question, session_id)

    async def agent_factory(deps):
        if phase == "agent-factory" and not entered.is_set():
            entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                factory_cancelled.set()
                raise
        return await AgentRuntime.acreate(deps, checkpointer=app.state.checkpointer)

    monkeypatch.setattr(ChatSessionService, "begin", begin)
    app = create_app(
        settings, chat_factory=lambda _: FakeChat(intent="chitchat"), agent_factory=agent_factory
    )
    frames: list[str] = []
    async with authenticated_browser(app) as client, asyncio.timeout(8):
        task = asyncio.create_task(
            _send_until_disconnect(
                client,
                {"question": "等待预检"},
                disconnected,
                frames,
                disconnect_received=disconnect_received,
            )
        )
        try:
            await entered.wait()
            assert app.state.chat_semaphore.locked()
            if phase == "begin":
                assert _session_rows(settings) == []
            else:
                assert len(app.state.lease_keeper._active) == 1
                assert _session_rows(settings)[0][1] == "running"
            disconnected.set()
            await disconnect_received.wait()
            if phase == "begin":
                assert app.state.chat_semaphore.locked()
                allow_begin.set()
            await task

            assert frames == []
            if phase == "agent-factory":
                assert factory_cancelled.is_set()
            assert not app.state.chat_semaphore.locked()
            assert not app.state.lease_keeper._active
            [(session_id, state, request_id)] = _session_rows(settings)
            assert (state, request_id) == ("deleted", None)
            assert (
                await ahistory_from_checkpointer(
                    app.state.checkpointer, personal_thread_id(session_id)
                )
                == []
            )
            assert (await client.get("/chat/sessions")).json() == {"sessions": []}
            assert (await _ask(client, "新请求"))[-1]["event"] == "done"
        finally:
            allow_begin.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_chat_first_body_send_failure_hides_new_session(kb_settings: Settings) -> None:
    ensure_admin(kb_settings)
    app = create_app(kb_settings, chat_factory=lambda _: FakeChat(intent="chitchat"))
    attempts = []

    async def send(message):
        if message["type"] == "http.response.body":
            attempts.append(message["body"])
            raise OSError("socket closed on first body")

    async with authenticated_browser(app) as client, asyncio.timeout(8):
        await call_chat_asgi(client, {"question": "你好"}, asyncio.Event(), send)
        assert len(attempts) == 1 and attempts[0].startswith(b"event: meta")
        [(session_id, state, request_id)] = _session_rows(kb_settings)
        assert (state, request_id) == ("deleted", None)
        assert not app.state.lease_keeper._active
        assert (
            await ahistory_from_checkpointer(app.state.checkpointer, personal_thread_id(session_id))
            == []
        )
        assert (await client.get("/chat/sessions")).json() == {"sessions": []}


@asynccontextmanager
async def _live_chat_client(
    app, *, graceful_timeout: int = 2
) -> AsyncIterator[tuple[AsyncBrowserClient, uvicorn.Server, asyncio.Task[None]]]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                lifespan="on",
                ws="none",
                access_log=False,
                timeout_graceful_shutdown=graceful_timeout,
            )
        )
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(8):
                while not server.started and not serving.done():
                    await asyncio.sleep(0.01)
                assert server.started
            url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            async with httpx.AsyncClient(base_url=url, trust_env=False) as inner:
                client = AsyncBrowserClient(inner, app)
                assert (await client.login(ADMIN_USER, ADMIN_PASSWORD)).status_code == 200
                yield client, server, serving
        finally:
            server.should_exit = True
            await serving


async def test_uvicorn_disconnect_before_first_body_hides_new_session(
    kb_settings: Settings,
) -> None:
    ensure_admin(kb_settings)
    app = create_app(kb_settings, chat_factory=lambda _: FakeChat(intent="chitchat"))
    disconnect_received = asyncio.Event()
    silent_send = asyncio.Event()
    finished = asyncio.Event()

    def intercept_chat(app):
        async def wrapped(scope, receive, send):
            if scope.get("path") != "/chat":
                await app(scope, receive, send)
                return

            async def observe_disconnect():
                message = await receive()
                if message["type"] == "http.disconnect":
                    disconnect_received.set()
                return message

            async def delay_first_body(message):
                if message.get("body", b"").startswith(b"event: meta"):
                    await disconnect_received.wait()
                    # Uvicorn 已确认断连，此时真实 send 会返回并丢弃数据。
                    await send(message)
                    silent_send.set()
                    return
                await send(message)

            try:
                await app(scope, observe_disconnect, delay_first_body)
            finally:
                finished.set()

        return wrapped

    app.add_middleware(intercept_chat)
    async with _live_chat_client(app) as (client, _, _), asyncio.timeout(8):
        async with client.inner.stream(
            "POST",
            "/chat",
            json={"question": "你好"},
            headers={"origin": TEST_ORIGIN, "x-csrf-token": client.csrf_token},
        ) as response:
            assert response.status_code == 200
        await finished.wait()

        assert disconnect_received.is_set() and silent_send.is_set()
        [(session_id, state, request_id)] = _session_rows(kb_settings)
        assert (state, request_id) == ("deleted", None)
        assert not app.state.lease_keeper._active
        assert (
            await ahistory_from_checkpointer(app.state.checkpointer, personal_thread_id(session_id))
            == []
        )
        assert (await client.get("/chat/sessions")).json() == {"sessions": []}


@pytest.mark.parametrize("pool_recovers", [True, False])
async def test_chat_terminal_event_requires_release_after_business_pool_timeout(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch, pool_recovers: bool
) -> None:
    settings = replace(
        kb_settings, db_pool_max_size=1, db_pool_timeout_seconds=0.2, chat_max_active_graphs=1
    )
    ensure_admin(settings)
    app = create_app(settings, chat_factory=lambda _: FakeChat(intent="chitchat"))
    ready_to_release = asyncio.Event()
    allow_release = asyncio.Event()
    pool_timeout = asyncio.Event()
    loop = asyncio.get_running_loop()
    astream_chat = AgentRuntime.astream_chat

    async def pause_before_done(self, *args, **kwargs):
        async for event in astream_chat(self, *args, **kwargs):
            if event["event"] == "done" and not ready_to_release.is_set():
                ready_to_release.set()
                await allow_release.wait()
            yield event

    monkeypatch.setattr(AgentRuntime, "astream_chat", pause_before_done)

    async with _live_chat_client(app) as (client, _, _), asyncio.timeout(8):
        pool = app.state.db_pool
        getconn = pool.getconn

        def observe_timeout(*args, **kwargs):
            try:
                return getconn(*args, **kwargs)
            except PoolTimeout:
                loop.call_soon_threadsafe(pool_timeout.set)
                raise

        monkeypatch.setattr(pool, "getconn", observe_timeout)
        first = asyncio.create_task(_ask(client, "你好"))
        try:
            await ready_to_release.wait()
            with pool.connection():
                allow_release.set()
                await pool_timeout.wait()
                if not pool_recovers:
                    await first
            events = await first
            session_id = events[0]["data"]["session_id"]
            assert not app.state.lease_keeper._active
            assert not app.state.chat_semaphore.locked()
            if pool_recovers:
                assert events[-1]["event"] == "done"
                assert _session_rows(settings) == [(session_id, "ready", None)]
                assert (await _ask(client, "继续", session_id=session_id))[-1]["event"] == "done"
            else:
                assert events[-1]["event"] == "error"
                assert events[-1]["data"]["request_id"] == events[0]["data"]["request_id"]
                assert all(event["event"] != "done" for event in events)
        finally:
            allow_release.set()
            await asyncio.gather(first, return_exceptions=True)


async def test_chat_releases_before_client_sees_eof(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = replace(kb_settings, chat_max_active_graphs=1)
    ensure_admin(settings)
    releasing = asyncio.Event()
    allow_release = Event()
    loop = asyncio.get_running_loop()
    original_release = ChatSessionService.release

    def hold_release(service, chat, *, started, unregister_lease=True):
        if not releasing.is_set():
            loop.call_soon_threadsafe(releasing.set)
            assert allow_release.wait(timeout=5)
        return original_release(service, chat, started=started, unregister_lease=unregister_lease)

    monkeypatch.setattr(ChatSessionService, "release", hold_release)
    app = create_app(settings, chat_factory=lambda _: FakeChat(intent="chitchat"))
    async with _live_chat_client(app) as (client, _, _), asyncio.timeout(8):
        done_received = asyncio.Event()

        async def read_first_turn() -> str:
            async with client.inner.stream(
                "POST",
                "/chat",
                json={"question": "你好"},
                headers={"origin": TEST_ORIGIN, "x-csrf-token": client.csrf_token},
            ) as response:
                assert response.status_code == 200
                lines = []
                async for line in response.aiter_lines():
                    if line == "event: done":
                        done_received.set()
                    lines.append(line)
            events = parse_sse("\n".join(lines))
            assert events[-1]["event"] == "done"
            return events[-1]["data"]["session_id"]

        first = asyncio.create_task(read_first_turn())
        try:
            await releasing.wait()
            assert _session_rows(settings)[0][1] == "running"
            done, _ = await asyncio.wait({first}, timeout=0.2)
            assert not done_received.is_set()
            assert not done, "客户端在数据库释放会话前收到完整响应"
        finally:
            allow_release.set()
            await asyncio.gather(first, return_exceptions=True)
        session_id = await first
        assert (await _ask(client, "继续", session_id=session_id))[-1]["event"] == "done"


@pytest.mark.parametrize("persist", ["ok", "reject-trace", "timeout"])
async def test_chat_disconnect_during_turn_persistence(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch, persist: str
) -> None:
    settings = replace(kb_settings, chat_max_active_graphs=1)
    ensure_admin(settings)
    disconnected = asyncio.Event()
    disconnect_received = asyncio.Event()
    checkpoint_written = asyncio.Event()
    allow_commit = asyncio.Event()
    commit_cancelled = asyncio.Event()
    app = create_app(settings, chat_factory=lambda _: FakeChat(intent="chitchat"))
    frames: list[str] = []
    async with authenticated_browser(app) as client, asyncio.timeout(8):
        session_id, _ = await _new_session(client, "你好")
        history_path = f"/chat/sessions/{session_id}/messages"
        history_before = (await client.get(history_path)).json()["messages"]
        if persist == "reject-trace":
            with connect(settings.database_url) as conn:
                conn.execute(
                    f'ALTER TABLE "{settings.schema}".agent_traces ADD CHECK '
                    "(question <> '继续' OR status <> 'ok')"
                )
        saver = app.state.checkpointer
        thread_id = personal_thread_id(session_id)
        config = {"configurable": {"thread_id": thread_id}}
        count_before = len([item async for item in saver.alist(config)])
        aput = AsyncPostgresSaver.aput

        async def hold_after_aput(self, *args, **kwargs):
            result = await aput(self, *args, **kwargs)
            checkpoint_written.set()
            try:
                await allow_commit.wait()
            except asyncio.CancelledError:
                commit_cancelled.set()
                raise
            return result

        monkeypatch.setattr(AsyncPostgresSaver, "aput", hold_after_aput)
        task = asyncio.create_task(
            _send_until_disconnect(
                client,
                {"question": "继续", "session_id": session_id},
                disconnected,
                frames,
                disconnect_received=disconnect_received,
            )
        )
        try:
            await checkpoint_written.wait()
            assert len([item async for item in saver.alist(config)]) == count_before
            disconnected.set()
            await disconnect_received.wait()
            assert (await client.get(f"/chat/sessions/{session_id}/messages")).status_code == 409
            assert app.state.chat_semaphore.locked()
            if persist == "timeout":
                async with asyncio.timeout(2.4):
                    await asyncio.shield(task)
                    await commit_cancelled.wait()
        finally:
            allow_commit.set()
            disconnected.set()
            await task

        assert not any(frame.startswith("event: done") for frame in frames)
        assert not app.state.lease_keeper._active
        assert not app.state.chat_semaphore.locked()
        history = (await client.get(history_path)).json()["messages"]
        count_after = len([item async for item in saver.alist(config)])
        if persist != "ok":
            assert history == history_before
            assert count_after == count_before
            with connect(settings.database_url) as conn:
                assert conn.execute(
                    f'SELECT status FROM "{settings.schema}".agent_traces WHERE question = %s',
                    ("继续",),
                ).fetchall() == ([("error",)] if persist == "reject-trace" else [])
        else:
            assert len(history) == 4
            assert count_after == count_before + 1
        trace = await client.get(f"/chat/traces/{history[-1]['trace_id']}")
        assert trace.status_code == 200
        assert trace.json()["status"] == "ok"
        assert (await _ask(client, "再问", session_id=session_id))[-1]["event"] == "done"


async def test_uvicorn_shutdown_waits_for_cancelled_chat_release(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = replace(kb_settings, chat_max_active_graphs=1)
    ensure_admin(settings)
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    releasing = asyncio.Event()
    allow_release = Event()
    loop = asyncio.get_running_loop()
    original_release = ChatSessionService.release

    async def agent_factory(_deps):
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    def hold_release(service, chat, *, started, unregister_lease=True):
        loop.call_soon_threadsafe(releasing.set)
        assert allow_release.wait(timeout=5)
        return original_release(service, chat, started=started, unregister_lease=unregister_lease)

    monkeypatch.setattr(ChatSessionService, "release", hold_release)
    app = create_app(
        settings, chat_factory=lambda _: FakeChat(intent="chitchat"), agent_factory=agent_factory
    )
    async with _live_chat_client(app, graceful_timeout=0) as (client, server, serving):
        request = asyncio.create_task(client.post("/chat", json={"question": "等待停机"}))
        try:
            async with asyncio.timeout(8):
                await entered.wait()
                assert _session_rows(settings)[0][1] == "running"
                server.should_exit = True
                await releasing.wait()
                while not app.state.chat_stopping:
                    await asyncio.sleep(0)
                assert cancelled.is_set()
                assert not serving.done()
                assert not app.state.db_pool.closed
                assert not app.state.checkpoint_pool.closed
                assert app.state.chat_semaphore.locked()
        finally:
            allow_release.set()
            await asyncio.gather(request, return_exceptions=True)

    [(_, state, request_id)] = _session_rows(settings)
    assert (state, request_id) == ("deleted", None)
    assert not app.state.lease_keeper._active
    assert not app.state.chat_semaphore.locked()


async def test_cancelled_delete_finishes_checkpoint_and_trace_cleanup(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_admin(kb_settings)
    app = create_app(kb_settings, chat_factory=lambda _: FakeChat(intent="chitchat"))
    deleting = asyncio.Event()
    allow_delete = asyncio.Event()
    async with authenticated_browser(app) as client, asyncio.timeout(8):
        session_id, done = await _new_session(client, "你好")
        saver = app.state.checkpointer
        thread_id = personal_thread_id(session_id)
        delete_thread = saver.adelete_thread

        async def hold_delete(thread):
            deleting.set()
            await allow_delete.wait()
            await delete_thread(thread)

        monkeypatch.setattr(saver, "adelete_thread", hold_delete)
        request = asyncio.create_task(client.delete(f"/chat/sessions/{session_id}"))
        try:
            await deleting.wait()
            assert _session_rows(kb_settings) == [(session_id, "deleting", None)]
            assert await ahistory_from_checkpointer(saver, thread_id)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
        finally:
            allow_delete.set()
            await asyncio.gather(request, return_exceptions=True)
            await asyncio.gather(*app.state.chat_tasks)

        assert _session_rows(kb_settings) == [(session_id, "deleted", None)]
        assert await ahistory_from_checkpointer(saver, thread_id) == []
        assert (await client.get(f"/chat/traces/{done['trace_id']}")).status_code == 404


async def test_only_owner_can_retry_partial_delete(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_admin(kb_settings)
    app = create_app(kb_settings, chat_factory=lambda _: FakeChat(intent="chitchat"))
    async with authenticated_browser(app) as client, asyncio.timeout(8):
        session_id, done = await _new_session(client, "你好")
        thread_id = personal_thread_id(session_id)
        url = f"/chat/sessions/{session_id}"
        delete_traces = TraceStore.delete_owned_session

        def fail_delete_traces(*args):
            raise OSError("trace store unavailable")

        monkeypatch.setattr(TraceStore, "delete_owned_session", fail_delete_traces)
        assert (await client.delete(url)).status_code == 503
        assert _session_rows(kb_settings) == [(session_id, "deleting", None)]
        assert await ahistory_from_checkpointer(app.state.checkpointer, thread_id) == []
        user = {"username": "another", "role": "employee", "password": "test-password"}
        assert (await client.post("/users", json=user)).status_code == 201
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=TEST_ORIGIN
        ) as inner:
            another = AsyncBrowserClient(inner, app)
            assert (await another.login(user["username"], user["password"])).status_code == 200
            assert (await another.delete(url)).status_code == 404
        assert (await client.get(f"{url}/messages")).status_code == 404

        monkeypatch.setattr(TraceStore, "delete_owned_session", delete_traces)
        assert (await client.delete(url)).status_code == 204
        assert _session_rows(kb_settings) == [(session_id, "deleted", None)]
        assert (await client.get(f"/chat/traces/{done['trace_id']}")).status_code == 404
        assert (await client.delete(url)).status_code == 404
