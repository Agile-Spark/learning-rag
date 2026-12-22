"""运行配置：真实环境变量优先，其次自动加载 .env。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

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


class _EnvValues(BaseSettings):
    """由 pydantic-settings 读取环境变量与可选 .env，环境变量优先。"""

    model_config = SettingsConfigDict(
        extra="ignore",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    database_url: str | None = None
    rag_data_dir: str | None = None
    rag_model_cache: str | None = None
    rag_embed_backend: str | None = None
    rag_schema: str | None = None


def backend_dir() -> Path:
    """由包位置推导 backend/，不依赖当前工作目录。"""
    return Path(__file__).resolve().parents[2]


def default_env_file() -> Path:
    return backend_dir() / ".env"


def resolve_env_file() -> Path | None:
    override = os.environ.get("RAG_ENV_FILE", "").strip()
    if override:
        path = Path(override)
        if not path.is_absolute():
            raise ConfigError(f"RAG_ENV_FILE 必须是绝对路径，收到：{override}")
        if not path.is_file():
            raise ConfigError(f"RAG_ENV_FILE 指向的文件不存在：{path}")
        return path
    candidate = default_env_file()
    if candidate.is_file():
        return candidate
    return None


def _load_env_values() -> _EnvValues:
    env_file = resolve_env_file()
    if env_file is None:
        return _EnvValues(_env_file=None)
    return _EnvValues(_env_file=env_file)


def _require_value(name: str, value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        raise ConfigError(f"缺少 {name}。该变量无默认值，请通过环境变量或 .env 提供。")
    return text


def _require_existing_dir(name: str, value: str | None) -> Path:
    raw = _require_value(name, value)
    path = Path(raw).expanduser()
    if not path.is_dir():
        raise ConfigError(
            f"{name} 指向的路径不存在或不是目录：{path}。"
            "请把它设为主检出对应目录的绝对路径；Orca worktree 不含被忽略的 data/ 与 models/。"
        )
    return path.resolve()


def load_settings() -> Settings:
    values = _load_env_values()
    database_url = _require_value("DATABASE_URL", values.database_url)
    data_dir = _require_existing_dir("RAG_DATA_DIR", values.rag_data_dir)
    model_cache = _require_existing_dir("RAG_MODEL_CACHE", values.rag_model_cache)
    embed_backend = (values.rag_embed_backend or "fake").strip() or "fake"
    schema = (values.rag_schema or FAKE_SCHEMA).strip() or FAKE_SCHEMA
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
