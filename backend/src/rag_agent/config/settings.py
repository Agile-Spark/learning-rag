"""运行配置：真实环境变量优先，其次自动加载 .env。"""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from rag_agent.rag.generation.risk import DEFAULT_HIGH_RISK_KEYWORDS
from rag_agent.rag.retrieval.tokenizer import DEFAULT_TOKENIZER, TOKENIZERS

REAL_SCHEMA = "ingest_bge_m3_1024"
REAL_MODEL_NAME = "BAAI/bge-m3"
EMBEDDING_DIM = 1024
EMBED_DEVICES = ("auto", "mps", "cpu")
DEFAULT_EMBED_DEVICE = "auto"
# 实测 8/16/32：MPS 下 2440 块耗时 43.6/42.1/42.3s，峰值内存占用约 4.1/5.2/6.3GB，故取 8。
DEFAULT_EMBED_BATCH_SIZE = 8
# auto 按文档内容在 articles / sections / generic 中择一。
SPLITTER_PROFILES = ("auto", "articles", "sections", "generic")
DEFAULT_MAX_UPLOAD_MB = 50
# embedding 的来源：local=进程内 BGE-M3（sentence-transformers）；litellm=经 LiteLLM SDK 调用。
EMBEDDING_PROVIDERS = ("local", "litellm")
DEFAULT_EMBEDDING_PROVIDER = "local"
# 逻辑模型名，对应 RAG_MODEL_CONFIG 里 model_list 的 model_name，不是供应商的模型名。
DEFAULT_EMBEDDING_MODEL = "bge-m3"
DEFAULT_CHAT_MODEL = "chat-default"
DEFAULT_RERANK_MODEL = "rerank-default"
# Agent：检索证据达到这个分数才认为「有依据」，否则拒答。分数含义见 agent/nodes/evaluate.py。
DEFAULT_AGENT_EVIDENCE_THRESHOLD = 0.6
DEFAULT_JUDGE_TIMEOUT_SECONDS = 20.0
DEFAULT_CHAT_SESSION_LEASE_TTL_SECONDS = 60
DEFAULT_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS = 15
DEFAULT_CHAT_SESSION_LEASE_MAX_SECONDS = 900
DEFAULT_DB_POOL_MAX_SIZE = 10
DEFAULT_DB_POOL_TIMEOUT_SECONDS = 10.0
DEFAULT_CHECKPOINT_POOL_MAX_SIZE = 10
DEFAULT_CHECKPOINT_POOL_TIMEOUT_SECONDS = 10.0
DEFAULT_CHAT_MAX_ACTIVE_GRAPHS = 20
DEFAULT_SEARCH_EXECUTOR_MAX_WORKERS = 8

logger = logging.getLogger(__name__)


class ConfigError(Exception):
    """配置缺失或不合法。"""


