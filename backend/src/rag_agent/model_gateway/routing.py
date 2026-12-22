"""模型选择策略：显式指定优先，否则取该能力的默认逻辑模型。

真正的路由（负载均衡、降级、重试）在模型网关里完成；这里只决定「用哪个逻辑模型」。
"""

from __future__ import annotations

from collections.abc import Mapping

from rag_agent.config import Settings
from rag_agent.model_gateway.exceptions import ModelNotRegisteredError
from rag_agent.model_gateway.registry import ModelRegistry
from rag_agent.models.capabilities import Capability, LogicalModel


class ModelRouter:
    def __init__(self, registry: ModelRegistry, defaults: Mapping[Capability, str]) -> None:
        self._registry = registry
        self._defaults = dict(defaults)

    def select(self, capability: Capability, name: str | None = None) -> LogicalModel:
        chosen = name or self._defaults.get(capability)
        if not chosen:
            raise ModelNotRegisteredError(f"没有为 {capability.value} 配置默认模型。")
        model = self._registry.get(chosen)
        if model.capability is not capability:
            raise ModelNotRegisteredError(
                f"逻辑模型 {chosen!r} 的能力是 {model.capability.value}，"
                f"不能用作 {capability.value}。"
            )
        return model


def build_router(settings: Settings, registry: ModelRegistry) -> ModelRouter:
    return ModelRouter(
        registry,
        {
            Capability.EMBEDDING: settings.embedding_model,
            Capability.CHAT: settings.chat_model,
            Capability.RERANK: settings.rerank_model,
        },
    )
