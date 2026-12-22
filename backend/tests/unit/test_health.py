from fastapi.testclient import TestClient

from rag_ingest.api import app


def test_health_ok_without_db() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
