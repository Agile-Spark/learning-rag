from __future__ import annotations

from rag_agent.agent.checkpoints import _is_retained_channel


def test_slim_checkpoint_channel_allowlist() -> None:
    assert _is_retained_channel("messages")
    assert _is_retained_channel("__pregel_tasks")
    assert _is_retained_channel("branch:to_answer")
    assert not _is_retained_channel("vector_results")
    assert not _is_retained_channel("trace")
