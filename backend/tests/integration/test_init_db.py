import pytest

from rag_ingest.db.connect import connect
from rag_ingest.db.schema import init_schema, schema_exists, vector_extension_installed

pytestmark = pytest.mark.integration


def test_init_db_idempotent(database_url: str, temp_schema: str) -> None:
    conn = connect(database_url)
    try:
        assert vector_extension_installed(conn)
        init_schema(conn, temp_schema)
        init_schema(conn, temp_schema)
        assert schema_exists(conn, temp_schema)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM pg_extension WHERE extname = 'vector'",
            )
            assert cur.fetchone()[0] == 1
    finally:
        conn.close()


def test_init_sql_does_not_create_extension() -> None:
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / "src" / "rag_ingest" / "db" / "schema.py"
    text = source.read_text(encoding="utf-8")
    assert "CREATE EXTENSION vector" not in text
    assert 'execute("CREATE EXTENSION' not in text
