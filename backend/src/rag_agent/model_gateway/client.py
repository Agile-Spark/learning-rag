"""统一模型入口：ModelGateway 按能力返回 chat / embedder / reranker。

进程内使用 LiteLLM SDK 的 Router：逻辑模型名 → 一个或多个部署，负载均衡、重试、
降级、超时都由 Router 完成（在 RAG_MODEL_CONFIG 的 router_settings 里配置）。
litellm 导入较慢，只有真的要调用模型时才导入。
"""

from __future__ import annotations

from typing import Any

from rag_agent.config import ConfigError, Settings
from rag_agent.model_gateway.chat import ChatModel
from rag_agent.model_gateway.embedding import Embedder, LiteLLMEmbedder
from rag_agent.model_gateway.exceptions import ModelUnavailableError
from rag_agent.model_gateway.registry import (
    ModelRegistry,
    build_registry,
    export_referenced_env,
    load_model_config,
)
from rag_agent.model_gateway.reranker import Reranker
from rag_agent.model_gateway.routing import ModelRouter, build_router
from rag_agent.models.capabilities import Backend, Capability


class ModelGateway:
    def __init__(self, settings: Settings, *, router: Any | None = None) -> None:
        """router 只给测试注入替身用；正常情况下按 RAG_MODEL_CONFIG 懒创建 litellm.Router。"""
        self._settings = settings
        path = settings.model_config_path
        self._config = load_model_config(path) if path is not None else None
        self._registry = build_registry(settings, self._config)
        self._model_router: ModelRouter = build_router(settings, self._registry)
        self._litellm_router = router

    @property
    def registry(self) -> ModelRegistry:
        return self._registry

    def _router(self) -> Any:
        if self._litellm_router is None:
            if self._config is None:
                raise ModelUnavailableError("未配置 RAG_MODEL_CONFIG，无法调用 LiteLLM 模型。")
            export_referenced_env(self._config)
            from litellm import Router

            try:
                self._litellm_router = Router(
                    model_list=self._config["model_list"],
                    **(self._config.get("router_settings") or {}),
                )
            except Exception as exc:  # Router 对非法参数抛的异常类型不统一
                raise ConfigError(f"模型配置无效（litellm.Router 初始化失败）：{exc}") from exc
        return self._litellm_router

    def embedder(self, name: str | None = None) -> Embedder:
        model = self._model_router.select(Capability.EMBEDDING, name)
        if model.backend is Backend.LOCAL:
            # 延迟导入：本地模型依赖 sentence-transformers，只有用到时才加载。
            from rag_agent.infrastructure.embedders.bge_m3 import BgeM3Embedder

            return BgeM3Embedder(
                self._settings.model_path,
                device=self._settings.embed_device,
                batch_size=self._settings.embed_batch_size,
            )
        return LiteLLMEmbedder(self._router(), model.name)

    def chat(self, name: str | None = None) -> ChatModel:
        model = self._model_router.select(Capability.CHAT, name)
        return ChatModel(self._router(), model.name)

    def reranker(self, name: str | None = None) -> Reranker:
        model = self._model_router.select(Capability.RERANK, name)
        return Reranker(self._router(), model.name)
