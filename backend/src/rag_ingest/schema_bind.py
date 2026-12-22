"""schema 与 embedder 模型名、维度绑定。"""

from __future__ import annotations

import re

from rag_ingest.config import (
    EMBEDDING_DIM,
    LEGACY_FAKE_SCHEMA,
    REAL_MODEL_NAME,
    REAL_SCHEMA,
    ConfigError,
)

_SCHEMA_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TEMP_SCHEMA_PREFIX = "ingest_test_"


def validate_schema_name(schema: str) -> str:
    if not _SCHEMA_RE.fullmatch(schema):
        raise ConfigError(f"非法 schema 名：{schema}")
    return schema


def is_temp_schema(schema: str) -> bool:
    return schema.startswith(TEMP_SCHEMA_PREFIX)


def default_schema(model_name: str, dim: int) -> str:
    """由模型名与维度推导 schema 名：BAAI/bge-m3 + 1024 -> ingest_bge_m3_1024。"""
    slug = re.sub(r"[^a-z0-9]+", "_", model_name.split("/")[-1].lower()).strip("_")
    return f"ingest_{slug}_{dim}"


def assert_schema_binding(schema: str, model_name: str, dim: int) -> None:
    """写入前校验：schema 与模型名、维度必须匹配。

    - ingest_bge_m3_1024 只接受 BAAI/bge-m3 与 1024 维。
    - ingest_test_* 临时 schema 接受任意模型名（测试夹具用），维度仍须 1024。
    - 其余 schema（含 M1 遗留的 ingest_fake_1024）一律拒绝写入。
    """
    validate_schema_name(schema)
    if dim != EMBEDDING_DIM:
        raise ConfigError(f"维度必须为 {EMBEDDING_DIM}，收到 {dim}。")
    if schema == REAL_SCHEMA:
        if model_name != REAL_MODEL_NAME:
            raise ConfigError(
                f"{REAL_SCHEMA} 只接受模型 {REAL_MODEL_NAME}，收到 {model_name}。"
                "禁止其他模型（含测试夹具）写入该 schema。"
            )
        return
    if is_temp_schema(schema):
        return
    if schema == LEGACY_FAKE_SCHEMA:
        raise ConfigError(f"{LEGACY_FAKE_SCHEMA} 为 M1 遗留 schema，运行时不再写入。")
    raise ConfigError(
        f"不支持的 schema：{schema}。"
        f"运行时只写 {REAL_SCHEMA}，测试只写 {TEMP_SCHEMA_PREFIX}* 临时 schema。"
    )
