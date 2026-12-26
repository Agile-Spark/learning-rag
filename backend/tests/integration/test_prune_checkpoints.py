from __future__ import annotations

import asyncio
import json
import sys
from uuid import UUID, uuid4

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.types import TASKS
from psycopg import sql
from psycopg.errors import DeadlockDetected, LockNotAvailable, SerializationFailure
from tests.integration.conftest import ADMIN_PASSWORD, ADMIN_USER

from rag_agent.agent.chat_sessions import ChatSessionService
from rag_agent.agent.checkpoints import aopen_checkpointer
from rag_agent.agent.prune_checkpoints import aprune_batches, collect_prune_candidates
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.migrate import migrate
from rag_agent.infrastructure.db.schema import drop_schema

pytestmark = pytest.mark.integration


async def test_prune_dry_run_does_not_create_checkpoint_tables(
    database_url: str, temp_schema: str
) -> None:
    with connect(database_url) as conn:
        assert conn.execute(
            "SELECT to_regclass(%s)", (f"{temp_schema}.checkpoints",)
        ).fetchone() == (None,)

    report = await collect_prune_candidates(database_url, temp_schema)

    assert report["threads"] == []
    assert report["total_checkpoints"] == 0
    with connect(database_url) as conn:
        assert conn.execute(
            "SELECT to_regclass(%s)", (f"{temp_schema}.checkpoints",)
        ).fetchone() == (None,)


async def _seed_checkpoints(database_url, schema, thread_id, namespaces):
    pool, saver = await aopen_checkpointer(database_url, schema)
    try:
        for namespace, count in namespaces.items():
            config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": namespace}}
            for _ in range(count):
                config = await saver.aput(config, empty_checkpoint(), {}, {})
    finally:
        await pool.close()


def _checkpoint_counts(database_url, schema):
    with connect(database_url) as conn:
        return conn.execute(
            sql.SQL(
                "SELECT thread_id, checkpoint_ns, count(*) FROM {}.checkpoints "
                "GROUP BY thread_id, checkpoint_ns ORDER BY thread_id, checkpoint_ns"
            ).format(sql.Identifier(schema))
        ).fetchall()