DEFAULT_TRUSTED_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
)


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    model_cache: Path
    schema: str
    kb_name: str
    splitter_profile: str
    kb_description: str = ""
    company_id: str = ""
    max_upload_mb: int = DEFAULT_MAX_UPLOAD_MB
    embed_device: str = DEFAULT_EMBED_DEVICE
    embed_batch_size: int = DEFAULT_EMBED_BATCH_SIZE
    bm25_tokenizer: str = DEFAULT_TOKENIZER
    embedding_provider: str = DEFAULT_EMBEDDING_PROVIDER
    model_config_path: Path | None = None
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    chat_model: str = DEFAULT_CHAT_MODEL
    rewrite_model: str = ""  # 问题改写单独用的逻辑模型；空表示沿用 chat_model
    judge_model: str = ""  # 语义裁判单独用的逻辑模型；空表示沿用 chat_model
    judge_timeout_seconds: float = DEFAULT_JUDGE_TIMEOUT_SECONDS
    high_risk_keywords: tuple[str, ...] = DEFAULT_HIGH_RISK_KEYWORDS
    rerank_model: str = DEFAULT_RERANK_MODEL
    agent_rerank: bool = False
    agent_evidence_threshold: float = DEFAULT_AGENT_EVIDENCE_THRESHOLD
    app_env: str = "development"
    trusted_origins: tuple[str, ...] = DEFAULT_TRUSTED_ORIGINS
    cookie_secure: bool = False
    cookie_name: str = "nexa_session"
    chat_session_lease_ttl_seconds: int = DEFAULT_CHAT_SESSION_LEASE_TTL_SECONDS
    chat_session_heartbeat_interval_seconds: int = DEFAULT_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS
    chat_session_lease_max_seconds: int = DEFAULT_CHAT_SESSION_LEASE_MAX_SECONDS
    db_pool_max_size: int = DEFAULT_DB_POOL_MAX_SIZE
    db_pool_timeout_seconds: float = DEFAULT_DB_POOL_TIMEOUT_SECONDS
    checkpoint_pool_max_size: int = DEFAULT_CHECKPOINT_POOL_MAX_SIZE
    checkpoint_pool_timeout_seconds: float = DEFAULT_CHECKPOINT_POOL_TIMEOUT_SECONDS
    chat_max_active_graphs: int = DEFAULT_CHAT_MAX_ACTIVE_GRAPHS
    search_executor_max_workers: int = DEFAULT_SEARCH_EXECUTOR_MAX_WORKERS

    @property
    def upload_dir(self) -> Path:
        """上传文件落在 $RAG_DATA_DIR/uploads。"""
        return self.data_dir / "uploads"

    @property
    def model_path(self) -> Path:
        """BGE-M3 权重目录：$RAG_MODEL_CACHE/BAAI/bge-m3。"""
        return self.model_cache / REAL_MODEL_NAME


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
    rag_kb_name: str | None = None
    rag_kb_description: str | None = None
    rag_splitter_profile: str | None = None
    rag_company_id: str | None = None
    rag_admin_token: str | None = None
    rag_app_env: str | None = None
    rag_trusted_origins: str | None = None
    rag_auth_cookie_secure: str | None = None
    rag_max_upload_mb: str | None = None
    rag_bm25_tokenizer: str | None = None
    rag_embedding_provider: str | None = None
    rag_model_config: str | None = None
    rag_embedding_model: str | None = None
    rag_chat_model: str | None = None
    rag_rewrite_model: str | None = None
    rag_judge_model: str | None = None
    rag_judge_timeout_seconds: str | None = None
    rag_high_risk_keywords: str | None = None
    rag_rerank_model: str | None = None
    rag_agent_rerank: str | None = None
    rag_agent_evidence_threshold: str | None = None
    rag_chat_session_lease_ttl_seconds: str | None = None
    rag_chat_session_heartbeat_interval_seconds: str | None = None
    rag_chat_session_lease_max_seconds: str | None = None
    rag_db_pool_max_size: str | None = None
    rag_db_pool_timeout_seconds: str | None = None
    rag_checkpoint_pool_max_size: str | None = None
    rag_checkpoint_pool_timeout_seconds: str | None = None
    rag_chat_max_active_graphs: str | None = None
    rag_search_executor_max_workers: str | None = None
    # 已移除的选项：仍被设置时只警告，不生效。
    rag_embed_backend: str | None = None
    rag_schema: str | None = None


def backend_dir() -> Path:
    """由包位置推导 backend/，不依赖当前工作目录。"""
    return Path(__file__).resolve().parents[3]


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


def _positive_int(name: str, text: str, default: int) -> int:
    text = text.strip()
    try:
        number = int(text) if text else default
    except ValueError:
        raise ConfigError(f"{name} 必须是正整数，收到 {text}。") from None
    if number < 1:
        raise ConfigError(f"{name} 必须是正整数，收到 {number}。")
    return number


def _positive_float(name: str, text: str, default: float) -> float:
    text = text.strip()
    try:
        number = float(text) if text else default
    except ValueError:
        raise ConfigError(f"{name} 必须是有限正数，收到 {text}。") from None
    if not math.isfinite(number) or number <= 0:
        raise ConfigError(f"{name} 必须是有限正数，收到 {number}。")
    return number


def _bool(name: str, text: str, default: bool) -> bool:
    text = text.strip().lower()
    if not text:
        return default
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} 只能是 true / false，收到 {text}。")


def _unit_float(name: str, text: str, default: float) -> float:
    text = text.strip()
    try:
        number = float(text) if text else default
    except ValueError:
        raise ConfigError(f"{name} 必须是 0 到 1 之间的数，收到 {text}。") from None
    if not 0 <= number <= 1:
        raise ConfigError(f"{name} 必须是 0 到 1 之间的数，收到 {number}。")
    return number


def parse_high_risk_keywords(value: str | None) -> tuple[str, ...]:
    """逗号分隔词表；未设置或去空白后为空时回退默认词表，自定义词表整表替换。"""
    raw = (value or "").strip()
    if not raw:
        return DEFAULT_HIGH_RISK_KEYWORDS
    items = tuple(item.strip() for item in raw.split(",") if item.strip())
    return items or DEFAULT_HIGH_RISK_KEYWORDS


def parse_judge_model(value: str | None) -> str:
    return (value or "").strip()


def parse_judge_timeout_seconds(value: str | None) -> float:
    return _positive_float(
        "RAG_JUDGE_TIMEOUT_SECONDS", (value or ""), DEFAULT_JUDGE_TIMEOUT_SECONDS
    )


