from fastapi.testclient import TestClient

from rag_ingest.api import app


def test_health_ok_without_db_and_token() -> None:
    client = TestClient(app)
    for path in ("/health", "/api/health"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
