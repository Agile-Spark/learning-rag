"""逻辑模型注册：从 LiteLLM 风格的模型配置文件读取，并登记进程内的本地模型。

配置文件（RAG_MODEL_CONFIG）沿用 LiteLLM proxy 的 config.yaml 写法：

    model_list:
      - model_name: chat-default          # 逻辑模型名，业务代码用它
        litellm_params: {model: deepseek/deepseek-chat, api_key: os.environ/DEEPSEEK_API_KEY}
      - model_name: bge-m3
        litellm_params: {model: openai/bge-m3, api_base: http://localhost:8080/v1, api_key: x}
        model_info: {mode: embedding}     # chat（默认）| embedding | rerank
    router_settings: {num_retries: 2, timeout: 60}   # 可选，原样传给 litellm.Router

同名的多个条目是同一个逻辑模型的多个部署，Router 在它们之间做负载均衡和降级。
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values

from rag_agent.config import ConfigError, Settings
from rag_agent.config.settings import resolve_env_file
from rag_agent.model_gateway.exceptions import ModelNotRegisteredError
from rag_agent.models.capabilities import Backend, Capability, LogicalModel

_ENV_PREFIX = "os.environ/"
_MODE_TO_CAPABILITY = {
    "chat": Capability.CHAT,
    "completion": Capability.CHAT,
    "embedding": Capability.EMBEDDING,
    "rerank": Capability.RERANK,
}


class ModelRegistry:
    def __init__(self, models: Iterable[LogicalModel] = ()) -> None:
        self._models: dict[str, LogicalModel] = {}
        for model in models:
            self.register(model)

    def register(self, model: LogicalModel) -> None:
        existing = self._models.get(model.name)
        if existing is not None and existing != model:
            raise ValueError(
                f"逻辑模型 {model.name!r} 已注册为 {existing}，不能重复注册为 {model}。"
            )
        self._models[model.name] = model

    def get(self, name: str) -> LogicalModel:
        try:
            return self._models[name]
        except KeyError:
            raise ModelNotRegisteredError(f"逻辑模型未注册：{name}") from None

    def by_capability(self, capability: Capability) -> list[LogicalModel]:
        return [m for m in self._models.values() if m.capability is capability]


def load_model_config(path: Path) -> dict[str, Any]:
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"无法读取模型配置 {path}：{exc}") from exc
    if not isinstance(config, dict):
        raise ConfigError(f"模型配置 {path} 的顶层必须是映射。")
    model_list = config.get("model_list")
    if not isinstance(model_list, list) or not model_list:
        raise ConfigError(f"模型配置 {path} 缺少非空的 model_list。")
    for index, entry in enumerate(model_list, start=1):
        if not isinstance(entry, dict) or not entry.get("model_name"):
            raise ConfigError(f"模型配置 {path} 的 model_list 第 {index} 项缺少 model_name。")
        if not isinstance(entry.get("litellm_params"), dict):
            raise ConfigError(f"模型配置 {path} 的 {entry['model_name']} 缺少 litellm_params。")
    router_settings = config.get("router_settings") or {}
    if not isinstance(router_settings, dict):
        raise ConfigError(f"模型配置 {path} 的 router_settings 必须是映射。")
    return config


def _referenced_env_names(node: Any) -> set[str]:
    if isinstance(node, str):
        return {node.removeprefix(_ENV_PREFIX)} if node.startswith(_ENV_PREFIX) else set()
    if isinstance(node, dict):
        return set().union(*(_referenced_env_names(v) for v in node.values()), set())
    if isinstance(node, list):
        return set().union(*(_referenced_env_names(v) for v in node), set())
    return set()


def export_referenced_env(config: dict[str, Any]) -> None:
    """LiteLLM 用 `os.environ/NAME` 引用密钥，读的是进程环境变量，而 backend/.env 不会自动导出。

    这里只把配置里引用到、且进程环境里还没有的变量从 .env 导出，不覆盖已有的环境变量，
    也不会把 .env 里无关的内容（数据库连接串、admin token）带进环境。
    """
    missing = [name for name in _referenced_env_names(config) if name not in os.environ]
    env_file = resolve_env_file() if missing else None
    if env_file is None:
        return
    values = dotenv_values(env_file)
    for name in missing:
        if values.get(name):
            os.environ[name] = str(values[name])


def build_registry(settings: Settings, config: dict[str, Any] | None) -> ModelRegistry:
    """配置文件里的模型都登记为 LiteLLM 后端；provider=local 时再登记进程内的 BGE-M3。"""
    registry = ModelRegistry()
    for entry in (config or {}).get("model_list", []):
        mode = str((entry.get("model_info") or {}).get("mode") or "chat").lower()
        capability = _MODE_TO_CAPABILITY.get(mode)
        if capability is None:
            raise ConfigError(
                f"模型 {entry['model_name']} 的 model_info.mode={mode!r} 不支持，"
                f"可选：{'、'.join(sorted(set(_MODE_TO_CAPABILITY)))}。"
            )
        try:
            registry.register(LogicalModel(entry["model_name"], capability, Backend.LITELLM))
        except ValueError as exc:
            raise ConfigError(f"模型配置冲突：{exc}") from exc
    if settings.embedding_provider == "local":
        try:
            registry.register(
                LogicalModel(settings.embedding_model, Capability.EMBEDDING, Backend.LOCAL)
            )
        except ValueError as exc:
            raise ConfigError(
                f"RAG_EMBEDDING_PROVIDER=local 时，{settings.embedding_model!r} 不能同时出现在 "
                f"模型配置里：{exc}"
            ) from exc
    return registry
