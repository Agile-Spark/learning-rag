"""Provider 工厂：统一创建 deepseek / qianwen 客户端。"""

from __future__ import annotations

import os
from pathlib import Path

from openai import OpenAI

from libs.provider.base import LLMProvider
from libs.provider.config import (
    PROVIDER_CONFIGS,
    get_api_key,
    get_base_url,
    get_provider_config,
    load_env,
)


def list_providers() -> list[str]:
    """列出内置支持的 Provider 名称。

    参数:
        无

    返回:
        Provider 名称列表
    """
    return list(PROVIDER_CONFIGS.keys())


def create_provider(
    name: str = "qianwen",
    *,
    model: str | None = None,
    embedding_model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    env_file: str | Path | None = None,
    load_dotenv_file: bool = True,
) -> LLMProvider:
    """按厂商名称构造统一 LLM Provider。

    参数:
        name: 厂商名，支持 deepseek / qianwen（及 qwen、dashscope 等别名），默认 qianwen
        model: 覆盖默认聊天模型
        embedding_model: 覆盖默认 embedding 模型（仅对支持向量的厂商有效）
        api_key: 显式传入密钥；为空则从 env 读取
        base_url: 显式覆盖 API Base URL；为空则读 env（如 QIANWEN_BASE_URL）再回退默认值
        env_file: 指定 env 文件路径；为空则自动查找仓库/.env 等
        load_dotenv_file: 是否在创建前加载 env 文件，默认 True

    返回:
        已初始化的 LLMProvider 实例
    """
    if load_dotenv_file:
        load_env(env_file)

    config = get_provider_config(name)
    key = api_key.strip() if api_key else get_api_key(config)
    url = get_base_url(config, override=base_url)

    client = OpenAI(api_key=key, base_url=url)

    resolved_embedding = embedding_model
    if resolved_embedding is None:
        resolved_embedding = (
            os.getenv(f"{config.name.upper()}_EMBEDDING_MODEL")
            or os.getenv("EMBEDDING_MODEL")
            or config.default_embedding_model
        )

    return LLMProvider(
        name=config.name,
        client=client,
        config=config,
        chat_model=model or config.default_chat_model,
        embedding_model=resolved_embedding,
    )
