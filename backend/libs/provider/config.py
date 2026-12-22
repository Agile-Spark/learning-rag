"""Provider 配置与环境变量加载。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

ProviderName = Literal["deepseek", "qianwen"]


@dataclass(frozen=True)
class ProviderConfig:
    """单个模型厂商的连接配置。"""

    name: ProviderName
    api_key_envs: tuple[str, ...]
    base_url: str
    base_url_envs: tuple[str, ...] = ()
    default_chat_model: str = ""
    default_embedding_model: str | None = None


PROVIDER_CONFIGS: dict[ProviderName, ProviderConfig] = {
    "deepseek": ProviderConfig(
        name="deepseek",
        api_key_envs=("DEEPSEEK_API_KEY",),
        base_url="https://api.deepseek.com",
        base_url_envs=("DEEPSEEK_BASE_URL",),
        default_chat_model="deepseek-chat",
    ),
    "qianwen": ProviderConfig(
        name="qianwen",
        # 兼容 DASHSCOPE_API_KEY / QIANWEN_API_KEY
        api_key_envs=("DASHSCOPE_API_KEY", "QIANWEN_API_KEY"),
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        base_url_envs=("QIANWEN_BASE_URL", "DASHSCOPE_BASE_URL"),
        default_chat_model="qwen-turbo-latest",
        default_embedding_model="text-embedding-v3",
    ),
}


def resolve_env_file(env_file: str | Path | None = None) -> Path | None:
    """解析要加载的 env 文件路径。

    参数:
        env_file: 显式指定的 env 路径；为空时按常见候选顺序查找

    返回:
        找到的文件路径；都不存在时返回 None
    """
    if env_file is not None:
        path = Path(env_file).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"指定的 env 文件不存在: {path}")
        return path

    # backend 根优先，其次当前工作目录，再其次仓库根（backend 的上一级）
    here = Path(__file__).resolve()
    backend_root = here.parents[2]
    repo_root = backend_root.parent
    cwd = Path.cwd()
    candidates = [
        backend_root / ".env",
        cwd / ".env",
        backend_root / "env",
        cwd / "env",
        backend_root / "src" / "rag_enterprise_knowledge" / ".env",
        backend_root / "src" / "rag_enterprise_knowledge" / "env",
        repo_root / ".env",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def load_env(env_file: str | Path | None = None, *, override: bool = False) -> Path | None:
    """加载 env 文件中的密钥到进程环境。

    参数:
        env_file: env 文件路径；为空则自动查找
        override: 是否覆盖已存在的环境变量

    返回:
        实际加载的文件路径；未找到任何文件时返回 None
    """
    path = resolve_env_file(env_file)
    if path is not None:
        load_dotenv(path, override=override)
    else:
        # 仍尝试加载进程默认 .env（python-dotenv 行为）
        load_dotenv(override=override)
    return path


def get_api_key(config: ProviderConfig) -> str:
    """按配置中的环境变量名依次读取 API Key。

    参数:
        config: Provider 配置

    返回:
        非空的 API Key 字符串

    抛出:
        ValueError: 所有候选环境变量均未设置
    """
    for env_name in config.api_key_envs:
        value = os.getenv(env_name)
        if value and value.strip():
            return value.strip()
    names = " / ".join(config.api_key_envs)
    raise ValueError(
        f"未找到 {config.name} 的 API Key，请在 .env 中设置其一: {names}"
    )


def get_base_url(config: ProviderConfig, override: str | None = None) -> str:
    """解析 Provider 的 base_url。

    优先级：函数参数 override > 环境变量（base_url_envs）> 配置默认值。

    参数:
        config: Provider 配置
        override: 显式传入的 base_url；为空则继续查环境变量与默认值

    返回:
        去掉尾部斜杠后的 API Base URL
    """
    if override and override.strip():
        return override.strip().rstrip("/")

    for env_name in config.base_url_envs:
        value = os.getenv(env_name)
        if value and value.strip():
            return value.strip().rstrip("/")

    return config.base_url.rstrip("/")


def get_provider_config(name: str) -> ProviderConfig:
    """按名称获取 Provider 配置。

    参数:
        name: 厂商名称，如 deepseek、qianwen（大小写不敏感）

    返回:
        对应的 ProviderConfig

    抛出:
        ValueError: 名称不受支持
    """
    key = name.strip().lower()
    # 常见别名
    aliases = {
        "qwen": "qianwen",
        "dashscope": "qianwen",
        "tongyi": "qianwen",
        "ds": "deepseek",
    }
    key = aliases.get(key, key)
    if key not in PROVIDER_CONFIGS:
        supported = ", ".join(PROVIDER_CONFIGS)
        raise ValueError(f"不支持的 provider: {name!r}，可选: {supported}")
    return PROVIDER_CONFIGS[key]  # type: ignore[index]
