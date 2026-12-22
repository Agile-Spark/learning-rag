"""LangChain Embeddings 适配：本地 sentence-transformers 或 libs.provider。"""

from __future__ import annotations

from typing import Any

from langchain_core.embeddings import Embeddings

from libs.provider import LLMProvider

_DEFAULT_LOCAL_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


class LocalSentenceEmbeddings(Embeddings):
    """基于 sentence-transformers 的本地嵌入（网关无 embedding 通道时默认使用）。"""

    def __init__(self, model_name: str = _DEFAULT_LOCAL_MODEL):
        from sentence_transformers import SentenceTransformer

        self.model_name = model_name
        self._model = SentenceTransformer(model_name)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(texts, normalize_embeddings=True)
        return [v.tolist() for v in vectors]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


class ProviderEmbeddings(Embeddings):
    """将 libs.provider.LLMProvider.embed 适配为 LangChain Embeddings。"""

    def __init__(
        self,
        provider: LLMProvider,
        *,
        model: str | None = None,
        dimensions: int | None = None,
    ):
        self.provider = provider
        self.model = model or provider.embedding_model
        self.dimensions = dimensions
        if not self.model:
            raise ValueError(
                f"Provider '{provider.name}' 未配置 embedding 模型，"
                "请改用 embedding_backend='local'。"
            )

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        kwargs: dict[str, Any] = {"model": self.model}
        if self.dimensions is not None:
            kwargs["dimensions"] = self.dimensions
        return self.provider.embed(texts, **kwargs)

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


def create_embeddings(
    backend: str = "local",
    *,
    provider: LLMProvider | None = None,
    model: str | None = None,
    dimensions: int | None = None,
) -> Embeddings:
    """构造嵌入后端。

    参数:
        backend: ``local`` 使用本地模型；``provider`` / ``qianwen`` 走远程 embedding
        provider: 远程模式下的 LLMProvider
        model: 覆盖默认嵌入模型名
        dimensions: 远程模型可选维度

    返回:
        LangChain Embeddings 实例
    """
    name = backend.lower().strip()
    if name == "local":
        return LocalSentenceEmbeddings(model or _DEFAULT_LOCAL_MODEL)
    if name in {"provider", "qianwen", "remote"}:
        if provider is None:
            raise ValueError("远程 embedding 需要传入 provider")
        return ProviderEmbeddings(provider, model=model, dimensions=dimensions)
    raise ValueError(f"不支持的 embedding_backend: {backend!r}")
