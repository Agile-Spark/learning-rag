from pathlib import Path


def test_schema_module_does_not_create_extension() -> None:
    source = Path(__file__).resolve().parents[2] / "src" / "rag_ingest" / "db" / "schema.py"
    text = source.read_text(encoding="utf-8")
    assert "CREATE EXTENSION vector" not in text
    assert 'execute("CREATE EXTENSION' not in text
