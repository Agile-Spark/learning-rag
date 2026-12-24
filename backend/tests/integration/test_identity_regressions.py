"""独立验收退回项 IA-03～IA-09 及第二轮复验的回归。"""

from __future__ import annotations

import gc
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.responses import Response
from fastapi.testclient import TestClient
from tests.integration.conftest import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    TEST_ORIGIN,
    BrowserClient,
    InlineWorker,
)
from tests.support.fake_agent import FakeChat
from tests.support.fake_embedder import FakeEmbedder

from api.admin.app import create_app
from api.admin.deps import default_agent
from api.admin.routers import chat as chat_router
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.identity.clock import FrozenClock
from rag_agent.infrastructure.db.connect import connect
from rag_agent.model_gateway.exceptions import ModelUnavailableError

pytestmark = pytest.mark.integration

MARKER = "IA_SECRET_MARKER_password"
EMP_PASSWORD = "password12"


def _app(kb_settings: Settings, worker: InlineWorker, **kwargs):
    return create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        **kwargs,
    )


def _bootstrap(settings: Settings) -> None:
    bootstrap_admin(
        settings.database_url,
        settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )


def _session_states(settings: Settings) -> list[tuple[str, str]]:
    with connect(settings.database_url) as conn:
        rows = conn.execute(
            f'SELECT session_id, state FROM "{settings.schema}".chat_sessions ORDER BY session_id'
        ).fetchall()
    return [(row[0], row[1]) for row in rows]


def test_validation_errors_do_not_echo_secrets(
    kb_settings: Settings, worker: InlineWorker, caplog: pytest.LogCaptureFixture
) -> None:
    _bootstrap(kb_settings)
    app = _app(kb_settings, worker)
    with TestClient(app) as inner:
        login = inner.post(
            "/auth/login",
            json={"password": MARKER},
            headers={
                "Origin": TEST_ORIGIN,
                "X-Nexa-Request": "1",
                "Content-Type": "application/json",
            },
        )
        assert login.status_code == 422
        assert MARKER not in login.text
        assert all("input" not in item and "ctx" not in item for item in login.json()["detail"])

        admin = BrowserClient(inner)
        admin.login(ADMIN_USER, ADMIN_PASSWORD)
        created = admin.post("/users", json={"username": "jia", "password": MARKER})
        assert created.status_code == 422
        assert MARKER not in created.text
        user_id = admin.post(
            "/users",
            json={"username": "jia", "role": "employee", "password": EMP_PASSWORD},
        ).json()["id"]
        reset = admin.post(f"/users/{user_id}/reset-password", json={})
        assert reset.status_code == 422
        assert "input" not in reset.text
        assert MARKER not in caplog.text


def test_rejected_requests_do_not_refresh_idle(kb_settings: Settings, worker: InlineWorker) -> None:
    _bootstrap(kb_settings)
    clock = FrozenClock()
    app = _app(kb_settings, worker)
    app.state.clock = clock
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        assert client.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        clock.advance(timedelta(minutes=29))
        no_csrf = inner.get("/chat/sessions")
        assert no_csrf.status_code == 403
        no_origin = inner.post(
            "/chat",
            json={"question": "你好"},
            headers={"X-CSRF-Token": client.csrf_token, "Content-Type": "application/json"},
        )
        assert no_origin.status_code == 403
        clock.advance(timedelta(minutes=2))
        assert client.get("/auth/me").status_code == 401


def test_model_and_trace_errors_are_redacted(kb_settings: Settings, worker: InlineWorker) -> None:
    _bootstrap(kb_settings)

    def boom(_settings: Settings) -> FakeChat:
        raise ModelUnavailableError(MARKER)

    app = _app(kb_settings, worker, chat_factory=boom)
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        response = client.post("/chat", json={"question": "你好"})
        assert response.status_code == 503
        assert MARKER not in response.text
        body = response.json()
        assert body["detail"] == "对话模型暂不可用，请稍后重试。"
        assert body["request_id"]
        assert response.headers.get("x-request-id") == body["request_id"]
        assert response.headers.get("cache-control") == "no-store"
        assert client.get("/chat/sessions").json()["sessions"] == []

    chat = FakeChat()
    app = _app(kb_settings, worker, chat_factory=lambda _s: chat)
    with TestClient(app) as inner:
        admin = BrowserClient(inner)
        admin.login(ADMIN_USER, ADMIN_PASSWORD)
        asked = admin.post("/chat", json={"question": "你好"})
        assert asked.status_code == 200
        session_id = asked.text.split('"session_id": "')[1].split('"')[0]
        with connect(kb_settings.database_url) as conn:
            conn.execute(
                f'''
                UPDATE "{kb_settings.schema}".agent_traces
                SET status = 'error', error = %s
                WHERE session_id = %s
                ''',
                (f"RuntimeError: {MARKER}", session_id),
            )
            trace_id = conn.execute(
                f'SELECT trace_id FROM "{kb_settings.schema}".agent_traces WHERE session_id = %s',
                (session_id,),
            ).fetchone()[0]
            conn.commit()
        trace = admin.get(f"/chat/traces/{trace_id}")
        assert trace.status_code == 200
        assert MARKER not in trace.text
        assert trace.json()["error"] == "服务内部错误，请稍后重试。"


