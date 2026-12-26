"""离线裁剪个人会话的历史 checkpoint。"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from typing import Any

from langgraph.checkpoint.serde.types import TASKS
from psycopg import AsyncConnection, sql
from psycopg.errors import DeadlockDetected, SerializationFailure

from rag_agent.agent.authorized import PERSONAL_THREAD_PREFIX
from rag_agent.agent.checkpoints import aopen_checkpointer
from rag_agent.config.settings import load_settings
from rag_agent.infrastructure.schema_bind import validate_schema_name


async def _candidate_counts(
    conn: AsyncConnection, schema: str, thread_ids: Sequence[str]
) -> dict[str, tuple[int, int]]:
    ident = sql.Identifier(schema)
    if thread_ids:
        scope = sql.SQL("c.thread_id = ANY(%s) AND s.state IS DISTINCT FROM 'running'")
        params = (list(thread_ids),)
    else:
        scope = sql.SQL("s.state <> 'running'")
        params = ()
    # keep_latest 按 namespace 保留头节点，旧版 pending sends 仍可能依赖父节点。
    # 一次性子图调用由根 checkpoint 管理，只有持久子图独立保留其头节点。
    rows = await conn.execute(
        sql.SQL(
            """
            WITH heads AS (
                SELECT DISTINCT ON (c.thread_id, c.checkpoint_ns)
                    c.thread_id, c.checkpoint_ns, c.checkpoint_id,
                    c.metadata -> 'parents' ->> '' AS root_id,
                    COUNT(*) OVER (PARTITION BY c.thread_id, c.checkpoint_ns) AS total,
                    CASE WHEN (c.checkpoint ->> 'v')::int < 4 AND EXISTS (
                        SELECT 1 FROM {schema}.checkpoint_writes w
                        WHERE w.thread_id = c.thread_id AND w.checkpoint_ns = c.checkpoint_ns
                          AND w.checkpoint_id = c.parent_checkpoint_id AND w.channel = {tasks}
                    ) THEN c.parent_checkpoint_id END AS sends_parent
                FROM {schema}.checkpoints c
                LEFT JOIN {schema}.chat_sessions s ON c.thread_id = 'chat:v1:' || s.session_id
                WHERE {scope}
                ORDER BY c.thread_id, c.checkpoint_ns, c.checkpoint_id DESC
            ), counts AS (
                SELECT h.thread_id, h.total,
                    CASE WHEN strpos(h.checkpoint_ns, ':') > 0
                              AND h.root_id IS DISTINCT FROM root.checkpoint_id
                              AND h.root_id IS DISTINCT FROM root.sends_parent
                              AND EXISTS (
                                  SELECT 1 FROM {schema}.checkpoints saved
                                  WHERE saved.thread_id = h.thread_id AND saved.checkpoint_ns = ''
                                    AND saved.checkpoint_id = h.root_id
                              ) THEN 0
                         WHEN EXISTS (
                             SELECT 1 FROM {schema}.checkpoints parent
                             WHERE parent.thread_id = h.thread_id
                               AND parent.checkpoint_ns = h.checkpoint_ns
                               AND parent.checkpoint_id = h.sends_parent
                               AND parent.checkpoint_id <> h.checkpoint_id
                         ) THEN 2
                         ELSE 1 END AS keep
                FROM heads h LEFT JOIN heads root
                    ON root.thread_id = h.thread_id AND root.checkpoint_ns = ''
            )
            SELECT thread_id, SUM(total)::bigint, SUM(keep)
            FROM counts
            GROUP BY thread_id
            HAVING SUM(total - keep) > 0
            ORDER BY thread_id
            """
        ).format(schema=ident, scope=scope, tasks=sql.Literal(TASKS)),
        params,
    )
    return {thread: (total, keep) for thread, total, keep in await rows.fetchall()}


async def collect_prune_candidates(
    database_url: str, schema: str, thread_ids: Sequence[str] = ()
) -> dict[str, Any]:
    validate_schema_name(schema)
    async with await AsyncConnection.connect(database_url) as conn:
        tables = await conn.execute(
            "SELECT to_regclass(%s), to_regclass(%s)",
            (f'"{schema}".chat_sessions', f'"{schema}".checkpoints'),
        )
        chat_sessions, checkpoints = await tables.fetchone()
        counts = (
            await _candidate_counts(conn, schema, thread_ids)
            if chat_sessions is not None and checkpoints is not None
            else {}
        )
    requested = list(dict.fromkeys(thread_ids))
    candidates = [thread for thread in requested if thread in counts] if requested else list(counts)
    total = sum(count for count, _ in counts.values())
    keep = sum(heads for _, heads in counts.values())
    return {
        "schema": schema,
        "threads": candidates,
        "skipped": [thread for thread in requested if thread not in counts],
        "counts": {thread: count for thread, (count, _) in counts.items()},
        "total_checkpoints": total,
        "delete_checkpoints": total - keep,
        "keep_checkpoints": keep,
    }


async def aprune_batches(
    database_url: str, schema: str, threads: Sequence[str], batch_size: int, max_retries: int
) -> dict[str, Any]:
    cleaned = failed = 0
    skipped: list[str] = []
    if not threads:
        return {"cleaned": cleaned, "failed": failed, "skipped": skipped}

    pool, saver = await aopen_checkpointer(database_url, schema, max_size=1)
    # aprune 自己开启 REPEATABLE READ 事务。用另一连接持有会话行锁，
    # 与 begin/resume 串行化，并保证整批裁剪结束前会话无法进入 running。
    lock_sessions = sql.SQL(
        "SELECT session_id FROM {}.chat_sessions "
        "WHERE session_id = ANY(%s) ORDER BY session_id FOR UPDATE"
    ).format(sql.Identifier(schema))
    try:
        async with await AsyncConnection.connect(database_url, autocommit=True) as conn:
            for start in range(0, len(threads), batch_size):
                batch = list(threads[start : start + batch_size])
                session_ids = [
                    thread.removeprefix(PERSONAL_THREAD_PREFIX)
                    for thread in batch
                    if thread.startswith(PERSONAL_THREAD_PREFIX)
                ]
                async with conn.transaction():
                    await conn.execute(lock_sessions, (session_ids,))
                    counts = await _candidate_counts(conn, schema, batch)
                    eligible = [thread for thread in batch if thread in counts]
                    skipped.extend(thread for thread in batch if thread not in counts)
                    if not eligible:
                        continue
                    for attempt in range(max_retries + 1):
                        try:
                            await saver.aprune(eligible, strategy="keep_latest")
                        except (SerializationFailure, DeadlockDetected):
                            if attempt == max_retries:
                                failed += len(eligible)
                            else:
                                await asyncio.sleep(0.05 * (attempt + 1))
                        else:
                            cleaned += len(eligible)
                            break
    finally:
        await pool.close()
    return {"cleaned": cleaned, "failed": failed, "skipped": skipped}


async def _run(args: argparse.Namespace) -> int:
    schema, database_url = args.schema, args.database_url
    if schema is None or database_url is None:
        settings = load_settings()
        if schema is None:
            schema = settings.schema
        if database_url is None:
            database_url = settings.database_url
    report = await collect_prune_candidates(database_url, schema, args.thread_id)
    if getattr(args, "".join(("dry", "_", "run"))):
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    result = await aprune_batches(
        database_url, schema, report["threads"], args.batch_size, args.max_retries
    )
    result["skipped"] = report["skipped"] + result["skipped"]
    report.update(result)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 1 if result["failed"] else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--schema")
    parser.add_argument("--database-url")
    parser.add_argument("--thread-id", action="append", default=[])
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("".join(("--", "dry", "-", "run")), action="store_true")
    args = parser.parse_args(argv)
    if args.batch_size < 1 or args.max_retries < 0:
        parser.error("batch-size 必须大于 0，max-retries 不能小于 0")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
