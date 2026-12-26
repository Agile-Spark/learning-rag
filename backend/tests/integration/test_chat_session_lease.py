"""会话租约状态机与心跳的真实 PostgreSQL 回归。"""

from __future__ import annotations

import asyncio
import logging
import select
import socket
import socketserver
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from psycopg import conninfo
from psycopg.rows import dict_row
from tests.integration.conftest import ADMIN_PASSWORD, ADMIN_USER, BrowserClient
from tests.support.fake_agent import FakeChat
from tests.support.fake_embedder import FakeEmbedder

from api.admin.app import create_app
from rag_agent.agent import chat_sessions
from rag_agent.agent.chat_sessions import ChatSessionService, LeaseKeeper
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.identity.errors import ConflictError, NotFoundError
from rag_agent.infrastructure.db.connect import connect, open_db_pool
from rag_agent.observability.traces import TraceStore

pytestmark = pytest.mark.integration

# 与旧版回滚兼容：显式过期、旧行 NULL、回滚后仍比 updated_at 更旧的残留租约。
_EXPIRED = [(-180, -30), (-180, None), (-120, -180)]
_FRESH = [(-180, 90), (-1, None), (-1, -120)]


@pytest.fixture
def owner(kb_settings: Settings) -> UUID:
    return UUID(
        bootstrap_admin(
            kb_settings.database_url,
            kb_settings.schema,
            username=ADMIN_USER,
            password=ADMIN_PASSWORD,
        )
    )


def _service(settings: Settings, **kwargs) -> ChatSessionService:
    return ChatSessionService(settings.database_url, settings.schema, **kwargs)


def _row(settings: Settings, session_id: str) -> dict:
    with connect(settings.database_url) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f'SELECT * FROM "{settings.schema}".chat_sessions WHERE session_id = %s',
            (session_id,),
        )
        return cur.fetchone()


def _set_lease(settings: Settings, session_id: str, sample: tuple[int, int | None]) -> None:
    with connect(settings.database_url) as conn:
        conn.execute(
            f'UPDATE "{settings.schema}".chat_sessions '
            "SET updated_at = NOW() + make_interval(secs => %s), "
            "lease_expires_at = NOW() + make_interval(secs => %s) WHERE session_id = %s",
            (*sample, session_id),
        )


def test_shared_pool_supports_sessions_and_traces_without_pooling_lease_keeper(
    kb_settings, owner
) -> None:
    pool = open_db_pool(kb_settings.database_url, max_size=2, timeout=5)
    try:
        sessions = _service(kb_settings, pool=pool)
        traces = TraceStore(kb_settings.database_url, kb_settings.schema, pool=pool)
        keeper = LeaseKeeper(kb_settings.database_url, kb_settings.schema)

        chat = sessions.begin(owner, "共享连接池", None)
        traces.save(
            {
                "trace_id": str(UUID(int=1)),
                "request_id": chat.request_id,
                "session_id": chat.session_id,
                "user_id": str(owner),
                "question": "共享连接池",
                "status": "ok",
                "steps": [],
                "latency_ms": 1,
            }
        )
        assert traces.owned_totals(chat.session_id, str(owner))["turns"] == 1
        assert sessions._pool is pool and traces._pool is pool
        assert not hasattr(keeper, "_pool")
    finally:
        pool.close()


@pytest.mark.parametrize("operation", ["resume", "read", "delete"])
@pytest.mark.parametrize("sample", _EXPIRED + _FRESH)
def test_http_lease_recovery_and_conflict(kb_settings, owner, operation, sample) -> None:
    app = create_app(
        kb_settings,
        chat_factory=lambda _: FakeChat(intent="chitchat"),
        embedder_factory=lambda _: FakeEmbedder(),
    )
    browser = BrowserClient(TestClient(app))
    service = _service(kb_settings)
    with browser.inner:
        assert browser.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        stale = service.begin(owner, "初次提问", None)
        session_id = stale.session_id
        _set_lease(kb_settings, session_id, sample)
        before = _row(kb_settings, session_id)
        path = f"/chat/sessions/{session_id}"
        if operation == "resume":
            response = browser.post("/chat", json={"question": "你好", "session_id": session_id})
        elif operation == "read":
            response = browser.get(f"{path}/messages")
        else:
            response = browser.delete(path)
        after = _row(kb_settings, session_id)

        if sample in _FRESH:
            assert response.status_code == 409, response.text
            assert after == before
            return
        assert response.status_code == (204 if operation == "delete" else 200), response.text
        if operation == "resume":
            assert "event: done" in response.text
            assert after["updated_at"] > before["updated_at"]
        if operation == "read":
            assert after["updated_at"] == before["updated_at"]
        assert after["state"] == ("deleted" if operation == "delete" else "ready")
        assert after["active_request_id"] is after["lease_expires_at"] is None


