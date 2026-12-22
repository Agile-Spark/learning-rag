"""schema 与 embedder 模型名、维度绑定。"""

from __future__ import annotations

import re

from rag_ingest.config import (
    EMBEDDING_DIM,
    FAKE_MODEL_NAME,
    FAKE_SCHEMA,
    REAL_MODEL_NAME,
    REAL_SCHEMA,
    ConfigError,
)

_SCHEMA_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_schema_name(schema: str) -> str:
    if not _SCHEMA_RE.fullmatch(schema):
        raise ConfigError(f"非法 schema 名：{schema}")
    return schema


def is_temp_schema(schema: str) -> bool:
    return schema.startswith("ingest_test_")


def assert_schema_binding(schema: str, model_name: str, dim: int, backend: str) -> None:
    validate_schema_name(schema)
    if dim != EMBEDDING_DIM:
        raise ConfigError(f"维度必须为 {EMBEDDING_DIM}，收到 {dim}。")
    if schema == REAL_SCHEMA:
        raise ConfigError("禁止写入 ingest_bge_m3_1024：该 schema 仅供 M2 真实 BGE-M3 使用。")
    if backend == "fake" or model_name == FAKE_MODEL_NAME:
        if schema == FAKE_SCHEMA or is_temp_schema(schema):
            if model_name != FAKE_MODEL_NAME or dim != EMBEDDING_DIM:
                raise ConfigError("FakeEmbedder 的模型名或维度与 schema 绑定不一致。")
            return
        raise ConfigError(
            f"FakeEmbedder 只能写入 {FAKE_SCHEMA} 或 ingest_test_* 临时 schema，收到 {schema}。"
        )
    if schema == FAKE_SCHEMA:
        raise ConfigError(f"{FAKE_SCHEMA} 只接受 FakeEmbedder。")
    if model_name != REAL_MODEL_NAME:
        raise ConfigError(f"真实模型名必须是 {REAL_MODEL_NAME}。")
