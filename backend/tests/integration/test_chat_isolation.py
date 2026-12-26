"""对话归属、跨用户拒绝与公开协议。只用 ingest_test_* schema。"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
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
)
from tests.integration.test_chat_api import ATTENDANCE_PAGES, ATTENDANCE_QUESTION
from tests.support.fake_agent import FakeChat
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import make_pdf

from api.admin.app import create_app
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.infrastructure.db.connect import connect

pytestmark = pytest.mark.integration

EMP_PASSWORD = "password12"


def parse_sse(text: str) -> list[dict[str, Any]]:
    events = []
    for block in text.strip().split("\n\n"):
        name, _, data = block.partition("\ndata: ")
        events.append({"event": name.removeprefix("event: "), "data": json.loads(data)})
    return events


def _app(kb_settings: Settings, worker: InlineWorker, chat: FakeChat):
    return create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        chat_factory=lambda _s: chat,
    )


@asynccontextmanager
async def _setup_users(kb_settings: Settings, worker: InlineWorker, chat: FakeChat):
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    app = _app(kb_settings, worker, chat)
    async with authenticated_browser(app) as admin:
        jia_id = (
            await admin.post(
                "/users", json={"username": "jia", "role": "employee", "password": EMP_PASSWORD}
            )
        ).json()["id"]
        yi_id = (
            await admin.post(
                "/users", json={"username": "yi", "role": "employee", "password": EMP_PASSWORD}
            )
        ).json()["id"]
        yield app, admin, jia_id, yi_id


async def _ingest(admin: AsyncBrowserClient, tmp_path: Path) -> str:
    pdf = make_pdf(tmp_path / "a.pdf", ATTENDANCE_PAGES).read_bytes()
    doc_id = (
        await admin.post(
            "/documents",
            files={"file": ("a.pdf", pdf, "application/pdf")},
            data={"category": "制度"},
        )
    ).json()["doc_id"]
    await admin.post("/documents/process", json={"doc_ids": [doc_id]})
    return doc_id


async def _ask(client: AsyncBrowserClient, question: str, **extra: Any):
    response = await client.post("/chat", json={"question": question, **extra})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


async def test_cross_user_session_is_404_and_public_stream(
    kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    chat = FakeChat(rewrite="迟到的规定")
    async with _setup_users(kb_settings, worker, chat) as (app, admin, jia_id, _yi_id):
        await _ingest(admin, tmp_path)
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as jia_inner,
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as yi_inner,
        ):
            jia = AsyncBrowserClient(jia_inner, app)
            yi = AsyncBrowserClient(yi_inner, app)
            assert (await jia.login("jia", EMP_PASSWORD)).status_code == 200
            assert (await yi.login("yi", EMP_PASSWORD)).status_code == 200
            events = await _ask(jia, "迟到怎么处理")
            names = [item["event"] for item in events]
            assert "node" not in names
            assert names[0] == "meta" and names[-1] in {"done", "error"}
            blob = str(events)
            assert "contexts" not in blob and "validation" not in blob
            session_id = events[0]["data"]["session_id"]
            done = events[-1]["data"]
            if events[-1]["event"] == "done":
                assert "chunk_id" not in str(done["response"]["citations"])
                trace_id = done["trace_id"]
            else:
                trace_id = ""

            unknown = "neverused01"
            for path in (
                f"/chat/sessions/{session_id}/messages",
                f"/chat/sessions/{session_id}/usage",
            ):
                assert (await yi.get(path)).status_code == 404
                assert (await admin.get(path)).status_code == 404
                assert (await yi.get(path.replace(session_id, unknown))).status_code == 404
            follow = await yi.post("/chat", json={"question": "续问", "session_id": session_id})
            assert follow.status_code == 404
            assert "text/event-stream" not in follow.headers.get("content-type", "")
            assert (await yi.delete(f"/chat/sessions/{session_id}")).status_code == 404
            assert (await admin.delete(f"/chat/sessions/{session_id}")).status_code == 404
            assert (await jia.get(f"/chat/sessions/{session_id}/messages")).status_code == 200
            assert (await jia.get("/chat/sessions")).json()["sessions"][0][
                "session_id"
            ] == session_id
            assert (await yi.get("/chat/sessions")).json()["sessions"] == []
            assert (await admin.get("/chat/sessions")).json()["sessions"] == []

            if trace_id:
                assert (await jia.get(f"/chat/traces/{trace_id}")).status_code == 403
                assert (await admin.get(f"/chat/traces/{trace_id}")).status_code == 404
            assert (await admin.get("/api/chat/sessions")).status_code == 200

            api_ask = await jia.post(
                "/api/chat", json={"question": "再问一次", "session_id": session_id}
            )
            assert api_ask.status_code == 200
            assert "node" not in api_ask.text

            with connect(kb_settings.database_url) as conn:
                owners = conn.execute(
                    f'SELECT owner_id FROM "{kb_settings.schema}".chat_sessions'
                ).fetchall()
            assert {str(row[0]) for row in owners} == {jia_id}


async def test_repeat_send_conflicts_and_roles_share_knowledge(
    kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    chat = FakeChat(rewrite="迟到的规定")
    async with _setup_users(kb_settings, worker, chat) as (app, admin, _jia_id, _yi_id):
        await _ingest(admin, tmp_path)
        question = ATTENDANCE_QUESTION
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as jia_inner,
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as yi_inner,
        ):
            jia = AsyncBrowserClient(jia_inner, app)
            yi = AsyncBrowserClient(yi_inner, app)
            await jia.login("jia", EMP_PASSWORD)
            await yi.login("yi", EMP_PASSWORD)
            first = await _ask(jia, question)
            second = await _ask(yi, question)
            admin_events = await _ask(admin, question)
            for events in (first, second, admin_events):
                assert events[-1]["event"] == "done"
                assert events[-1]["data"]["response"]["citations"]
                assert "node" not in [item["event"] for item in events]
            session_id = first[0]["data"]["session_id"]
            # 空闲会话可续问；占用冲突只能在 running 时出现，这里覆盖删除后 404
            assert (await jia.delete(f"/chat/sessions/{session_id}")).status_code == 204
            assert (await jia.get(f"/chat/sessions/{session_id}/messages")).status_code == 404
            assert (await jia.delete(f"/chat/sessions/{session_id}")).status_code == 404
            yi_session = (await yi.get("/chat/sessions")).json()["sessions"][0]["session_id"]
            with connect(kb_settings.database_url) as conn:
                conn.execute(
                    f'''
                    UPDATE "{kb_settings.schema}".chat_sessions
                    SET state = 'running', active_request_id = %s
                    WHERE session_id = %s
                    ''',
                    ("c" * 32, yi_session),
                )
                conn.commit()
            busy = await yi.post("/chat", json={"question": question, "session_id": yi_session})
            assert busy.status_code == 409
            assert (await yi.get("/chat/sessions")).json()["sessions"]
            admin_trace = admin_events[-1]["data"]["trace_id"]
            own = await admin.get(f"/chat/traces/{admin_trace}")
            assert own.status_code == 200
            assert own.json()["session_id"] == admin_events[0]["data"]["session_id"]