def test_takeover_fences_previous_request_after_waiting_for_row_lock(kb_settings, owner) -> None:
    service = _service(kb_settings, lease_ttl_seconds=2)
    stale = service.begin(owner, "问题", None)
    session_id = stale.session_id
    _set_lease(kb_settings, session_id, _EXPIRED[0])
    database_url = kb_settings.database_url
    with ThreadPoolExecutor(max_workers=1) as executor, connect(database_url) as lock_conn:
        lock_conn.execute(
            f'SELECT 1 FROM "{kb_settings.schema}".chat_sessions WHERE session_id = %s FOR UPDATE',
            (session_id,),
        )
        future = executor.submit(service.begin, owner, "续问", session_id)
        with connect(database_url) as observer:
            started_by = time.monotonic() + 5
            while not observer.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                "WHERE pid <> pg_backend_pid() AND wait_event_type = 'Lock' "
                "AND query LIKE %s AND query LIKE %s)",
                (f'%"{kb_settings.schema}".chat_sessions%', "%FOR UPDATE%"),
            ).fetchone()[0]:
                assert time.monotonic() < started_by, "续问没有等到行锁"
                observer.commit()
                time.sleep(0.01)
        time.sleep(2.2)
        lock_conn.commit()
        current = future.result(timeout=5)

    before = _row(kb_settings, session_id)
    assert before["active_request_id"] == current.request_id != stale.request_id
    assert before["lease_expires_at"] - before["updated_at"] == timedelta(seconds=2)
    with pytest.raises(ConflictError):
        service.begin(owner, "同时续问", session_id)
    service.release(stale, started=True)
    assert _row(kb_settings, session_id) == before


@pytest.mark.parametrize("state", ["deleting", "deleted", "ready", "running"])
def test_read_revalidates_state_after_expired_snapshot(
    kb_settings, owner, monkeypatch, state
) -> None:
    service = _service(kb_settings)
    running = service.begin(owner, "问题", None)
    _set_lease(kb_settings, running.session_id, _EXPIRED[0])
    visible_row = service._visible_row

    def transition_after_snapshot(*args, **kwargs):
        snapshot = visible_row(*args, **kwargs)
        if state == "running":
            service.begin(owner, "已经接管", running.session_id)
        else:
            with connect(kb_settings.database_url) as conn:
                conn.execute(
                    f'UPDATE "{kb_settings.schema}".chat_sessions '
                    "SET state = %s, active_request_id = NULL, lease_expires_at = NULL",
                    (state,),
                )
        return snapshot

    monkeypatch.setattr(service, "_visible_row", transition_after_snapshot)
    if state == "ready":
        assert service.authorize_read(owner, running.session_id).session_id == running.session_id
    else:
        error = ConflictError if state == "running" else NotFoundError
        with pytest.raises(error):
            service.authorize_read(owner, running.session_id)


def test_ready_history_read_does_not_wait_on_row_lock(kb_settings, owner) -> None:
    service = _service(kb_settings)
    chat = service.begin(owner, "问题", None)
    service.release(chat, started=True)

    with ThreadPoolExecutor(max_workers=1) as executor, connect(kb_settings.database_url) as conn:
        conn.execute(
            f'SELECT 1 FROM "{kb_settings.schema}".chat_sessions WHERE session_id = %s FOR UPDATE',
            (chat.session_id,),
        )
        authorized = executor.submit(service.authorize_read, owner, chat.session_id).result(
            timeout=2
        )
        assert authorized.session_id == chat.session_id


