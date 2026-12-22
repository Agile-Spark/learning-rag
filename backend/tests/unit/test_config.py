from __future__ import annotations

import os
from pathlib import Path

import pytest

from rag_ingest.config import ConfigError, load_settings


def _set_valid_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    model_cache = tmp_path / "models"
    data_dir.mkdir()
    model_cache.mkdir()
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.setenv("RAG_DATA_DIR", str(data_dir))
    monkeypatch.setenv("RAG_MODEL_CACHE", str(model_cache))
    monkeypatch.setenv("RAG_EMBED_BACKEND", "fake")
    monkeypatch.setenv("RAG_SCHEMA", "ingest_fake_1024")


def test_missing_database_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        load_settings()


def test_missing_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.delenv("RAG_DATA_DIR", raising=False)
    with pytest.raises(ConfigError, match="RAG_DATA_DIR"):
        load_settings()


def test_data_dir_not_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_DATA_DIR", str(tmp_path / "missing-data"))
    with pytest.raises(ConfigError, match="不存在"):
        load_settings()


def test_model_cache_not_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_MODEL_CACHE", str(tmp_path / "missing-models"))
    with pytest.raises(ConfigError, match="不存在"):
        load_settings()


def test_load_settings_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    settings = load_settings()
    assert settings.schema == "ingest_fake_1024"
    assert settings.embed_backend == "fake"
    assert "example.invalid" in settings.database_url
    assert os.environ["DATABASE_URL"]
