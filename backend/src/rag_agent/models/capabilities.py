"""模型能力与逻辑模型。

逻辑模型是业务代码里使用的名字（如 bge-m3），由 LiteLLM Router 映射到具体供应商的模型；
换供应商、做负载均衡或降级只改模型配置文件，业务代码不改。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Capability(StrEnum):
    CHAT = "chat"
    EMBEDDING = "embedding"
    RERANK = "rerank"


class Backend(StrEnum):
    LITELLM = "litellm"  # 经 LiteLLM SDK（Router）调用，路由、重试、降级都在进程内由它完成
    LOCAL = "local"  # 进程内模型，目前只有 BGE-M3 embedding


@dataclass(frozen=True)
class LogicalModel:
    name: str
    capability: Capability
    backend: Backend = Backend.LITELLM