@pytest.mark.parametrize("operation", ["resume", "read", "delete"])
def test_recovery_does_not_authorize_when_update_matches_no_row(
    kb_settings, owner, operation
) -> None:
    service = _service(kb_settings)
    chat = service.begin(owner, "问题", None)
    _set_lease(kb_settings, chat.session_id, _EXPIRED[0])
    before = _row(kb_settings, chat.session_id)
    with connect(kb_settings.database_url) as conn:
        conn.execute(
            f'CREATE FUNCTION "{kb_settings.schema}".skip_update() RETURNS trigger '
            "LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END; $$"
        )
        conn.execute(
            f'CREATE TRIGGER skip_update BEFORE UPDATE ON "{kb_settings.schema}".chat_sessions '
            f'FOR EACH ROW EXECUTE FUNCTION "{kb_settings.schema}".skip_update()'
        )

    with pytest.raises(ConflictError):
        if operation == "resume":
            service.begin(owner, "续问", chat.session_id)
        elif operation == "read":
            service.authorize_read(owner, chat.session_id)
        else:
            service.begin_delete(owner, chat.session_id)
    assert _row(kb_settings, chat.session_id) == before


def test_batch_heartbeat_preserves_activity_order_and_release(
    kb_settings, owner, monkeypatch
) -> None:
    keeper = LeaseKeeper(
        kb_settings.database_url,
        kb_settings.schema,
        lease_ttl_seconds=2,
        heartbeat_interval_seconds=1,
        lease_max_seconds=10,
    )
    service = _service(kb_settings, lease_ttl_seconds=2, lease_keeper=keeper)
    register = keeper.register
    registered = []
    heartbeats = threading.Event()
    renewal_connections = []

    def observe_register(session_id, request_id):
        row = _row(kb_settings, session_id)
        assert row["state"] == "running" and row["active_request_id"] == request_id
        assert row["lease_expires_at"] is not None
        register(session_id, request_id)
        registered.append((session_id, request_id))

    def observe_connect(url, **kwargs):
        renewal_connections.append(kwargs)
        return connect_lease_db(url, **kwargs)

    def observe_renew():
        renew()
        heartbeats.set()

    connect_lease_db = chat_sessions.connect_lease_db
    renew = keeper._renew_active
    monkeypatch.setattr(keeper, "register", observe_register)
    monkeypatch.setattr(chat_sessions, "connect_lease_db", observe_connect)
    monkeypatch.setattr(keeper, "_renew_active", observe_renew)

    first = service.begin(owner, "旧会话", None)
    second = service.begin(owner, "新会话", None)
    assert registered == [(c.session_id, c.request_id) for c in (first, second)]
    before = [_row(kb_settings, c.session_id) for c in (first, second)]
    order = service.list_visible(owner, 10)
    assert [row["session_id"] for row in order] == [second.session_id, first.session_id]
    keeper.start()
    try:
        assert heartbeats.wait(timeout=4)
        assert len(renewal_connections) == 1
        for old in before:
            row = _row(kb_settings, old["session_id"])
            assert row["lease_expires_at"] > old["lease_expires_at"]
            assert row["updated_at"] == old["updated_at"]
        assert service.list_visible(owner, 10) == order

        service.release(first, started=True)
        row = _row(kb_settings, first.session_id)
        assert row["state"] == "ready"
        assert row["active_request_id"] is row["lease_expires_at"] is None
        assert (first.session_id, first.request_id) not in keeper._active
        next_chat = service.begin(owner, "继续", first.session_id)
        assert registered[-1] == (next_chat.session_id, next_chat.request_id)
    finally:
        keeper.stop()


@pytest.mark.parametrize("delay_at", ["snapshot", "connection", "previous_update"])
def test_heartbeat_rechecks_hard_deadline(kb_settings, owner, monkeypatch, delay_at) -> None:
    class Clock:
        value = 100.0

        def monotonic(self):
            return self.value

    clock = Clock()
    monkeypatch.setattr(chat_sessions, "time", clock)
    keeper = LeaseKeeper(
        kb_settings.database_url,
        kb_settings.schema,
        lease_ttl_seconds=2,
        heartbeat_interval_seconds=1,
        lease_max_seconds=2,
    )
    service = _service(kb_settings, lease_ttl_seconds=2, lease_keeper=keeper)
    first = service.begin(owner, "第一条", None)
    second = service.begin(owner, "第二条", None)
    before = _row(kb_settings, second.session_id)
    connect_lease_db = chat_sessions.connect_lease_db

    def delayed_connect(*args, **kwargs):
        conn = connect_lease_db(*args, **kwargs)
        execute = conn.execute

        def execute_then_advance_clock(query, params):
            result = execute(query, params)
            clock.value = 102.0
            return result

        if delay_at == "connection":
            clock.value = 102.0
        monkeypatch.setattr(conn, "execute", execute_then_advance_clock)
        return conn

    if delay_at == "snapshot":
        clock.value = 102.0
    monkeypatch.setattr(chat_sessions, "connect_lease_db", delayed_connect)
    keeper._renew_active()
    assert _row(kb_settings, second.session_id) == before
    assert (second.session_id, second.request_id) not in keeper._active
    keeper._renew_active()
    assert (first.session_id, first.request_id) not in keeper._active

    _set_lease(kb_settings, second.session_id, _EXPIRED[0])
    takeover = service.begin(owner, "接管", second.session_id)
    assert takeover.request_id != second.request_id


