"""运行配置：真实环境变量优先，其次自动加载 .env。"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REAL_SCHEMA = "ingest_bge_m3_1024"
# M1 遗留 schema，运行时不再写入；仅 drop-schema 子命令在 M2 验收并报告后可删除。
LEGACY_FAKE_SCHEMA = "ingest_fake_1024"
REAL_MODEL_NAME = "BAAI/bge-m3"
EMBEDDING_DIM = 1024
EMBED_DEVICES = ("auto", "mps", "cpu")
DEFAULT_EMBED_DEVICE = "auto"
# 实测 8/16/32：MPS 下 2440 块耗时 43.6/42.1/42.3s，峰值内存占用约 4.1/5.2/6.3GB，故取 8。
DEFAULT_EMBED_BATCH_SIZE = 8
COMPANY_ID = "002109"
COMPANY_DIR = "xinghua-002109"
ALLOWED_KINDS = ("现行制度", "内控与评价报告")

logger = logging.getLogger(__name__)


class ConfigError(Exception):
    """配置缺失或不合法。"""


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    model_cache: Path
    schema: str
    embed_device: str = DEFAULT_EMBED_DEVICE
    embed_batch_size: int = DEFAULT_EMBED_BATCH_SIZE

    @property
    def materials_root(self) -> Path:
        return self.data_dir / "rag-materials"

    @property
    def company_root(self) -> Path:
        return self.materials_root / COMPANY_DIR

    @property
    def model_path(self) -> Path:
        """BGE-M3 权重目录：$RAG_MODEL_CACHE/BAAI/bge-m3。"""
        return self.model_cache / REAL_MODEL_NAME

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
    rag_embed_device: str | None = None
    rag_embed_batch_size: str | None = None
    # 已移除的选项：M2 起运行时只有 BGE-M3，schema 由模型名与维度推导。仍被设置时只警告，不生效。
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
    if (values.rag_embed_backend or "").strip():
        logger.warning(
            "RAG_EMBED_BACKEND 已移除，M2 起运行时只使用 %s，该变量被忽略。", REAL_MODEL_NAME
        )
    if (values.rag_schema or "").strip():
        logger.warning("RAG_SCHEMA 已移除，运行时 schema 固定由模型名与维度推导，该变量被忽略。")
    from rag_ingest.schema_bind import assert_schema_binding, default_schema

    schema = default_schema(REAL_MODEL_NAME, EMBEDDING_DIM)
    assert_schema_binding(schema, REAL_MODEL_NAME, EMBEDDING_DIM)
    device = (values.rag_embed_device or "").strip().lower() or DEFAULT_EMBED_DEVICE
    if device not in EMBED_DEVICES:
        raise ConfigError(f"RAG_EMBED_DEVICE 只能是 {'、'.join(EMBED_DEVICES)}，收到 {device}。")
    batch_text = (values.rag_embed_batch_size or "").strip()
    try:
        batch_size = int(batch_text) if batch_text else DEFAULT_EMBED_BATCH_SIZE
    except ValueError:
        raise ConfigError(f"RAG_EMBED_BATCH_SIZE 必须是正整数，收到 {batch_text}。") from None
    if batch_size < 1:
        raise ConfigError(f"RAG_EMBED_BATCH_SIZE 必须是正整数，收到 {batch_size}。")
    return Settings(
        database_url=database_url,
        data_dir=data_dir,
        model_cache=model_cache,
        schema=schema,
        embed_device=device,
        embed_batch_size=batch_size,
    )
