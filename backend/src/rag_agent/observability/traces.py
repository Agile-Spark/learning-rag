"""Agent 执行轨迹的持久化：每次请求一行，steps 里是各节点的耗时、摘要与用量。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import sql

from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.schema_bind import validate_schema_name

# 看板按中国时区切日，和后台界面的「今天」一致
_TZ = ZoneInfo("Asia/Shanghai")

_USAGE_SELECT = """
    COALESCE(SUM((step->'usage'->>'prompt_tokens')::int), 0),
    COALESCE(SUM((step->'usage'->>'completion_tokens')::int), 0),
    COALESCE(SUM((step->'usage'->>'total_tokens')::int), 0),
    BOOL_OR(step ? 'usage'),
    BOOL_OR(COALESCE((step->'usage'->>'estimated')::boolean, false))
"""

_STEPS_LATERAL = """
    LEFT JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(t.steps) = 'array' THEN t.steps ELSE '[]'::jsonb END
    ) AS step ON true
"""


def _usage_fields(
    prompt: int, completion: int, total: int, recorded: bool | None, estimated: bool | None
) -> dict[str, Any]:
    return {
        "prompt_tokens": int(prompt or 0),
        "completion_tokens": int(completion or 0),
        "total_tokens": int(total or 0),
        "usage_recorded": bool(recorded),
        "estimated": bool(estimated),
    }


class TraceStore:
    def __init__(self, database_url: str, schema: str) -> None:
        validate_schema_name(schema)
        self._database_url = database_url
        self._schema = sql.Identifier(schema)

    def save(self, trace: dict[str, Any]) -> None:
        """写入一条轨迹。trace_id 已存在时覆盖（同一请求重复写入是幂等的）。"""
        with connect(self._database_url) as conn:
            conn.execute(
                sql.SQL(
                    """
                    INSERT INTO {}.agent_traces
                        (trace_id, request_id, session_id, user_id, question, intent,
                         status, answer, error, steps, latency_ms)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (trace_id) DO UPDATE SET
                        intent = EXCLUDED.intent, status = EXCLUDED.status,
                        answer = EXCLUDED.answer, error = EXCLUDED.error,
                        steps = EXCLUDED.steps, latency_ms = EXCLUDED.latency_ms
                    """
                ).format(self._schema),
                (
                    trace["trace_id"],
                    trace["request_id"],
                    trace["session_id"],
                    trace["user_id"],
                    trace["question"],
                    trace.get("intent"),
                    trace["status"],
                    trace.get("answer"),
                    trace.get("error"),
                    json.dumps(trace["steps"], ensure_ascii=False, default=str),
                    int(trace["latency_ms"]),
                ),
            )

    def list_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        """按最近活跃时间倒序列出会话；标题取会话里第一个问题（与 ChatGPT 的会话列表同理）。"""
        with connect(self._database_url) as conn:
            rows = conn.execute(
                sql.SQL(
                    """
                    SELECT t.session_id,
                           (array_agg(t.question ORDER BY t.created_at ASC))[1],
                           MIN(t.created_at), MAX(t.created_at), COUNT(DISTINCT t.trace_id),
                    """
                    + _USAGE_SELECT
                    + """
                    FROM {}.agent_traces t
                    """
                    + _STEPS_LATERAL
                    + """
                    GROUP BY t.session_id
                    ORDER BY MAX(t.created_at) DESC LIMIT %s
                    """
                ).format(self._schema),
                (limit,),
            ).fetchall()
        return [
            {
                "session_id": session_id,
                "title": title,
                "created_at": created.isoformat(),
                "updated_at": updated.isoformat(),
                "turns": turns,
                **_usage_fields(prompt, completion, total, recorded, estimated),
            }
            for (
                session_id,
                title,
                created,
                updated,
                turns,
                prompt,
                completion,
                total,
                recorded,
                estimated,
            ) in rows
        ]

    def session_usage(self, session_id: str) -> dict[str, Any]:
        """一个会话的用量：合计，以及按时间顺序的每一轮。"""
        with connect(self._database_url) as conn:
            rows = conn.execute(
                sql.SQL(
                    """
                    SELECT t.trace_id, t.question, t.created_at, t.latency_ms, t.status,
                    """
                    + _USAGE_SELECT
                    + """
                    FROM {}.agent_traces t
                    """
                    + _STEPS_LATERAL
                    + """
                    WHERE t.session_id = %s
                    GROUP BY t.trace_id
                    ORDER BY MIN(t.created_at) ASC
                    """
                ).format(self._schema),
                (session_id,),
            ).fetchall()
        turns = [
            {
                "trace_id": trace_id,
                "question": question,
                "created_at": created.isoformat(),
                "latency_ms": latency_ms,
                "status": status,
                **_usage_fields(prompt, completion, total, recorded, estimated),
            }
            for (
                trace_id,
                question,
                created,
                latency_ms,
                status,
                prompt,
                completion,
                total,
                recorded,
                estimated,
            ) in rows
        ]
        return {
            "session_id": session_id,
            "turns": turns,
            "prompt_tokens": sum(t["prompt_tokens"] for t in turns),
            "completion_tokens": sum(t["completion_tokens"] for t in turns),
            "total_tokens": sum(t["total_tokens"] for t in turns),
            "usage_recorded": any(t["usage_recorded"] for t in turns),
            "estimated": any(t["estimated"] for t in turns),
        }

    def usage_stats(self, days: int = 30) -> dict[str, Any]:
        """用量看板：全部合计、今天、近 7 天，以及最近若干天的按日序列。"""
        today = datetime.now(_TZ).date()
        start = today - timedelta(days=days - 1)
        with connect(self._database_url) as conn:
            totals = conn.execute(
                sql.SQL(
                    """
                    SELECT COUNT(DISTINCT t.session_id), COUNT(DISTINCT t.trace_id),
                    """
                    + _USAGE_SELECT
                    + """
                    FROM {}.agent_traces t
                    """
                    + _STEPS_LATERAL
                ).format(self._schema)
            ).fetchone()
            daily_rows = conn.execute(
                sql.SQL(
                    """
                    SELECT (t.created_at AT TIME ZONE 'Asia/Shanghai')::date,
                           COUNT(DISTINCT t.trace_id),
                    """
                    + _USAGE_SELECT
                    + """
                    FROM {}.agent_traces t
                    """
                    + _STEPS_LATERAL
                    + """
                    WHERE (t.created_at AT TIME ZONE 'Asia/Shanghai')::date >= %s
                    GROUP BY 1
                    ORDER BY 1
                    """
                ).format(self._schema),
                (start,),
            ).fetchall()
        sessions, turns, prompt, completion, total, recorded, estimated = totals or (
            0,
            0,
            0,
            0,
            0,
            False,
            False,
        )
        by_day = {
            day: {
                "date": day.isoformat(),
                "turns": day_turns,
                **_usage_fields(p, c, tot, rec, est),
            }
            for day, day_turns, p, c, tot, rec, est in daily_rows
        }
        daily = []
        cursor = start
        while cursor <= today:
            daily.append(
                by_day.get(
                    cursor,
                    {
                        "date": cursor.isoformat(),
                        "turns": 0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "usage_recorded": False,
                        "estimated": False,
                    },
                )
            )
            cursor += timedelta(days=1)

        def _window(since: date) -> dict[str, Any]:
            items = [d for d in daily if date.fromisoformat(d["date"]) >= since]
            return {
                "turns": sum(d["turns"] for d in items),
                "prompt_tokens": sum(d["prompt_tokens"] for d in items),
                "completion_tokens": sum(d["completion_tokens"] for d in items),
                "total_tokens": sum(d["total_tokens"] for d in items),
            }

        return {
            "sessions": int(sessions or 0),
            "turns": int(turns or 0),
            **_usage_fields(prompt, completion, total, recorded, estimated),
            "today": _window(today),
            "last_7_days": _window(today - timedelta(days=6)),
            "daily": daily,
        }

    def delete_session(self, session_id: str) -> int:
        """删除某个会话的全部轨迹，返回删除条数。"""
        with connect(self._database_url) as conn:
            cur = conn.execute(
                sql.SQL("DELETE FROM {}.agent_traces WHERE session_id = %s").format(self._schema),
                (session_id,),
            )
            return cur.rowcount

    def get(self, trace_id: str) -> dict[str, Any] | None:
        with connect(self._database_url) as conn:
            row = conn.execute(
                sql.SQL(
                    "SELECT trace_id, request_id, session_id, user_id, question, intent, status, "
                    "answer, error, steps, latency_ms, created_at "
                    "FROM {}.agent_traces WHERE trace_id = %s"
                ).format(self._schema),
                (trace_id,),
            ).fetchone()
        if row is None:
            return None
        keys = (
            "trace_id request_id session_id user_id question intent status answer error "
            "steps latency_ms created_at"
        ).split()
        trace = dict(zip(keys, row, strict=True))
        trace["created_at"] = trace["created_at"].isoformat()
        return trace
