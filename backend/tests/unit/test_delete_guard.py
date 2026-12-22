from pathlib import Path

import pytest

from rag_ingest.config import Settings
from rag_ingest.pipeline import PipelineError, resolve_import_root


def _settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    models = tmp_path / "models"
    data.mkdir()
    models.mkdir()
    return Settings(
        database_url="postgresql://example.invalid/db",
        data_dir=data,
        model_cache=models,
        embed_backend="fake",
        schema="ingest_fake_1024",
    )


def test_missing_root_rejected(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with pytest.raises(PipelineError, match="不存在"):
        resolve_import_root(settings, str(tmp_path / "missing"))


def test_empty_root_rejected(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(PipelineError, match="为空"):
        resolve_import_root(settings, str(empty))