def _optional_file(name: str, value: str | None) -> Path | None:
    raw = (value or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ConfigError(f"{name} 必须是绝对路径，收到：{raw}")
    if not path.is_file():
        raise ConfigError(f"{name} 指向的文件不存在：{path}")
    return path


def load_settings() -> Settings:
    values = _load_env_values()
    database_url = _require_value("DATABASE_URL", values.database_url)
    data_dir = _require_existing_dir("RAG_DATA_DIR", values.rag_data_dir)
    model_cache = _require_existing_dir("RAG_MODEL_CACHE", values.rag_model_cache)
    kb_name = _require_value("RAG_KB_NAME", values.rag_kb_name)
    profile = _require_value("RAG_SPLITTER_PROFILE", values.rag_splitter_profile).lower()
    if profile not in SPLITTER_PROFILES:
        raise ConfigError(
            f"RAG_SPLITTER_PROFILE 只能是 {'、'.join(SPLITTER_PROFILES)}，收到 {profile}。"
        )
    if (values.rag_admin_token or "").strip():
        logger.warning("RAG_ADMIN_TOKEN 已停用，共享令牌不能调用业务接口，该变量被忽略。")
    if (values.rag_embed_backend or "").strip():
        logger.warning("RAG_EMBED_BACKEND 已移除，运行时只使用 %s，该变量被忽略。", REAL_MODEL_NAME)
    if (values.rag_schema or "").strip():
        logger.warning("RAG_SCHEMA 已移除，运行时 schema 固定由模型名与维度推导，该变量被忽略。")
    app_env = (values.rag_app_env or "").strip().lower() or "development"
    if app_env not in ("development", "production"):
        raise ConfigError("RAG_APP_ENV 只能是 development 或 production。")
    origins_raw = (values.rag_trusted_origins or "").strip()
    trusted_origins = (
        tuple(item.strip() for item in origins_raw.split(",") if item.strip())
        if origins_raw
        else DEFAULT_TRUSTED_ORIGINS
    )
    if not trusted_origins:
        raise ConfigError("RAG_TRUSTED_ORIGINS 不能为空。")
    cookie_secure = _bool(
        "RAG_AUTH_COOKIE_SECURE",
        values.rag_auth_cookie_secure or "",
        app_env == "production",
    )
    if app_env == "production" and not cookie_secure:
        raise ConfigError("生产环境必须启用安全 Cookie（RAG_AUTH_COOKIE_SECURE=true）。")
    cookie_name = "__Host-nexa_session" if cookie_secure else "nexa_session"
    lease_ttl = _positive_int(
        "RAG_CHAT_SESSION_LEASE_TTL_SECONDS",
        values.rag_chat_session_lease_ttl_seconds or "",
        DEFAULT_CHAT_SESSION_LEASE_TTL_SECONDS,
    )
    heartbeat = _positive_int(
        "RAG_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS",
        values.rag_chat_session_heartbeat_interval_seconds or "",
        DEFAULT_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS,
    )
    lease_max = _positive_int(
        "RAG_CHAT_SESSION_LEASE_MAX_SECONDS",
        values.rag_chat_session_lease_max_seconds or "",
        DEFAULT_CHAT_SESSION_LEASE_MAX_SECONDS,
    )
    db_pool_max_size = _positive_int(
        "RAG_DB_POOL_MAX_SIZE", values.rag_db_pool_max_size or "", DEFAULT_DB_POOL_MAX_SIZE
    )
    db_pool_timeout_seconds = _positive_float(
        "RAG_DB_POOL_TIMEOUT_SECONDS",
        values.rag_db_pool_timeout_seconds or "",
        DEFAULT_DB_POOL_TIMEOUT_SECONDS,
    )
    checkpoint_pool_max_size = _positive_int(
        "RAG_CHECKPOINT_POOL_MAX_SIZE",
        values.rag_checkpoint_pool_max_size or "",
        DEFAULT_CHECKPOINT_POOL_MAX_SIZE,
    )
    checkpoint_pool_timeout_seconds = _positive_float(
        "RAG_CHECKPOINT_POOL_TIMEOUT_SECONDS",
        values.rag_checkpoint_pool_timeout_seconds or "",
        DEFAULT_CHECKPOINT_POOL_TIMEOUT_SECONDS,
    )
    chat_max_active_graphs = _positive_int(
        "RAG_CHAT_MAX_ACTIVE_GRAPHS",
        values.rag_chat_max_active_graphs or "",
        DEFAULT_CHAT_MAX_ACTIVE_GRAPHS,
    )
    search_executor_max_workers = _positive_int(
        "RAG_SEARCH_EXECUTOR_MAX_WORKERS",
        values.rag_search_executor_max_workers or "",
        DEFAULT_SEARCH_EXECUTOR_MAX_WORKERS,
    )
    if not heartbeat < lease_ttl <= lease_max:
        raise ConfigError(
            "必须满足 RAG_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS < "
            "RAG_CHAT_SESSION_LEASE_TTL_SECONDS <= RAG_CHAT_SESSION_LEASE_MAX_SECONDS。"
        )
    from rag_agent.infrastructure.schema_bind import assert_schema_binding, default_schema

    schema = default_schema(REAL_MODEL_NAME, EMBEDDING_DIM)
    assert_schema_binding(schema, REAL_MODEL_NAME, EMBEDDING_DIM)
    device = (values.rag_embed_device or "").strip().lower() or DEFAULT_EMBED_DEVICE
    if device not in EMBED_DEVICES:
        raise ConfigError(f"RAG_EMBED_DEVICE 只能是 {'、'.join(EMBED_DEVICES)}，收到 {device}。")
    tokenizer = (values.rag_bm25_tokenizer or "").strip().lower() or DEFAULT_TOKENIZER
    if tokenizer not in TOKENIZERS:
        raise ConfigError(f"RAG_BM25_TOKENIZER 只能是 {'、'.join(TOKENIZERS)}，收到 {tokenizer}。")
    provider = (values.rag_embedding_provider or "").strip().lower() or DEFAULT_EMBEDDING_PROVIDER
    if provider not in EMBEDDING_PROVIDERS:
        raise ConfigError(
            f"RAG_EMBEDDING_PROVIDER 只能是 {'、'.join(EMBEDDING_PROVIDERS)}，收到 {provider}。"
        )
    model_config_path = _optional_file("RAG_MODEL_CONFIG", values.rag_model_config)
    if provider == "litellm" and model_config_path is None:
        raise ConfigError("RAG_EMBEDDING_PROVIDER=litellm 时必须提供 RAG_MODEL_CONFIG。")
    return Settings(
        database_url=database_url,
        data_dir=data_dir,
        model_cache=model_cache,
        schema=schema,
        kb_name=kb_name,
        kb_description=(values.rag_kb_description or "").strip(),
        splitter_profile=profile,
        company_id=(values.rag_company_id or "").strip(),
        max_upload_mb=_positive_int(
            "RAG_MAX_UPLOAD_MB", values.rag_max_upload_mb or "", DEFAULT_MAX_UPLOAD_MB
        ),
        embed_device=device,
        embed_batch_size=_positive_int(
            "RAG_EMBED_BATCH_SIZE", values.rag_embed_batch_size or "", DEFAULT_EMBED_BATCH_SIZE
        ),
        bm25_tokenizer=tokenizer,
        embedding_provider=provider,
        model_config_path=model_config_path,
        embedding_model=(values.rag_embedding_model or "").strip() or DEFAULT_EMBEDDING_MODEL,
        chat_model=(values.rag_chat_model or "").strip() or DEFAULT_CHAT_MODEL,
        rewrite_model=(values.rag_rewrite_model or "").strip(),
        judge_model=parse_judge_model(values.rag_judge_model),
        judge_timeout_seconds=parse_judge_timeout_seconds(values.rag_judge_timeout_seconds),
        high_risk_keywords=parse_high_risk_keywords(values.rag_high_risk_keywords),
        rerank_model=(values.rag_rerank_model or "").strip() or DEFAULT_RERANK_MODEL,
        agent_rerank=_bool("RAG_AGENT_RERANK", values.rag_agent_rerank or "", False),
        agent_evidence_threshold=_unit_float(
            "RAG_AGENT_EVIDENCE_THRESHOLD",
            values.rag_agent_evidence_threshold or "",
            DEFAULT_AGENT_EVIDENCE_THRESHOLD,
        ),
        app_env=app_env,
        trusted_origins=trusted_origins,
        cookie_secure=cookie_secure,
        cookie_name=cookie_name,
        chat_session_lease_ttl_seconds=lease_ttl,
        chat_session_heartbeat_interval_seconds=heartbeat,
        chat_session_lease_max_seconds=lease_max,
        db_pool_max_size=db_pool_max_size,
        db_pool_timeout_seconds=db_pool_timeout_seconds,
        checkpoint_pool_max_size=checkpoint_pool_max_size,
        checkpoint_pool_timeout_seconds=checkpoint_pool_timeout_seconds,
        chat_max_active_graphs=chat_max_active_graphs,
        search_executor_max_workers=search_executor_max_workers,
    )
