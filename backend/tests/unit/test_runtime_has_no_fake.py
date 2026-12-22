"""R9：运行时代码不含 FakeEmbedder，CLI 不暴露 fake 选项。"""

import importlib.util
from pathlib import Path

from rag_ingest.cli import build_parser

SRC = Path(__file__).resolve().parents[2] / "src" / "rag_ingest"


def test_fake_module_not_in_runtime_package() -> None:
    assert importlib.util.find_spec("rag_ingest.embedders.fake") is None
    assert not (SRC / "embedders" / "fake.py").exists()


def test_runtime_source_does_not_mention_fake_embedder() -> None:
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "FakeEmbedder" not in text, path
        assert "dry-run" not in text and "dry_run" not in text, path


def test_cli_has_no_backend_or_fake_option() -> None:
    parser = build_parser()
    help_texts = [parser.format_help()]
    for action in parser._subparsers._group_actions:  # noqa: SLF001
        for sub in action.choices.values():
            help_texts.append(sub.format_help())
    joined = "\n".join(help_texts).lower()
    assert "fake" not in joined
    assert "--backend" not in joined
    assert "dry" not in joined
