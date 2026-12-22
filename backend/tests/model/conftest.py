"""真实 BGE-M3 测试夹具：缺依赖、缺权重、缺库、缺落库数据时一律 skip。

只读访问 ingest_bge_m3_1024，不写入。运行：uv run pytest -m model
可选 R12_REPORT_DIR：把各测试的实测数据写成 JSON，供报告引用。
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from rag_agent.config import (
    EMBEDDING_DIM,
    REAL_MODEL_NAME,
    ConfigError,
    Settings,
    load_settings,
)
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.schema import schema_exists, vector_extension_installed
from rag_agent.infrastructure.embedders.bge_m3 import BgeM3Embedder
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.model_gateway.exceptions import ModelUnavailableError
from rag_agent.rag.adapters.vector_store import build_vector_store, close_vector_store


@pytest.fixture(scope="session")
def settings() -> Settings:
    try:
        return load_settings()
    except ConfigError as exc:
        pytest.skip(f"配置不完整：{exc}")


@pytest.fixture(scope="session")
def embedder(settings: Settings) -> BgeM3Embedder:
    instance = BgeM3Embedder(
        settings.model_path, device=settings.embed_device, batch_size=settings.embed_batch_size
    )
    try:
        instance.check_available()
    except ModelUnavailableError as exc:
        pytest.skip(str(exc))
    return instance


@pytest.fixture(scope="session")
def real_store(settings: Settings) -> Iterator[DocumentStore]:
    try:
        conn = connect(settings.database_url)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"无法连接 PostgreSQL：{exc}")
    try:
        if not vector_extension_installed(conn):
            pytest.skip("当前库没有 vector 扩展")
        if not schema_exists(conn, settings.schema):
            pytest.skip(f"{settings.schema} 不存在，请先通过管理后台上传并处理文档")
        store = DocumentStore(conn, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM)
        if store.document_count() == 0:
            pytest.skip(f"{settings.schema} 为空，请先通过管理后台上传并处理文档")
        yield store
    finally:
        conn.close()


@pytest.fixture(scope="session")
def real_vector_store(settings: Settings, real_store: DocumentStore):
    instance = build_vector_store(
        settings.database_url, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
    )
    try:
        yield instance
    finally:
        close_vector_store(instance)


@pytest.fixture
def record():
    """把实测数据写到 $R12_REPORT_DIR/<name>.json；未设置则不写。"""

    def _record(name: str, payload: dict) -> None:
        target = os.environ.get("R12_REPORT_DIR", "").strip()
        if not target:
            return
        directory = Path(target)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{name}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    return _record
