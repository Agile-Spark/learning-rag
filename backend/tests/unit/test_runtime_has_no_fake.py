"""运行时代码不含 FakeEmbedder，也不再有 CLI。"""

import importlib.util
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "rag_agent"


def test_fake_module_not_in_runtime_package() -> None:
    assert importlib.util.find_spec("rag_agent.infrastructure.embedders.fake") is None
    assert not (SRC / "embedders" / "fake.py").exists()


def test_runtime_source_does_not_mention_fake_embedder() -> None:
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "FakeEmbedder" not in text, path
        assert "dry-run" not in text and "dry_run" not in text, path


def test_cli_removed() -> None:
    assert importlib.util.find_spec("rag_agent.cli") is None