async def test_prune_rechecks_running_and_locks_ready_session(
    database_url: str, temp_schema: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = UUID(
        bootstrap_admin(database_url, temp_schema, username=ADMIN_USER, password=ADMIN_PASSWORD)
    )
    service = ChatSessionService(database_url, temp_schema)
    raced = service.begin(owner, "会话一", None)
    ready = service.begin(owner, "会话二", None)
    for session in (raced, ready):
        assert service.release(session, started=True)
        await _seed_checkpoints(database_url, temp_schema, session.thread_id, {"": 2})

    report = await collect_prune_candidates(database_url, temp_schema)
    assert set(report["threads"]) == {raced.thread_id, ready.thread_id}
    active = service.begin(owner, "重新开始", raced.session_id)
    real_prune = AsyncPostgresSaver.aprune
    conflicts = iter((SerializationFailure, DeadlockDetected, None))

    async def observe_locks(saver, threads, *, strategy):
        assert threads == [ready.thread_id]
        assert strategy == "keep_latest"
        with connect(database_url) as conn, pytest.raises(LockNotAvailable):
            conn.execute(
                sql.SQL(
                    "SELECT session_id FROM {}.chat_sessions "
                    "WHERE session_id = %s FOR UPDATE NOWAIT"
                ).format(sql.Identifier(temp_schema)),
                (ready.session_id,),
            )
        error = next(conflicts)
        if error is not None:
            raise error("模拟并发冲突")
        await real_prune(saver, threads, strategy=strategy)

    monkeypatch.setattr(AsyncPostgresSaver, "aprune", observe_locks)
    try:
        result = await aprune_batches(database_url, temp_schema, report["threads"], 50, 2)
        assert result == {"cleaned": 1, "failed": 0, "skipped": [raced.thread_id]}
        assert set(_checkpoint_counts(database_url, temp_schema)) == {
            (raced.thread_id, "", 2),
            (ready.thread_id, "", 1),
        }
        assert (await collect_prune_candidates(database_url, temp_schema))["threads"] == []
    finally:
        assert service.release(active, started=True)


async def test_prune_cli_explicit_config_mixed_case_and_namespace_counts(database_url: str) -> None:
    schema = f"ingest_test_Mixed_{uuid4().hex[:12]}"
    with connect(database_url) as conn:
        migrate(conn, schema)

    async def cli(*options):
        cmd = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "rag_agent.agent.prune_checkpoints",
            "--database-url",
            database_url,
            "--schema",
            schema,
            "--thread-id",
            "orphan",
            "--thread-id",
            "singleton-namespaces",
            "--thread-id",
            "history",
            *options,
            env={},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await cmd.communicate()
        assert cmd.returncode == 0, err.decode()
        return json.loads(out)

    try:
        await _seed_checkpoints(database_url, schema, "history", {"": 3, "stable": 2, "single": 1})
        await _seed_checkpoints(database_url, schema, "singleton-namespaces", {"": 1, "stable": 1})
        before = _checkpoint_counts(database_url, schema)
        report = await cli("--dry-run")
        assert report == {
            "schema": schema,
            "threads": ["history"],
            "skipped": ["orphan", "singleton-namespaces"],
            "counts": {"history": 6},
            "total_checkpoints": 6,
            "delete_checkpoints": 3,
            "keep_checkpoints": 3,
        }
        assert _checkpoint_counts(database_url, schema) == before
        assert await cli() == {**report, "cleaned": 1, "failed": 0}
        after = _checkpoint_counts(database_url, schema)
        assert len(before) == len(after)
        assert all(count == 1 for _, _, count in after)
        assert (
            sum(row[2] for row in before) - sum(row[2] for row in after)
            == report["delete_checkpoints"]
        )
        again = await cli()
        assert (again["threads"], again["cleaned"], again["failed"]) == ([], 0, 0)
        assert again["skipped"] == ["orphan", "singleton-namespaces", "history"]
    finally:
        with connect(database_url) as conn:
            drop_schema(conn, schema)


async def test_prune_counts_legacy_pending_sends_and_retired_subgraph_calls(
    database_url: str, temp_schema: str
) -> None:
    pool, saver = await aopen_checkpointer(database_url, temp_schema)
    thread = "legacy-checkpoints"
    try:
        root = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
        oldest = await saver.aput(root, empty_checkpoint(), {}, {})
        parent = await saver.aput(oldest, empty_checkpoint(), {}, {})
        await saver.aput_writes(parent, [(TASKS, "legacy-send")], "legacy-task")
        head = empty_checkpoint()
        head["v"] = 3
        await saver.aput(parent, head, {}, {})

        for namespace, root_id in (
            ("subgraph:old-task", oldest["configurable"]["checkpoint_id"]),
            ("subgraph:current-task", parent["configurable"]["checkpoint_id"]),
        ):
            config = {"configurable": {"thread_id": thread, "checkpoint_ns": namespace}}
            metadata = {"parents": {"": root_id}}
            await saver.aput(config, empty_checkpoint(), metadata, {})
    finally:
        await pool.close()

    report = await collect_prune_candidates(database_url, temp_schema, [thread])
    assert report["threads"] == [thread]
    assert (report["delete_checkpoints"], report["keep_checkpoints"]) == (2, 3)
    assert await aprune_batches(database_url, temp_schema, [thread], 50, 0) == {
        "cleaned": 1,
        "failed": 0,
        "skipped": [],
    }
    assert _checkpoint_counts(database_url, temp_schema) == [
        (thread, "", 2),
        (thread, "subgraph:current-task", 1),
    ]
    assert (await collect_prune_candidates(database_url, temp_schema, [thread]))["threads"] == []
