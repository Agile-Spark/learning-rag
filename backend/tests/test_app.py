"""FastAPI 冒烟测试：不依赖密钥、不发起外部网络调用。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health() -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_providers_reuses_libs() -> None:
    resp = client.get("/providers")
    assert resp.status_code == 200
    assert resp.json()["providers"] == ["deepseek", "qianwen"]


def test_render_template() -> None:
    resp = client.post("/render", json={"template": "你好 {{ a }}", "context": {"a": 1}})
    assert resp.status_code == 200
    assert resp.json() == {"text": "你好 1"}


def test_render_template_missing_variable_returns_400() -> None:
    resp = client.post("/render", json={"template": "{{ missing }}", "context": {}})
    assert resp.status_code == 400


def test_parse_json_strips_code_fence() -> None:
    resp = client.post("/parse-json", json={"text": '```json\n{"k": 1}\n```'})
    assert resp.status_code == 200
    assert resp.json() == {"data": {"k": 1}}
