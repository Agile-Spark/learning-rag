from __future__ import annotations

import pytest

from rag_agent.agent.prune_checkpoints import collect_prune_candidates
from rag_agent.infrastructure.db.connect import connect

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
