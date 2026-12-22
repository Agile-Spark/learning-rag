"""worker 入口 main()：真实走一遍「建连接 → 迁移 → 建向量库 → 取队列 → 收尾」，只替换模型。"""

from __future__ import annotations

import json

import pytest
from tests.support.fake_embedder import FakeEmbedder

from rag_agent.config import Settings
from worker.ingestion import main as worker_main

pytestmark = pytest.mark.integration


class FakeGateway:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def embedder(self) -> FakeEmbedder:
        return FakeEmbedder()


def test_main_exits_cleanly_when_queue_is_empty(
    kb_settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(worker_main, "load_settings", lambda: kb_settings)
    monkeypatch.setattr(worker_main, "ModelGateway", FakeGateway)
    assert worker_main.main() == 0
    summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert summary == {"started": True, "ok": 0, "failed": 0}