def test_heartbeat_caps_lease_at_remaining_hard_deadline(kb_settings, owner, monkeypatch) -> None:
    keeper = LeaseKeeper(
        kb_settings.database_url,
        kb_settings.schema,
        lease_ttl_seconds=60,
        heartbeat_interval_seconds=15,
        lease_max_seconds=60,
    )
    service = _service(kb_settings, lease_keeper=keeper)
    chat = service.begin(owner, "问题", None)
    _set_lease(kb_settings, chat.session_id, _EXPIRED[0])
    key = (chat.session_id, chat.request_id)
    monotonic_deadline, _ = keeper._active[key]
    hard_deadline_at = datetime.now(UTC) + timedelta(seconds=5)
    keeper._active[key] = (monotonic_deadline, hard_deadline_at)
    keeper._renew_active()
    renewed = _row(kb_settings, chat.session_id)["lease_expires_at"]
    assert renewed == hard_deadline_at


@pytest.mark.parametrize("startup_fails", [False, True])
def test_lifespan_recovers_once_and_stops_keeper(
    kb_settings, owner, monkeypatch, caplog, startup_fails
) -> None:
    service = _service(kb_settings)
    stale = service.begin(owner, "过期", None)
    live = service.begin(owner, "有效", None)
    _set_lease(kb_settings, stale.session_id, _EXPIRED[0])
    before = _row(kb_settings, live.session_id)

    app = create_app(kb_settings)
    db_pool = open_db_pool(kb_settings.database_url, max_size=2, timeout=5)
    monkeypatch.setattr("api.admin.app.open_db_pool", lambda *args, **kwargs: db_pool)
    started = []
    start = LeaseKeeper.start

    def record_start(keeper):
        start(keeper)
        started.append(keeper._thread)

    monkeypatch.setattr(LeaseKeeper, "start", record_start)
    if startup_fails:

        def fail_vector_store(*args, **kwargs):
            raise RuntimeError("startup failure")

        monkeypatch.setattr("api.admin.app.build_vector_store", fail_vector_store)
    with caplog.at_level(logging.INFO, logger="uvicorn.error.api.admin.app"):
        if startup_fails:
            with pytest.raises(RuntimeError, match="startup failure"), TestClient(app):
                pytest.fail("异常启动进入了应用")
        else:
            with TestClient(app) as client:
                assert len(started) == 1 and started[0].is_alive()
                browser = BrowserClient(client)
                assert browser.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
                assert browser.get("/chat/sessions").status_code == 200
                assert browser.get("/chat/sessions").status_code == 200
                assert app.state.lease_keeper._thread is started[0]

    assert len(started) == 1 and not started[0].is_alive()
    assert app.state.lease_keeper._thread is None
    messages = [r.getMessage() for r in caplog.records if "启动时回收过期会话租约" in r.message]
    assert messages == ["启动时回收过期会话租约 1 条"]
    recovered = _row(kb_settings, stale.session_id)
    assert recovered["state"] == "ready"
    assert recovered["active_request_id"] is recovered["lease_expires_at"] is None
    assert _row(kb_settings, live.session_id) == before
    assert db_pool.closed


