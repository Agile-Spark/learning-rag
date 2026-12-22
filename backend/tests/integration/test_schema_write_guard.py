import pytest

from rag_ingest.config import ConfigError
from rag_ingest.store.pgvector import PgVectorStore

pytestmark = pytest.mark.integration


def test_non_real_model_rejected_for_real_schema(database_url: str) -> None:
    from rag_ingest.db.connect import connect

    conn = connect(database_url)
    try:
        with pytest.raises(ConfigError, match="ingest_bge_m3_1024"):
            PgVectorStore(conn, "ingest_bge_m3_1024", model_name="fake", dim=1024)
    finally:
        conn.close()


def test_legacy_fake_schema_not_writable(database_url: str) -> None:
    from rag_ingest.db.connect import connect

    conn = connect(database_url)
    try:
        with pytest.raises(ConfigError, match="遗留"):
            PgVectorStore(conn, "ingest_fake_1024", model_name="fake", dim=1024)
    finally:
        conn.close()
