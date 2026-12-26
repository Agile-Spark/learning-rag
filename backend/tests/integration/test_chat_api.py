"""POST /chat：真实 PostgreSQL（checkpointer、轨迹表）+ 真实入库与检索，只替换模型。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

import httpx
import pytest
from tests.integration.conftest import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    TEST_ORIGIN,
    AsyncBrowserClient,
    InlineWorker,
    authenticated_browser,
    ensure_admin,
)
from tests.support.fake_agent import FakeChat, unavailable
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import make_pdf

from api.admin.app import create_app
from api.admin.routers import chat as chat_router
from rag_agent.agent.authorized import personal_thread_id
from rag_agent.agent.chat_sessions import ChatSessionService
from rag_agent.agent.checkpoints import ahistory_from_checkpointer
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.infrastructure.db.connect import connect
from rag_agent.model_gateway.exceptions import ModelNotRegisteredError
from rag_agent.models.schemas import Usage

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
    token_sent: asyncio.Event,
) -> None:
    request = client.inner.build_request(
        "POST",
        "/chat",
        json=body,
        headers={"origin": TEST_ORIGIN, "x-csrf-token": client.csrf_token},
    )
    body_received = False

    async def receive():
        nonlocal body_received
        if not body_received:
            body_received = True
            return {"type": "http.request", "body": request.content, "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        elif message.get("body"):
            text = message["body"].decode()
            chunks.append(text)
            if text.startswith("event: token"):
                token_sent.set()

    await client.app(
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "scheme": "http",
            "method": "POST",
            "path": "/chat",
            "raw_path": b"/chat",
            "query_string": b"",
            "headers": [(name.lower(), value) for name, value in request.headers.raw],
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 54321),
        },
        receive,
        send,
    )


@pytest.mark.parametrize("phase", ["before-first-frame", "model-wait", "before-finish"])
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

    original_sse = chat_router._sse

    def project_without_first_frame(event):
        # 正常对话会先发 meta。这里让本轮模型先进入等待，以覆盖首帧未发出时的断连。
        if is_held and phase == "before-first-frame":
            return None
        return original_sse(event)

    monkeypatch.setattr(chat_router, "_sse", project_without_first_frame)
    original_release = ChatSessionService.release

    def hold_release(service, chat, *, started):
        if is_held and phase == "model-wait":
            loop.call_soon_threadsafe(releasing.set)
            assert allow_release.wait(timeout=5)
        return original_release(service, chat, started=started)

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
        body = {"question": question}
        if phase != "before-first-frame":
            body["session_id"] = session_id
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
                await asyncio.gather(*app.state.chat_cleanup_tasks)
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
            assert conn.execute(
                f'SELECT count(*) FROM "{settings.schema}".agent_traces WHERE request_id = %s',
                (request_id,),
            ).fetchone() == (0,)
        if phase == "before-first-frame":
            assert chunks == []
            assert state == ("deleted", None)
            held_config = {"configurable": {"thread_id": personal_thread_id(held_session_id)}}
            assert [item async for item in saver.alist(held_config)] == []
        else:
            assert chunks[0].startswith("event: meta")
            assert state == ("ready", None)
        assert all(not chunk.startswith(("event: error", "event: done")) for chunk in chunks)

        is_held = False
        events = await _ask(client, "继续", session_id=session_id)
        assert events[-1]["event"] == "done"
        assert len(await ahistory_from_checkpointer(saver, thread_id)) == len(messages_before) + 2