def test_unstarted_chat_response_releases_occupancy(
    kb_settings: Settings, worker: InlineWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bootstrap(kb_settings)
    app = _app(kb_settings, worker, chat_factory=lambda _s: FakeChat())

    def boom(*_args, **_kwargs):
        raise RuntimeError("stream construct failed")

    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        monkeypatch.setattr(chat_router, "StreamingResponse", boom)
        failed = client.post("/chat", json={"question": "你好"})
        assert failed.status_code == 500
        assert failed.json()["detail"] == "服务内部错误，请稍后重试。"
        assert "stream construct failed" not in failed.text
        assert failed.headers.get("cache-control") == "no-store"
        assert failed.json()["request_id"]
        assert failed.headers.get("x-request-id") == failed.json()["request_id"]
        assert client.get("/chat/sessions").json()["sessions"] == []
        assert _session_states(kb_settings) == [] or all(
            state == "deleted" for _sid, state in _session_states(kb_settings)
        )

        held: dict[str, object] = {}

        class HoldResponse(Response):
            def __init__(self, content, status_code=200, headers=None, media_type=None, **_kw):
                held["stream"] = content
                super().__init__(
                    content=b"",
                    status_code=200,
                    headers=headers,
                    media_type=media_type,
                )

        monkeypatch.setattr(chat_router, "StreamingResponse", HoldResponse)
        held_resp = client.post("/chat", json={"question": "第二问"})
        assert held_resp.status_code == 200
        running = [state for _sid, state in _session_states(kb_settings) if state == "running"]
        assert running == ["running"]
        stream = held.pop("stream")
        close = getattr(stream, "close", None)
        if close is not None:
            close()
        del stream
        gc.collect()
        visible = client.get("/chat/sessions").json()["sessions"]
        assert visible == []
        assert all(state != "running" for _sid, state in _session_states(kb_settings))


def test_production_hides_docs(kb_settings: Settings, worker: InlineWorker, tmp_path: Path) -> None:
    production = Settings(
        database_url=kb_settings.database_url,
        data_dir=tmp_path / "prod-data",
        model_cache=tmp_path,
        schema=kb_settings.schema,
        kb_name=kb_settings.kb_name,
        splitter_profile=kb_settings.splitter_profile,
        trusted_origins=kb_settings.trusted_origins,
        cookie_secure=True,
        cookie_name=kb_settings.cookie_name,
        app_env="production",
    )
    (tmp_path / "prod-data").mkdir()
    app = _app(production, worker)
    with TestClient(app) as inner:
        for path in ("/docs", "/redoc", "/openapi.json", "/api/docs"):
            assert inner.get(path).status_code == 404

    late = _app(kb_settings, worker)
    late.state.settings = production
    with TestClient(late) as inner:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert inner.get(path).status_code == 404


def test_protected_responses_are_no_store(kb_settings: Settings, worker: InlineWorker) -> None:
    _bootstrap(kb_settings)
    app = _app(kb_settings, worker, chat_factory=lambda _s: FakeChat())
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        asked = client.post("/chat", json={"question": "你好"})
        assert asked.status_code == 200
        session_id = asked.text.split('"session_id": "')[1].split('"')[0]
        for response in (
            client.get("/auth/me"),
            client.get("/chat/sessions"),
            client.get(f"/chat/sessions/{session_id}/messages"),
            client.get(f"/chat/sessions/{session_id}/usage"),
            client.get("/users"),
            client.get("/chat/usage/stats"),
            asked,
            inner.get("/chat/sessions"),
        ):
            assert response.headers.get("cache-control") == "no-store"


def test_running_session_usage_is_readable(kb_settings: Settings, worker: InlineWorker) -> None:
    _bootstrap(kb_settings)
    app = _app(kb_settings, worker, chat_factory=lambda _s: FakeChat())
    with TestClient(app) as inner:
        admin = BrowserClient(inner)
        admin.login(ADMIN_USER, ADMIN_PASSWORD)
        admin.post("/users", json={"username": "jia", "role": "employee", "password": EMP_PASSWORD})
        asked = admin.post("/chat", json={"question": "你好"})
        session_id = asked.text.split('"session_id": "')[1].split('"')[0]
        with connect(kb_settings.database_url) as conn:
            conn.execute(
                f'''
                UPDATE "{kb_settings.schema}".chat_sessions
                SET state = 'running', active_request_id = %s
                WHERE session_id = %s
                ''',
                ("d" * 32, session_id),
            )
            conn.commit()
        usage = admin.get(f"/chat/sessions/{session_id}/usage")
        assert usage.status_code == 200
        assert admin.get(f"/chat/sessions/{session_id}/messages").status_code == 409
        assert (
            admin.post("/chat", json={"question": "再问", "session_id": session_id}).status_code
            == 409
        )
        assert admin.delete(f"/chat/sessions/{session_id}").status_code == 409
        with TestClient(app) as other_inner:
            employee = BrowserClient(other_inner)
            employee.login("jia", EMP_PASSWORD)
            assert employee.get(f"/chat/sessions/{session_id}/usage").status_code == 404


def _reset_agent(app) -> None:
    agent = getattr(app.state, "agent", None)
    if agent is not None:
        agent.close()
        app.state.agent = None
    pool = getattr(app.state, "checkpoint_pool", None)
    if pool is not None:
        pool.close()
        app.state.checkpoint_pool = None
    app.state.checkpointer = None


def _assert_preflight(response, status: int, detail: str) -> str:
    assert response.status_code == status
    assert MARKER not in response.text
    body = response.json()
    assert body["detail"] == detail
    assert body["request_id"]
    assert response.headers.get("x-request-id") == body["request_id"]
    assert response.headers.get("cache-control") == "no-store"
    return body["request_id"]


def test_agent_init_failure_releases_occupancy(
    kb_settings: Settings, worker: InlineWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bootstrap(kb_settings)

    def boom_checkpointer(*_args, **_kwargs):
        raise RuntimeError(MARKER)

    app = _app(kb_settings, worker, chat_factory=lambda _s: FakeChat())
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        monkeypatch.setattr("api.admin.deps.open_checkpointer", boom_checkpointer)
        created = client.post("/chat", json={"question": "新建失败"})
        _assert_preflight(created, 503, "对话服务暂不可用，请稍后重试。")
        assert client.get("/chat/sessions").json()["sessions"] == []
        assert all(state != "running" for _sid, state in _session_states(kb_settings))

        monkeypatch.undo()
        asked = client.post("/chat", json={"question": "先成功一轮"})
        assert asked.status_code == 200
        session_id = asked.text.split('"session_id": "')[1].split('"')[0]
        _reset_agent(app)
        monkeypatch.setattr("api.admin.deps.open_checkpointer", boom_checkpointer)
        continued = client.post(
            "/api/chat", json={"question": "续问失败", "session_id": session_id}
        )
        _assert_preflight(continued, 503, "对话服务暂不可用，请稍后重试。")
        visible = client.get("/chat/sessions").json()["sessions"]
        assert [item["session_id"] for item in visible] == [session_id]
        assert any(
            sid == session_id and state == "ready" for sid, state in _session_states(kb_settings)
        )
        assert all(state != "running" for _sid, state in _session_states(kb_settings))
        monkeypatch.undo()
        _reset_agent(app)
        assert client.get(f"/chat/sessions/{session_id}/messages").status_code == 200
        again = client.post("/chat", json={"question": "续问恢复", "session_id": session_id})
        assert again.status_code == 200

    def boom_agent(_deps):
        raise RuntimeError(MARKER)

    app = _app(
        kb_settings,
        worker,
        chat_factory=lambda _s: FakeChat(),
        agent_factory=boom_agent,
    )
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        listed = client.get("/chat/sessions").json()["sessions"]
        before_ids = {item["session_id"] for item in listed}
        failed = client.post("/chat", json={"question": "工厂失败"})
        _assert_preflight(failed, 503, "对话服务暂不可用，请稍后重试。")
        after_ids = {item["session_id"] for item in client.get("/chat/sessions").json()["sessions"]}
        assert after_ids == before_ids
        assert all(state != "running" for _sid, state in _session_states(kb_settings))

    app = _app(kb_settings, worker, chat_factory=lambda _s: FakeChat(), agent_factory=default_agent)
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        asked = client.post("/chat", json={"question": "再成功一轮"})
        session_id = asked.text.split('"session_id": "')[1].split('"')[0]
        _reset_agent(app)
        app.state.agent_factory = boom_agent
        continued = client.post(
            "/chat", json={"question": "续问工厂失败", "session_id": session_id}
        )
        _assert_preflight(continued, 503, "对话服务暂不可用，请稍后重试。")
        assert any(
            sid == session_id and state == "ready" for sid, state in _session_states(kb_settings)
        )
        released = client.post("/chat", json={"question": "占用应已释放", "session_id": session_id})
        assert released.status_code == 503


def test_unhandled_error_is_sanitized_no_store(
    kb_settings: Settings, worker: InlineWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bootstrap(kb_settings)
    app = _app(kb_settings, worker, chat_factory=lambda _s: FakeChat())
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        asked = client.post("/chat", json={"question": "你好"})
        session_id = asked.text.split('"session_id": "')[1].split('"')[0]

        def boom(_request):
            raise RuntimeError(MARKER)

        monkeypatch.setattr(chat_router, "get_checkpointer", boom)
        failed = client.get(f"/api/chat/sessions/{session_id}/messages")
        assert failed.status_code == 500
        assert MARKER not in failed.text
        assert failed.json()["detail"] == "服务内部错误，请稍后重试。"
        assert failed.headers.get("cache-control") == "no-store"