def test_stop_retains_live_thread_and_registrations_after_join_timeout(
    kb_settings, owner, monkeypatch, caplog
) -> None:
    keeper = LeaseKeeper(kb_settings.database_url, kb_settings.schema)
    service = _service(kb_settings, lease_keeper=keeper)
    chat = service.begin(owner, "问题", None)
    proceed = threading.Event()
    running = threading.Event()

    def wait_for_release():
        running.set()
        proceed.wait(timeout=5)

    monkeypatch.setattr(keeper, "_run", wait_for_release)
    keeper.start()
    thread = keeper._thread
    assert thread is not None
    try:
        assert running.wait(timeout=2)
        with monkeypatch.context() as patch:
            patch.setattr(thread, "join", lambda timeout: None)
            keeper.stop()
        assert keeper._thread is thread and thread.is_alive()
        assert (chat.session_id, chat.request_id) in keeper._active
        assert "会话租约心跳线程未在超时前退出" in caplog.text
    finally:
        proceed.set()
        keeper.stop()
    assert not thread.is_alive()
    assert keeper._thread is None and not keeper._active


def test_heartbeat_rejects_sql_sent_after_hard_deadline(kb_settings, owner, monkeypatch):
    keeper = LeaseKeeper(
        kb_settings.database_url,
        kb_settings.schema,
        lease_ttl_seconds=2,
        lease_max_seconds=2,
    )
    chat = _service(kb_settings, lease_keeper=keeper).begin(owner, "问题", None)
    _set_lease(kb_settings, chat.session_id, _EXPIRED[0])
    before = _row(kb_settings, chat.session_id)
    connect_lease_db = chat_sessions.connect_lease_db
    sent = threading.Event()

    def delay_send(*args, **kwargs):
        conn = connect_lease_db(*args, **kwargs)
        execute = conn.execute

        def execute_after_deadline(query, params):
            with connect(kb_settings.database_url) as clock_conn:
                clock_conn.execute("SELECT pg_sleep(2.1)")
            result = execute(query, params)
            sent.set()
            return result

        monkeypatch.setattr(conn, "execute", execute_after_deadline)
        return conn

    monkeypatch.setattr(chat_sessions, "connect_lease_db", delay_send)
    keeper._renew_active()
    assert sent.is_set()
    assert _row(kb_settings, chat.session_id) == before


def test_locked_session_does_not_abort_other_renewals(kb_settings, owner, caplog):
    keeper = LeaseKeeper(kb_settings.database_url, kb_settings.schema)
    service = _service(kb_settings, lease_keeper=keeper)
    sessions = [service.begin(owner, f"问题 {i}", None) for i in range(3)]
    for chat in sessions:
        _set_lease(kb_settings, chat.session_id, _EXPIRED[0])
    first, locked, last = sessions
    before = _row(kb_settings, locked.session_id)
    with connect(kb_settings.database_url) as lock_conn:
        lock_conn.execute(
            f'SELECT 1 FROM "{kb_settings.schema}".chat_sessions WHERE session_id = %s FOR UPDATE',
            (locked.session_id,),
        )
        keeper._renew_active()
    assert "statement timeout" in caplog.text
    assert _row(kb_settings, locked.session_id) == before
    for chat in (first, last):
        renewed = _row(kb_settings, chat.session_id)
        assert renewed["lease_expires_at"] > before["lease_expires_at"]
        assert renewed["active_request_id"] == chat.request_id
        with pytest.raises(ConflictError):
            service.begin(owner, "不能接管", chat.session_id)


@pytest.fixture
def stalled_lease_connection(kb_settings, monkeypatch):
    address = conninfo.conninfo_to_dict(kb_settings.database_url)
    host = address.get("host", "/tmp")
    hostaddr = address.get("hostaddr", host)
    port = int(address.get("port", "5432"))
    pause = threading.Event()
    stalled = threading.Event()
    finish = threading.Event()

    class Proxy(socketserver.BaseRequestHandler):
        def handle(self):
            if hostaddr.startswith("/"):
                upstream = socket.socket(socket.AF_UNIX)
                upstream.connect(f"{hostaddr}/.s.PGSQL.{port}")
            else:
                upstream = socket.create_connection((hostaddr, port), timeout=2)
            with upstream:
                peers = {self.request: upstream, upstream: self.request}
                while not finish.is_set():
                    readable, _, _ = select.select(list(peers), [], [], 0.1)
                    for source in readable:
                        data = source.recv(65536)
                        if not data:
                            return
                        if source is upstream and pause.is_set():
                            stalled.set()
                        else:
                            peers[source].sendall(data)

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Proxy) as proxy:
        thread = threading.Thread(target=proxy.serve_forever)
        thread.start()
        proxy_url = conninfo.make_conninfo(
            kb_settings.database_url,
            host="127.0.0.1",
            hostaddr="127.0.0.1",
            port=proxy.server_address[1],
            sslmode="disable",
            gssencmode="disable",
        )
        connect_lease_db = chat_sessions.connect_lease_db

        def connect_then_stall(*args, **kwargs):
            conn = connect_lease_db(*args, **kwargs)
            if not stalled.is_set():
                pause.set()
            return conn

        monkeypatch.setattr(chat_sessions, "connect_lease_db", connect_then_stall)
        try:
            yield proxy_url, stalled, pause
        finally:
            finish.set()
            proxy.shutdown()
            thread.join(timeout=2)


