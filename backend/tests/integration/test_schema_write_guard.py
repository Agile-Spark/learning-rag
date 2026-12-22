import pytest

from rag_agent.config import ConfigError
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.rag.adapters.vector_store import build_vector_store

pytestmark = pytest.mark.integration


def test_non_real_model_rejected_for_real_schema(database_url: str) -> None:
    from rag_agent.infrastructure.db.connect import connect

    conn = connect(database_url)
    try:
        with pytest.raises(ConfigError, match="ingest_bge_m3_1024"):
            DocumentStore(conn, "ingest_bge_m3_1024", model_name="fake", dim=1024)
    finally:
        conn.close()


def test_removed_fake_schema_not_writable(database_url: str) -> None:
    from rag_agent.infrastructure.db.connect import connect

    conn = connect(database_url)
    try:
        with pytest.raises(ConfigError, match="不支持"):
            DocumentStore(conn, "ingest_fake_1024", model_name="fake", dim=1024)
    finally:
        conn.close()


def test_vector_store_factory_applies_same_guard(database_url: str) -> None:
    with pytest.raises(ConfigError, match="ingest_bge_m3_1024"):
        build_vector_store(database_url, "ingest_bge_m3_1024", model_name="fake", dim=1024)
    with pytest.raises(ConfigError, match="不支持"):
        build_vector_store(database_url, "ingest_fake_1024", model_name="fake", dim=1024)
