import pytest

from rag_ingest.config import ConfigError
from rag_ingest.schema_bind import assert_schema_binding, default_schema


def test_default_schema_derived_from_model_and_dim() -> None:
    assert default_schema("BAAI/bge-m3", 1024) == "ingest_bge_m3_1024"


def test_real_model_binds_real_schema() -> None:
    assert_schema_binding("ingest_bge_m3_1024", "BAAI/bge-m3", 1024)


def test_temp_schema_accepts_any_model_name() -> None:
    assert_schema_binding("ingest_test_abc123", "fake", 1024)
    assert_schema_binding("ingest_test_abc123", "BAAI/bge-m3", 1024)


def test_non_real_model_cannot_write_real_schema() -> None:
    with pytest.raises(ConfigError, match="ingest_bge_m3_1024"):
        assert_schema_binding("ingest_bge_m3_1024", "fake", 1024)


def test_wrong_dim_rejected() -> None:
    with pytest.raises(ConfigError, match="维度"):
        assert_schema_binding("ingest_bge_m3_1024", "BAAI/bge-m3", 768)
    with pytest.raises(ConfigError, match="维度"):
        assert_schema_binding("ingest_test_abc123", "fake", 768)


def test_wrong_model_rejected() -> None:
    with pytest.raises(ConfigError, match="BAAI/bge-m3"):
        assert_schema_binding("ingest_bge_m3_1024", "other/model", 1024)


def test_legacy_fake_schema_not_writable() -> None:
    with pytest.raises(ConfigError, match="遗留"):
        assert_schema_binding("ingest_fake_1024", "fake", 1024)


def test_unknown_schema_rejected() -> None:
    with pytest.raises(ConfigError, match="不支持"):
        assert_schema_binding("public", "BAAI/bge-m3", 1024)


def test_illegal_schema_name_rejected() -> None:
    with pytest.raises(ConfigError, match="非法"):
        assert_schema_binding('x"; drop', "BAAI/bge-m3", 1024)
