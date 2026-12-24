"""账号、登录会话与功能授权。只用 ingest_test_* schema。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from tests.integration.conftest import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    TEST_ORIGIN,
    BrowserClient,
    InlineWorker,
)
from tests.support.fake_embedder import FakeEmbedder

from api.admin.app import create_app
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.identity.clock import FrozenClock
from rag_agent.identity.errors import ConflictError
from rag_agent.identity.sessions import ABSOLUTE_TIMEOUT, IDLE_TIMEOUT
from rag_agent.infrastructure.db.connect import connect

pytestmark = pytest.mark.integration


def _app(kb_settings: Settings, worker: InlineWorker):
    return create_app(kb_settings, spawn_worker=worker, embedder_factory=lambda _s: FakeEmbedder())


def test_bootstrap_only_once(kb_settings: Settings) -> None:
    first = bootstrap_admin(
        kb_settings.database_url, kb_settings.schema, username="root", password=ADMIN_PASSWORD
    )
    assert first
    with pytest.raises(ConflictError, match="已初始化"):
        bootstrap_admin(
            kb_settings.database_url,
            kb_settings.schema,
            username="root2",
            password=ADMIN_PASSWORD,
        )


def test_login_logout_and_legacy_token(kb_settings: Settings, worker: InlineWorker) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    app = _app(kb_settings, worker)
    with TestClient(app) as inner:
        anonymous = BrowserClient(inner)
        assert anonymous.login("nobody", ADMIN_PASSWORD).status_code == 401
        assert anonymous.login(ADMIN_USER, "wrong-password").status_code == 401
        ok = anonymous.login(ADMIN_USER, ADMIN_PASSWORD)
        assert ok.status_code == 200
        body = ok.json()
        assert body["username"] == ADMIN_USER and body["role"] == "admin"
        assert "password" not in body and "csrf_token" in body
        cookie = ok.headers.get("set-cookie", "")
        assert "httponly" in cookie.lower()
        assert anonymous.get("/auth/me").json()["id"] == body["id"]
        assert anonymous.post("/auth/logout").status_code == 204
        assert anonymous.get("/auth/me").status_code == 401
        leftover = inner.get("/documents", headers={"Authorization": "Bearer leftover"})
        assert leftover.status_code == 401
        assert inner.post("/auth/register", json={}).status_code == 404


def test_idle_and_absolute_timeout(kb_settings: Settings, worker: InlineWorker) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    clock = FrozenClock()
    app = _app(kb_settings, worker)
    app.state.clock = clock
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        assert client.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        clock.advance(IDLE_TIMEOUT - timedelta(seconds=1))
        assert client.get("/auth/me").status_code == 200
        clock.advance(timedelta(seconds=2))
        assert inner.get("/auth/me").status_code == 401

        clock.set(clock.now())
        client = BrowserClient(inner)
        assert client.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        # 持续活跃：每次用户操作推进 20 分钟，直到接近 8 小时
        elapsed = timedelta(0)
        while elapsed + timedelta(minutes=20) < ABSOLUTE_TIMEOUT:
            clock.advance(timedelta(minutes=20))
            elapsed += timedelta(minutes=20)
            assert client.get("/settings").status_code == 200
        clock.advance(ABSOLUTE_TIMEOUT - elapsed)
        assert client.get("/settings").status_code == 401


def test_poll_does_not_refresh_idle(kb_settings: Settings, worker: InlineWorker) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    clock = FrozenClock()
    app = _app(kb_settings, worker)
    app.state.clock = clock
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        clock.advance(timedelta(minutes=20))
        polled = client.get("/settings", headers={"X-Nexa-Poll": "1"})
        assert polled.status_code == 200
        clock.advance(timedelta(minutes=11))
        assert client.get("/settings").status_code == 401


def test_admin_creates_employee_and_resets_password(
    kb_settings: Settings, worker: InlineWorker
) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    app = _app(kb_settings, worker)
    with TestClient(app) as inner:
        admin = BrowserClient(inner)
        admin.login(ADMIN_USER, ADMIN_PASSWORD)
        created = admin.post(
            "/users",
            json={"username": "jia", "role": "employee", "password": "password12"},
        )
        assert created.status_code == 201
        assert created.json()["username"] == "jia"
        assert "password" not in created.json()
        dup = admin.post(
            "/users",
            json={"username": "Jia", "role": "employee", "password": "password12"},
        )
        assert dup.status_code == 409

        employee = BrowserClient(TestClient(app))
        # 共用同一个 inner 会共享 cookie；员工用独立 TestClient
    with TestClient(app) as emp_inner, TestClient(app) as admin_inner:
        employee = BrowserClient(emp_inner)
        admin = BrowserClient(admin_inner)
        admin.login(ADMIN_USER, ADMIN_PASSWORD)
        assert employee.login("jia", "password12").status_code == 200
        assert employee.get("/settings").status_code == 403
        assert employee.get("/users").status_code == 403
        assert employee.post("/search", json={"query": "迟到"}).status_code == 403
        reset = admin.post(
            f"/users/{created.json()['id']}/reset-password",
            json={"new_password": "password34"},
        )
        assert reset.status_code == 204
        assert employee.get("/auth/me").status_code == 401
        assert employee.login("jia", "password12").status_code == 401
        assert employee.login("jia", "password34").status_code == 200


def test_last_admin_protected(kb_settings: Settings, worker: InlineWorker) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    app = _app(kb_settings, worker)
    with TestClient(app) as inner:
        admin = BrowserClient(inner)
        admin.login(ADMIN_USER, ADMIN_PASSWORD)
        me = admin.get("/auth/me").json()
        denied = admin.patch(f"/users/{me['id']}", json={"enabled": False})
        assert denied.status_code == 409
        denied = admin.patch(f"/users/{me['id']}", json={"role": "employee"})
        assert denied.status_code == 409


def test_demotion_takes_effect_on_next_admin_request(
    kb_settings: Settings, worker: InlineWorker
) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    app = _app(kb_settings, worker)
    with TestClient(app) as root_inner:
        root = BrowserClient(root_inner)
        root.login(ADMIN_USER, ADMIN_PASSWORD)
        created = root.post(
            "/users",
            json={"username": "ding", "role": "admin", "password": "password12"},
        )
        assert created.status_code == 201
        ding_id = created.json()["id"]
    with TestClient(app) as ding_inner, TestClient(app) as root_inner:
        ding = BrowserClient(ding_inner)
        root = BrowserClient(root_inner)
        assert ding.login("ding", "password12").status_code == 200
        root.login(ADMIN_USER, ADMIN_PASSWORD)
        assert ding.get("/settings").status_code == 200
        patched = root.patch(f"/users/{ding_id}", json={"role": "employee"})
        assert patched.status_code == 200
        assert ding.get("/settings").status_code == 403


def test_disabled_user_cannot_continue(kb_settings: Settings, worker: InlineWorker) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    app = _app(kb_settings, worker)
    with TestClient(app) as admin_inner, TestClient(app) as emp_inner:
        admin = BrowserClient(admin_inner)
        admin.login(ADMIN_USER, ADMIN_PASSWORD)
        created = admin.post(
            "/users",
            json={"username": "yi", "role": "employee", "password": "password12"},
        ).json()
        employee = BrowserClient(emp_inner)
        employee.login("yi", "password12")
        assert admin.patch(f"/users/{created['id']}", json={"enabled": False}).status_code == 200
        assert employee.get("/chat/sessions").status_code == 401
        admin.patch(f"/users/{created['id']}", json={"enabled": True})
        assert employee.get("/chat/sessions").status_code == 401


def test_origin_and_csrf_required(kb_settings: Settings, worker: InlineWorker) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    app = _app(kb_settings, worker)
    with TestClient(app) as inner:
        missing_origin = inner.post(
            "/auth/login",
            json={"username": ADMIN_USER, "password": ADMIN_PASSWORD},
            headers={"X-Nexa-Request": "1", "Content-Type": "application/json"},
        )
        assert missing_origin.status_code == 403
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        no_csrf = inner.get("/settings", headers={"X-CSRF-Token": ""})
        # BrowserClient 会带上正确 CSRF；这里直接打 inner 且不带 CSRF
        raw = inner.get("/settings")
        assert raw.status_code == 403
        assert client.get("/settings").status_code == 200
        del no_csrf


def test_legacy_rows_are_not_claimed(kb_settings: Settings, worker: InlineWorker) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    with connect(kb_settings.database_url) as conn:
        conn.execute(
            f'''
            INSERT INTO "{kb_settings.schema}".agent_traces
                (trace_id, request_id, session_id, user_id, question, status, steps, latency_ms)
            VALUES (%s, %s, %s, %s, %s, 'ok', '[]'::jsonb, 1)
            ''',
            ("a" * 32, "b" * 32, "legacyadmin01", "admin", "旧问题"),
        )
        conn.commit()
    app = _app(kb_settings, worker)
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        sessions = client.get("/chat/sessions").json()["sessions"]
        assert sessions == []
        assert client.get("/chat/sessions/legacyadmin01/messages").status_code == 404
        assert client.delete("/chat/sessions/legacyadmin01").status_code == 404
        stats = client.get("/chat/usage/stats").json()
        assert stats["turns"] == 0
        with connect(kb_settings.database_url) as conn:
            row = conn.execute(
                f'SELECT user_id, question FROM "{kb_settings.schema}".agent_traces'
            ).fetchone()
        assert row == ("admin", "旧问题")
        assert TEST_ORIGIN
