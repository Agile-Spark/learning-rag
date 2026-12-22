import pytest

from rag_ingest.config import ConfigError
from rag_ingest.schema_bind import assert_schema_binding


def test_fake_binds_fake_schema() -> None:
    assert_schema_binding("ingest_fake_1024", "fake", 1024, "fake")


def test_fake_binds_temp_schema() -> None:
    assert_schema_binding("ingest_test_abc123", "fake", 1024, "fake")


def test_fake_cannot_write_real_schema() -> None:
    with pytest.raises(ConfigError, match="ingest_bge_m3_1024"):
        assert_schema_binding("ingest_bge_m3_1024", "fake", 1024, "fake")


def test_wrong_dim_rejected() -> None:
    with pytest.raises(ConfigError, match="维度"):
        assert_schema_binding("ingest_fake_1024", "fake", 768, "fake")


def test_wrong_model_rejected() -> None:
    with pytest.raises(ConfigError, match="FakeEmbedder"):
        assert_schema_binding("ingest_fake_1024", "BAAI/bge-m3", 1024, "fake")