@pytest.mark.parametrize("stop_while_stalled", [True, False])
def test_heartbeat_socket_wait_is_interruptible_and_bounded(
    kb_settings, owner, stalled_lease_connection, monkeypatch, stop_while_stalled
):
    proxy_url, stalled, pause = stalled_lease_connection
    keeper = LeaseKeeper(proxy_url, kb_settings.schema, heartbeat_interval_seconds=1)
    service = _service(kb_settings, lease_keeper=keeper)
    chat = service.begin(owner, "问题", None)
    first_cycle_finished = threading.Event()
    next_cycle_finished = threading.Event()
    renew = keeper._renew_active

    def observe_cycle():
        try:
            renew()
        finally:
            if first_cycle_finished.is_set():
                next_cycle_finished.set()
            else:
                first_cycle_finished.set()

    monkeypatch.setattr(keeper, "_renew_active", observe_cycle)
    keeper.start()
    thread = keeper._thread
    try:
        assert stalled.wait(timeout=4)
        if stop_while_stalled:
            before_stop = time.monotonic()
            keeper.stop()
            assert not thread.is_alive()
            assert time.monotonic() - before_stop < 2
        else:
            _set_lease(kb_settings, chat.session_id, _EXPIRED[0])
            assert first_cycle_finished.wait(timeout=5)
            pause.clear()
            assert next_cycle_finished.wait(timeout=5)
            with pytest.raises(ConflictError):
                service.begin(owner, "不能接管", chat.session_id)
    finally:
        keeper.stop()


def test_chat_http_registers_renews_and_unregisters_app_keeper(kb_settings, owner, monkeypatch):
    settings = replace(
        kb_settings, chat_session_heartbeat_interval_seconds=1, chat_session_lease_ttl_seconds=4
    )
    in_chat = threading.Event()
    finish_chat = threading.Event()

    class HeldChat(FakeChat):
        async def acomplete(self, *args, **kwargs):
            in_chat.set()
            assert await asyncio.to_thread(finish_chat.wait, 8)
            return await super().acomplete(*args, **kwargs)

    app = create_app(
        settings,
        chat_factory=lambda _: HeldChat(intent="chitchat"),
        embedder_factory=lambda _: FakeEmbedder(),
    )
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as executor:
        keeper = app.state.lease_keeper
        registered = []
        unregistered = []
        register, unregister = keeper.register, keeper.unregister

        def record_register(session_id, request_id):
            register(session_id, request_id)
            registered.append((session_id, request_id, _row(settings, session_id)))

        def record_unregister(session_id, request_id):
            unregister(session_id, request_id)
            unregistered.append((session_id, request_id))

        monkeypatch.setattr(keeper, "register", record_register)
        monkeypatch.setattr(keeper, "unregister", record_unregister)
        browser = BrowserClient(client)
        assert browser.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        request = executor.submit(browser.post, "/chat", json={"question": "测试问候"})
        try:
            assert in_chat.wait(timeout=4)
            assert len(registered) == 1
            session_id, request_id, initial = registered[0]
            assert initial["state"] == "running" and initial["active_request_id"] == request_id
            assert (session_id, request_id) in keeper._active
            deadline = time.monotonic() + 4
            while True:
                active = _row(settings, session_id)
                if active["lease_expires_at"] > initial["lease_expires_at"]:
                    break
                assert time.monotonic() < deadline, "等待应用心跳续租超时"
                time.sleep(0.05)
            assert active["updated_at"] == initial["updated_at"]
        finally:
            finish_chat.set()
        response = request.result(timeout=5)
        assert response.status_code == 200 and "event: done" in response.text
        assert unregistered == [(session_id, request_id)]
        assert (session_id, request_id) not in keeper._active
        released = _row(settings, session_id)
        assert released["state"] == "ready"
        assert released["active_request_id"] is released["lease_expires_at"] is None
