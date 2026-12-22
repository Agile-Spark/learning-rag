"""只读环境变量的运行配置。不加载 .env 文件。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

FAKE_SCHEMA = "ingest_fake_1024"
REAL_SCHEMA = "ingest_bge_m3_1024"
FAKE_MODEL_NAME = "fake"
REAL_MODEL_NAME = "BAAI/bge-m3"
EMBEDDING_DIM = 1024
COMPANY_ID = "002109"
COMPANY_DIR = "xinghua-002109"
ALLOWED_KINDS = ("现行制度", "内控与评价报告")


class ConfigError(Exception):
    """配置缺失或不合法。"""


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    model_cache: Path
    embed_backend: str
    schema: str

    @property
    def materials_root(self) -> Path:
        return self.data_dir / "rag-materials"

    @property
    def company_root(self) -> Path:
        return self.materials_root / COMPANY_DIR

    @property
    def manifest_path(self) -> Path:
        return self.materials_root / "manifest.json"


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"缺少环境变量 {name}。该变量无默认值，请在命令行环境中设置。")
    return value


def _require_existing_dir(name: str) -> Path:
    raw = _require_env(name)
    path = Path(raw).expanduser()
    if not path.is_dir():
        raise ConfigError(
            f"{name} 指向的路径不存在或不是目录：{path}。"
            "请把它设为主检出对应目录的绝对路径；Orca worktree 不含被忽略的 data/ 与 models/。"
        )
    return path.resolve()


def load_settings() -> Settings:
    database_url = _require_env("DATABASE_URL")
    data_dir = _require_existing_dir("RAG_DATA_DIR")
    model_cache = _require_existing_dir("RAG_MODEL_CACHE")
    embed_backend = os.environ.get("RAG_EMBED_BACKEND", "fake").strip() or "fake"
    schema = os.environ.get("RAG_SCHEMA", FAKE_SCHEMA).strip() or FAKE_SCHEMA
    if embed_backend not in {"fake", "local"}:
        raise ConfigError("RAG_EMBED_BACKEND 只能是 fake 或 local。")
    if embed_backend == "local":
        raise ConfigError("M1 不接入真实 BGE-M3。请保持 RAG_EMBED_BACKEND=fake。")
    from rag_ingest.schema_bind import assert_schema_binding

    model_name = FAKE_MODEL_NAME if embed_backend == "fake" else REAL_MODEL_NAME
    assert_schema_binding(schema, model_name, EMBEDDING_DIM, embed_backend)
    return Settings(
        database_url=database_url,
        data_dir=data_dir,
        model_cache=model_cache,
        embed_backend=embed_backend,
        schema=schema,
    )
