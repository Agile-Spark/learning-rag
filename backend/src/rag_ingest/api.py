"""最小 FastAPI：GET /health。现有 Vite 代理会去掉 /api 前缀。"""

from fastapi import FastAPI

app = FastAPI(title="rag-ingest")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/health")
def health_with_api_prefix() -> dict[str, str]:
    return {"status": "ok"}
