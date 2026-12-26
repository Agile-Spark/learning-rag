"""对话归属、跨用户拒绝与公开协议。只用 ingest_test_* schema。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.integration.conftest import ADMIN_PASSWORD, ADMIN_USER, BrowserClient, InlineWorker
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


def _setup_users(kb_settings: Settings, worker: InlineWorker, chat: FakeChat):
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    app = _app(kb_settings, worker, chat)
    admin_inner = TestClient(app)
    admin_inner.__enter__()
    admin = BrowserClient(admin_inner)
    admin.login(ADMIN_USER, ADMIN_PASSWORD)
    jia_id = admin.post(
        "/users", json={"username": "jia", "role": "employee", "password": EMP_PASSWORD}
    ).json()["id"]
    yi_id = admin.post(
        "/users", json={"username": "yi", "role": "employee", "password": EMP_PASSWORD}
    ).json()["id"]
    return app, admin, jia_id, yi_id


def _ingest(admin: BrowserClient, tmp_path: Path) -> str:
    pdf = make_pdf(tmp_path / "a.pdf", ATTENDANCE_PAGES).read_bytes()
    doc_id = admin.post(
        "/documents",
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"category": "制度"},
    ).json()["doc_id"]
    admin.post("/documents/process", json={"doc_ids": [doc_id]})
    return doc_id


def _ask(client: BrowserClient, question: str, **extra: Any):
    response = client.post("/chat", json={"question": question, **extra})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


def test_cross_user_session_is_404_and_public_stream(
    kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    chat = FakeChat(rewrite="迟到的规定")
    app, admin, jia_id, _yi_id = _setup_users(kb_settings, worker, chat)
    try:
        _ingest(admin, tmp_path)
        with TestClient(app) as jia_inner, TestClient(app) as yi_inner:
            jia = BrowserClient(jia_inner)
            yi = BrowserClient(yi_inner)
            assert jia.login("jia", EMP_PASSWORD).status_code == 200
            assert yi.login("yi", EMP_PASSWORD).status_code == 200
            events = _ask(jia, "迟到怎么处理")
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
                assert yi.get(path).status_code == 404
                assert admin.get(path).status_code == 404
                assert yi.get(path.replace(session_id, unknown)).status_code == 404
            follow = yi.post("/chat", json={"question": "续问", "session_id": session_id})
            assert follow.status_code == 404
            assert "text/event-stream" not in follow.headers.get("content-type", "")
            assert yi.delete(f"/chat/sessions/{session_id}").status_code == 404
            assert admin.delete(f"/chat/sessions/{session_id}").status_code == 404
            assert jia.get(f"/chat/sessions/{session_id}/messages").status_code == 200
            assert jia.get("/chat/sessions").json()["sessions"][0]["session_id"] == session_id
            assert yi.get("/chat/sessions").json()["sessions"] == []
            assert admin.get("/chat/sessions").json()["sessions"] == []

            if trace_id:
                assert jia.get(f"/chat/traces/{trace_id}").status_code == 403
                assert admin.get(f"/chat/traces/{trace_id}").status_code == 404
            assert admin.get("/api/chat/sessions").status_code == 200

            api_ask = jia.post("/api/chat", json={"question": "再问一次", "session_id": session_id})
            assert api_ask.status_code == 200
            assert "node" not in api_ask.text

            with connect(kb_settings.database_url) as conn:
                owners = conn.execute(
                    f'SELECT owner_id FROM "{kb_settings.schema}".chat_sessions'
                ).fetchall()
            assert {str(row[0]) for row in owners} == {jia_id}
    finally:
        admin.inner.__exit__(None, None, None)


def test_repeat_send_conflicts_and_roles_share_knowledge(
    kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    chat = FakeChat(rewrite="迟到的规定")
    app, admin, _jia_id, _yi_id = _setup_users(kb_settings, worker, chat)
    try:
        _ingest(admin, tmp_path)
        question = ATTENDANCE_QUESTION
        with TestClient(app) as jia_inner, TestClient(app) as yi_inner:
            jia = BrowserClient(jia_inner)
            yi = BrowserClient(yi_inner)
            jia.login("jia", EMP_PASSWORD)
            yi.login("yi", EMP_PASSWORD)
            first = _ask(jia, question)
            second = _ask(yi, question)
            admin_events = _ask(admin, question)
            for events in (first, second, admin_events):
                assert events[-1]["event"] == "done"
                assert events[-1]["data"]["response"]["citations"]
                assert "node" not in [item["event"] for item in events]
            session_id = first[0]["data"]["session_id"]
            # 空闲会话可续问；占用冲突只能在 running 时出现，这里覆盖删除后 404
            assert jia.delete(f"/chat/sessions/{session_id}").status_code == 204
            assert jia.get(f"/chat/sessions/{session_id}/messages").status_code == 404
            assert jia.delete(f"/chat/sessions/{session_id}").status_code == 404
            yi_session = yi.get("/chat/sessions").json()["sessions"][0]["session_id"]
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
            busy = yi.post("/chat", json={"question": question, "session_id": yi_session})
            assert busy.status_code == 409
            assert yi.get("/chat/sessions").json()["sessions"]
            admin_trace = admin_events[-1]["data"]["trace_id"]
            own = admin.get(f"/chat/traces/{admin_trace}")
            assert own.status_code == 200
            assert own.json()["session_id"] == admin_events[0]["data"]["session_id"]
    finally:
        admin.inner.__exit__(None, None, None)
