from __future__ import annotations

from pathlib import Path

import pytest

from rag_agent.config import ConfigError, load_settings
from rag_agent.rag.generation.risk import DEFAULT_HIGH_RISK_KEYWORDS, is_high_risk

_LEASE_ENV = (
    "RAG_CHAT_SESSION_LEASE_TTL_SECONDS",
    "RAG_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS",
    "RAG_CHAT_SESSION_LEASE_MAX_SECONDS",
)


@pytest.fixture(autouse=True)
def _isolate_default_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    missing = tmp_path / "no-default.env"
    monkeypatch.setattr("rag_agent.config.settings.default_env_file", lambda: missing)
    monkeypatch.delenv("RAG_ENV_FILE", raising=False)


def _set_valid_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    model_cache = tmp_path / "models"
    data_dir.mkdir()
    model_cache.mkdir()
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.setenv("RAG_DATA_DIR", str(data_dir))
    monkeypatch.setenv("RAG_MODEL_CACHE", str(model_cache))
    monkeypatch.setenv("RAG_KB_NAME", "测试知识库")
    monkeypatch.setenv("RAG_SPLITTER_PROFILE", "auto")
    monkeypatch.delenv("RAG_ADMIN_TOKEN", raising=False)
    for name in (
        "RAG_EMBED_BACKEND",
        "RAG_SCHEMA",
        "RAG_EMBED_DEVICE",
        "RAG_EMBED_BATCH_SIZE",
        "RAG_KB_DESCRIPTION",
        "RAG_COMPANY_ID",
        "RAG_MAX_UPLOAD_MB",
        "RAG_EMBEDDING_PROVIDER",
        "RAG_MODEL_CONFIG",
        "RAG_EMBEDDING_MODEL",
        "RAG_CHAT_MODEL",
        "RAG_REWRITE_MODEL",
        "RAG_JUDGE_MODEL",
        "RAG_JUDGE_TIMEOUT_SECONDS",
        "RAG_HIGH_RISK_KEYWORDS",
        "RAG_RERANK_MODEL",
        "RAG_DB_POOL_MAX_SIZE",
        "RAG_DB_POOL_TIMEOUT_SECONDS",
        "RAG_CHECKPOINT_POOL_MAX_SIZE",
        "RAG_CHECKPOINT_POOL_TIMEOUT_SECONDS",
        "RAG_CHAT_MAX_ACTIVE_GRAPHS",
        "RAG_SEARCH_EXECUTOR_MAX_WORKERS",
        *_LEASE_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


def _write_fake_env(path: Path, tmp_path: Path, database_url: str) -> None:
    data_dir = tmp_path / "data-from-file"
    model_cache = tmp_path / "models-from-file"
    data_dir.mkdir(exist_ok=True)
    model_cache.mkdir(exist_ok=True)
    path.write_text(
        "\n".join(
            [
                f"DATABASE_URL={database_url}",
                f"RAG_DATA_DIR={data_dir}",
                f"RAG_MODEL_CACHE={model_cache}",
                "RAG_KB_NAME=文件里的库",
                "RAG_SPLITTER_PROFILE=generic",
                "RAG_TRUSTED_ORIGINS=http://localhost:5173",
                "RAG_EMBED_DEVICE=cpu",
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_missing_database_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        load_settings()


def test_missing_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.delenv("RAG_DATA_DIR", raising=False)
    with pytest.raises(ConfigError, match="RAG_DATA_DIR"):
        load_settings()


def test_data_dir_not_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_DATA_DIR", str(tmp_path / "missing-data"))
    with pytest.raises(ConfigError, match="不存在"):
        load_settings()


def test_model_cache_not_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_MODEL_CACHE", str(tmp_path / "missing-models"))
    with pytest.raises(ConfigError, match="不存在"):
        load_settings()


def test_load_settings_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    settings = load_settings()
    assert settings.schema == "ingest_bge_m3_1024"
    assert settings.embed_device == "auto"
    assert settings.embed_batch_size == 8
    assert settings.model_path == settings.model_cache / "BAAI" / "bge-m3"
    assert settings.upload_dir == settings.data_dir / "uploads"
    assert settings.kb_name == "测试知识库"
    assert settings.splitter_profile == "auto"
    assert not hasattr(settings, "admin_token")
    assert settings.cookie_name == "nexa_session"
    assert settings.kb_description == ""
    assert settings.company_id == ""
    assert settings.max_upload_mb == 50
    assert settings.db_pool_max_size == 10
    assert settings.db_pool_timeout_seconds == 10.0
    assert settings.checkpoint_pool_max_size == 10
    assert settings.checkpoint_pool_timeout_seconds == 10.0
    assert settings.chat_max_active_graphs == 20
    assert settings.search_executor_max_workers == 8
    assert "example.invalid" in settings.database_url


@pytest.mark.parametrize(
    ("env_name", "value", "attribute", "expected"),
    [
        ("RAG_DB_POOL_MAX_SIZE", "3", "db_pool_max_size", 3),
        ("RAG_DB_POOL_TIMEOUT_SECONDS", "2.5", "db_pool_timeout_seconds", 2.5),
        ("RAG_CHECKPOINT_POOL_MAX_SIZE", "4", "checkpoint_pool_max_size", 4),
        ("RAG_CHECKPOINT_POOL_TIMEOUT_SECONDS", "1.25", "checkpoint_pool_timeout_seconds", 1.25),
        ("RAG_CHAT_MAX_ACTIVE_GRAPHS", "6", "chat_max_active_graphs", 6),
        ("RAG_SEARCH_EXECUTOR_MAX_WORKERS", "7", "search_executor_max_workers", 7),
    ],
)
def test_new_pool_and_concurrency_settings_override_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_name: str,
    value: str,
    attribute: str,
    expected: int | float,
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv(env_name, value)
    assert getattr(load_settings(), attribute) == expected


@pytest.mark.parametrize(
    ("env_name", "bad_values"),
    [
        ("RAG_DB_POOL_MAX_SIZE", ["0", "-1", "1.5", "nan", "inf", "abc"]),
        ("RAG_DB_POOL_TIMEOUT_SECONDS", ["0", "-1", "nan", "inf", "abc"]),
        ("RAG_CHECKPOINT_POOL_MAX_SIZE", ["0", "-1", "1.5", "nan", "inf", "abc"]),
        ("RAG_CHECKPOINT_POOL_TIMEOUT_SECONDS", ["0", "-1", "nan", "inf", "abc"]),
        ("RAG_CHAT_MAX_ACTIVE_GRAPHS", ["0", "-1", "1.5", "nan", "inf", "abc"]),
        ("RAG_SEARCH_EXECUTOR_MAX_WORKERS", ["0", "-1", "1.5", "nan", "inf", "abc"]),
    ],
)
def test_new_pool_and_concurrency_settings_reject_invalid_values(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_name: str,
    bad_values: list[str],
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    for value in bad_values:
        monkeypatch.setenv(env_name, value)
        with pytest.raises(ConfigError, match=env_name):
            load_settings()


def test_env_overrides_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / "fake.env"
    _write_fake_env(env_file, tmp_path, "postgresql://from-file.invalid/db")
    monkeypatch.setenv("RAG_ENV_FILE", str(env_file))
    data_dir = tmp_path / "data"
    model_cache = tmp_path / "models"
    data_dir.mkdir()
    model_cache.mkdir()
    monkeypatch.setenv("DATABASE_URL", "postgresql://from-env.invalid/db")
    monkeypatch.setenv("RAG_DATA_DIR", str(data_dir))
    monkeypatch.setenv("RAG_MODEL_CACHE", str(model_cache))
    monkeypatch.setenv("RAG_KB_NAME", "env 库")
    monkeypatch.delenv("RAG_SPLITTER_PROFILE", raising=False)
    settings = load_settings()
    assert settings.kb_name == "env 库"
    assert settings.splitter_profile == "generic"
    assert settings.database_url == "postgresql://from-env.invalid/db"
    assert settings.data_dir == data_dir.resolve()


def test_dotenv_used_when_env_absent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / "fake.env"
    _write_fake_env(env_file, tmp_path, "postgresql://from-file.invalid/db")
    monkeypatch.setenv("RAG_ENV_FILE", str(env_file))
    for name in (
        "DATABASE_URL",
        "RAG_DATA_DIR",
        "RAG_MODEL_CACHE",
        "RAG_EMBED_DEVICE",
        "RAG_SCHEMA",
        "RAG_KB_NAME",
        "RAG_SPLITTER_PROFILE",
        "RAG_TRUSTED_ORIGINS",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = load_settings()
    assert "http://localhost:5173" in settings.trusted_origins
    assert settings.database_url == "postgresql://from-file.invalid/db"
    assert settings.data_dir == (tmp_path / "data-from-file").resolve()
    assert settings.embed_device == "cpu"


def test_rag_env_file_missing_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    missing = tmp_path / "absent.env"
    monkeypatch.setenv("RAG_ENV_FILE", str(missing))
    with pytest.raises(ConfigError, match="RAG_ENV_FILE"):
        load_settings()


def test_default_env_file_missing_is_silent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    settings = load_settings()
    assert settings.database_url == "postgresql://example.invalid/db"


def test_default_schema_derived_from_model_and_dim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    assert load_settings().schema == "ingest_bge_m3_1024"


@pytest.mark.parametrize("value", ["ingest_fake_1024", "ingest_test_abc", "anything"])
def test_removed_rag_schema_is_ignored_with_warning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    value: str,
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_SCHEMA", value)
    settings = load_settings()
    assert settings.schema == "ingest_bge_m3_1024"
    assert "RAG_SCHEMA" in caplog.text


def test_removed_embed_backend_is_ignored_with_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_EMBED_BACKEND", "fake")
    settings = load_settings()
    assert settings.schema == "ingest_bge_m3_1024"
    assert not hasattr(settings, "embed_backend")
    assert "RAG_EMBED_BACKEND" in caplog.text


def test_embed_device_values(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    for value in ("auto", "mps", "cpu", "MPS"):
        monkeypatch.setenv("RAG_EMBED_DEVICE", value)
        assert load_settings().embed_device == value.lower()
    monkeypatch.setenv("RAG_EMBED_DEVICE", "cuda")
    with pytest.raises(ConfigError, match="RAG_EMBED_DEVICE"):
        load_settings()


def test_embed_batch_size_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_EMBED_BATCH_SIZE", "32")
    assert load_settings().embed_batch_size == 32
    for bad in ("0", "-1", "abc"):
        monkeypatch.setenv("RAG_EMBED_BATCH_SIZE", bad)
        with pytest.raises(ConfigError, match="RAG_EMBED_BATCH_SIZE"):
            load_settings()


@pytest.mark.parametrize("name", ["RAG_KB_NAME", "RAG_SPLITTER_PROFILE"])
def test_required_kb_variables(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_legacy_admin_token_is_ignored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_ADMIN_TOKEN", "leftover-token")
    settings = load_settings()
    assert not hasattr(settings, "admin_token")
    assert "RAG_ADMIN_TOKEN" in caplog.text


def test_splitter_profile_validation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    for value in ("auto", "articles", "sections", "GENERIC"):
        monkeypatch.setenv("RAG_SPLITTER_PROFILE", value)
        assert load_settings().splitter_profile == value.lower()
    monkeypatch.setenv("RAG_SPLITTER_PROFILE", "magic")
    with pytest.raises(ConfigError, match="RAG_SPLITTER_PROFILE"):
        load_settings()


def test_optional_kb_variables(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_KB_DESCRIPTION", "描述")
    monkeypatch.setenv("RAG_COMPANY_ID", "002109")
    monkeypatch.setenv("RAG_MAX_UPLOAD_MB", "5")
    settings = load_settings()
    assert (settings.kb_description, settings.company_id, settings.max_upload_mb) == (
        "描述",
        "002109",
        5,
    )
    monkeypatch.setenv("RAG_MAX_UPLOAD_MB", "0")
    with pytest.raises(ConfigError, match="RAG_MAX_UPLOAD_MB"):
        load_settings()


# ---- 模型配置（LiteLLM） ----


def test_model_settings_default_to_local_embedding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    settings = load_settings()
    assert settings.embedding_provider == "local"
    assert settings.model_config_path is None
    assert settings.embedding_model == "bge-m3"


def test_model_settings_are_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    config = tmp_path / "models.yaml"
    config.write_text("model_list: []\n", encoding="utf-8")
    monkeypatch.setenv("RAG_EMBEDDING_PROVIDER", "LiteLLM")
    monkeypatch.setenv("RAG_MODEL_CONFIG", str(config))
    monkeypatch.setenv("RAG_CHAT_MODEL", "chat-main")
    settings = load_settings()
    assert settings.embedding_provider == "litellm"
    assert settings.model_config_path == config
    assert settings.chat_model == "chat-main"


def test_rewrite_model_defaults_to_following_the_chat_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    assert load_settings().rewrite_model == ""
    monkeypatch.setenv("RAG_REWRITE_MODEL", "  rewrite-fast ")
    assert load_settings().rewrite_model == "rewrite-fast"


def test_high_risk_keywords_default_cover_required_terms(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    settings = load_settings()
    required = {
        "审批",
        "批准",
        "报销",
        "资格",
        "义务",
        "例外",
        "金额",
        "比例",
        "期限",
        "否定",
        "不得",
        "不能",
        "不可以",
        "住宿费",
        "上限",
        "下限",
        "公积金",
        "试用期",
        "请假",
        "加班",
        "工资",
        "工作日",
        "自然日",
        "补贴",
        "年假",
    }
    assert required <= set(settings.high_risk_keywords)
    assert settings.high_risk_keywords == DEFAULT_HIGH_RISK_KEYWORDS


def test_high_risk_keywords_env_replaces_default_and_restores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_HIGH_RISK_KEYWORDS", " 住宿费 , 报销 ,, ")
    assert load_settings().high_risk_keywords == ("住宿费", "报销")
    for blank in ("", "   ", ",,,"):
        monkeypatch.setenv("RAG_HIGH_RISK_KEYWORDS", blank)
        assert load_settings().high_risk_keywords == DEFAULT_HIGH_RISK_KEYWORDS

    monkeypatch.setenv("RAG_HIGH_RISK_KEYWORDS", "住宿费")
    narrow = load_settings().high_risk_keywords
    assert not is_high_risk("公积金缴存比例是多少？", narrow)
    monkeypatch.delenv("RAG_HIGH_RISK_KEYWORDS")
    restored = load_settings().high_risk_keywords
    assert is_high_risk("公积金缴存比例是多少？", restored)


def test_judge_model_and_timeout_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    settings = load_settings()
    assert settings.judge_model == ""
    assert settings.judge_timeout_seconds == 20

    monkeypatch.setenv("RAG_JUDGE_MODEL", "  judge-fast ")
    monkeypatch.setenv("RAG_JUDGE_TIMEOUT_SECONDS", " 0.5 ")
    settings = load_settings()
    assert settings.judge_model == "judge-fast"
    assert settings.judge_timeout_seconds == 0.5

    monkeypatch.setenv("RAG_JUDGE_MODEL", "   ")
    monkeypatch.setenv("RAG_JUDGE_TIMEOUT_SECONDS", "  ")
    settings = load_settings()
    assert settings.judge_model == ""
    assert settings.judge_timeout_seconds == 20

    for bad in ("0", "-1", "abc", "nan", "inf"):
        monkeypatch.setenv("RAG_JUDGE_TIMEOUT_SECONDS", bad)
        with pytest.raises(ConfigError, match="RAG_JUDGE_TIMEOUT_SECONDS"):
            load_settings()


def test_env_example_documents_high_risk_and_judge_variables() -> None:
    env_example = Path(__file__).resolve().parents[2] / ".env.example"
    text = env_example.read_text(encoding="utf-8")
    for name in (
        "RAG_HIGH_RISK_KEYWORDS",
        "RAG_JUDGE_MODEL",
        "RAG_JUDGE_TIMEOUT_SECONDS",
    ):
        assert name in text


def test_litellm_provider_requires_model_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_EMBEDDING_PROVIDER", "litellm")
    with pytest.raises(ConfigError, match="RAG_MODEL_CONFIG"):
        load_settings()


def test_invalid_model_settings_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RAG_EMBEDDING_PROVIDER", "openai")
    with pytest.raises(ConfigError, match="RAG_EMBEDDING_PROVIDER"):
        load_settings()
    monkeypatch.delenv("RAG_EMBEDDING_PROVIDER")
    monkeypatch.setenv("RAG_MODEL_CONFIG", "relative/models.yaml")
    with pytest.raises(ConfigError, match="绝对路径"):
        load_settings()
    monkeypatch.setenv("RAG_MODEL_CONFIG", str(tmp_path / "missing.yaml"))
    with pytest.raises(ConfigError, match="不存在"):
        load_settings()


@pytest.mark.parametrize("override", [None, (8, 2, 8), (20, 3, 91)])
def test_chat_lease_settings(monkeypatch, tmp_path, override) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    if override is not None:
        for name, value in zip(_LEASE_ENV, override, strict=True):
            monkeypatch.setenv(name, str(value))
    settings = load_settings()
    assert (
        settings.chat_session_lease_ttl_seconds,
        settings.chat_session_heartbeat_interval_seconds,
        settings.chat_session_lease_max_seconds,
    ) == (override or (60, 15, 900))


@pytest.mark.parametrize(
    "values",
    [("0", "1", "3"), ("2", "-1", "3"), ("2", "1", "3.5"), ("2", "2", "4"), ("3", "1", "2")],
)
def test_invalid_chat_lease_settings(monkeypatch, tmp_path, values) -> None:
    _set_valid_env(monkeypatch, tmp_path)
    for name, value in zip(_LEASE_ENV, values, strict=True):
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match="RAG_CHAT_SESSION_"):
        load_settings()


def test_env_example_documents_chat_lease_defaults() -> None:
    env_example = Path(__file__).resolve().parents[2] / ".env.example"
    text = env_example.read_text(encoding="utf-8")
    for name, value in zip(_LEASE_ENV, (60, 15, 900), strict=True):
        assert f"{name}={value}" in text
