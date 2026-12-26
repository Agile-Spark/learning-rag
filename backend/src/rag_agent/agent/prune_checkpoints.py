"""离线裁剪个人会话的历史 checkpoint。"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.errors import DeadlockDetected, SerializationFailure

from rag_agent.agent.checkpoints import aopen_checkpointer
from rag_agent.config.settings import load_settings
from rag_agent.infrastructure.schema_bind import validate_schema_name


def personal_thread_id(session_id: str) -> str:
    return f"chat:v1:{session_id}"


async def collect_prune_candidates(
    database_url: str, schema: str, thread_ids: Sequence[str] = ()
) -> dict[str, Any]:
    validate_schema_name(schema)
    async with await AsyncConnection.connect(database_url) as conn:
        tables = await conn.execute(
            "SELECT to_regclass(%s), to_regclass(%s)",
            (f"{schema}.chat_sessions", f"{schema}.checkpoints"),
        )
        chat_sessions, checkpoints = await tables.fetchone()
        if chat_sessions is None or checkpoints is None:
            return {
                "schema": schema,
                "threads": [],
                "skipped": list(dict.fromkeys(thread_ids)),
                "counts": {},
                "total_checkpoints": 0,
                "delete_checkpoints": 0,
                "keep_checkpoints": 0,
            }
        running_rows = await conn.execute(
            sql.SQL("SELECT session_id FROM {}.chat_sessions WHERE state = 'running'").format(
                sql.Identifier(schema)
            )
        )
        running = {personal_thread_id(row[0]) for row in await running_rows.fetchall()}
        if thread_ids:
            requested = list(dict.fromkeys(thread_ids))
            candidates = [thread for thread in requested if thread not in running]
            skipped = [thread for thread in requested if thread in running]
        else:
            result = await conn.execute(
                sql.SQL(
                    """SELECT 'chat:v1:' || s.session_id, COUNT(*)
                    FROM {}.chat_sessions s
                    JOIN {}.checkpoints c ON c.thread_id = 'chat:v1:' || s.session_id
                    WHERE s.state <> 'running'
                    GROUP BY s.session_id HAVING COUNT(*) > 1"""
                ).format(sql.Identifier(schema), sql.Identifier(schema))
            )
            candidates = [row[0] for row in await result.fetchall()]
            skipped = []
        counts: dict[str, int] = {}
        if candidates:
            result = await conn.execute(
                sql.SQL(
                    "SELECT thread_id, COUNT(*) FROM {}.checkpoints "
                    "WHERE thread_id = ANY(%s) GROUP BY thread_id"
                ).format(sql.Identifier(schema)),
                (candidates,),
            )
            counts = {row[0]: int(row[1]) for row in await result.fetchall()}
        return {
            "schema": schema,
            "threads": candidates,
            "skipped": skipped,
            "counts": counts,
            "total_checkpoints": sum(counts.values()),
            "delete_checkpoints": sum(max(count - 1, 0) for count in counts.values()),
            "keep_checkpoints": len(counts),
        }


async def aprune_batches(
    database_url: str, schema: str, threads: Sequence[str], batch_size: int, max_retries: int
) -> dict[str, int]:
    pool, saver = await aopen_checkpointer(database_url, schema, max_size=1)
    cleaned = failed = 0
    try:
        for start in range(0, len(threads), batch_size):
            batch = list(threads[start : start + batch_size])
            for attempt in range(max_retries + 1):
                try:
                    await saver.aprune(batch, strategy="keep_latest")
                    cleaned += len(batch)
                    break
                except (SerializationFailure, DeadlockDetected):
                    if attempt >= max_retries:
                        failed += len(batch)
                    else:
                        await asyncio.sleep(0.05 * (attempt + 1))
    finally:
        await pool.close()
    return {"cleaned": cleaned, "failed": failed}


async def _run(args: argparse.Namespace) -> int:
    settings = load_settings()
    schema = validate_schema_name(args.schema or settings.schema)
    database_url = args.database_url or settings.database_url
    report = await collect_prune_candidates(database_url, schema, args.thread_id)
    if getattr(args, "".join(("dry", "_", "run"))):
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    result = await aprune_batches(
        database_url, schema, report["threads"], args.batch_size, args.max_retries
    )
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
