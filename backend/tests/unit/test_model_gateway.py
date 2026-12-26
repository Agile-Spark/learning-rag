"""模型接入层（LiteLLM SDK）。

- chat 走真实的 litellm.Router，用 litellm_params.mock_response 离线返回，
  覆盖「读 YAML → 建 Router → 调用 → 解析」的真实路径；
- embedding / rerank 的响应形状由假 Router 提供（LiteLLM 的 embedding mock 不能按输入条数返回）；
- 异常翻译用真实的 litellm 异常对象。
"""

from __future__ import annotations

import asyncio
import math
import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import litellm
import pytest

from rag_agent.config import EMBEDDING_DIM, ConfigError, Settings
from rag_agent.model_gateway.chat import ChatModel
from rag_agent.model_gateway.client import ModelGateway
from rag_agent.model_gateway.embedding import LiteLLMEmbedder
from rag_agent.model_gateway.exceptions import (
    ModelGatewayError,
    ModelNotRegisteredError,
    ModelRequestError,
    ModelResponseError,
    ModelUnavailableError,
    translate_litellm_error,
)
from rag_agent.model_gateway.registry import (
    ModelRegistry,
    build_registry,
    export_referenced_env,
    load_model_config,
)
from rag_agent.model_gateway.routing import ModelRouter, build_router
from rag_agent.models.capabilities import Backend, Capability, LogicalModel
from rag_agent.models.schemas import ChatMessage, Usage

CONFIG_YAML = """
model_list:
  - model_name: chat-default
    litellm_params: {model: openai/gpt-4o, api_key: x, mock_response: "你好"}
  - model_name: chat-default          # 同名第二个部署：负载均衡 / 降级
    litellm_params: {model: openai/gpt-4o-mini, api_key: x, mock_response: "你好"}
  - model_name: bge-m3
    litellm_params: {model: openai/bge-m3, api_base: "http://127.0.0.1:9/v1", api_key: x}
    model_info: {mode: embedding}
  - model_name: rerank-default
    litellm_params: {model: cohere/rerank-v3.5, api_key: x}
    model_info: {mode: rerank}
router_settings: {num_retries: 0}
"""


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql://example.invalid/db",
        "data_dir": tmp_path,
        "model_cache": tmp_path,
        "schema": "ingest_test_x",
        "kb_name": "t",
        "splitter_profile": "auto",
    }
    values.update(overrides)
    return Settings(**values)


def _config_file(tmp_path: Path, text: str = CONFIG_YAML) -> Path:
    path = tmp_path / "models.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _vector(first: float, dim: int = EMBEDDING_DIM) -> list[float]:
    return [first] + [0.0] * (dim - 1)


class FakeRouter:
    """只实现我们用到的三个方法；返回值形状和 litellm 的响应一致（dict 条目或对象）。"""

    def __init__(self, *, embedding=None, completion=None, rerank=None, error=None) -> None:
        self._embedding, self._completion, self._rerank, self._error = (
            embedding,
            completion,
            rerank,
            error,
        )
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _record(self, name: str, kwargs: dict[str, Any]) -> None:
        self.calls.append((name, kwargs))
        if self._error is not None:
            raise self._error

    def embedding(self, **kwargs: Any) -> Any:
        self._record("embedding", kwargs)
        return self._embedding(kwargs) if callable(self._embedding) else self._embedding

    def completion(self, **kwargs: Any) -> Any:
        self._record("completion", kwargs)
        return self._completion

    async def acompletion(self, **kwargs: Any) -> Any:
        self._record("acompletion", kwargs)
        return self._completion

    async def arerank(self, **kwargs: Any) -> Any:
        self._record("arerank", kwargs)
        return self._rerank


# ---- 配置加载 ----


def test_load_model_config_validates_structure(tmp_path: Path) -> None:
    assert len(load_model_config(_config_file(tmp_path))["model_list"]) == 4
    for text, message in [
        ("- not a mapping", "映射"),
        ("router_settings: {}", "model_list"),
        ("model_list: [{litellm_params: {model: x}}]", "model_name"),
        ("model_list: [{model_name: a}]", "litellm_params"),
        (
            "model_list: [{model_name: a, litellm_params: {}}]\nrouter_settings: [1]",
            "router_settings",
        ),
        ("model_list: [", "无法读取"),
    ]:
        with pytest.raises(ConfigError, match=message):
            load_model_config(_config_file(tmp_path, text))


# ---- 注册与选择 ----


def test_registry_reads_capability_from_model_info_mode(tmp_path: Path) -> None:
    settings = _settings(tmp_path, embedding_provider="litellm")
    registry = build_registry(settings, load_model_config(_config_file(tmp_path)))
    assert registry.get("chat-default") == LogicalModel("chat-default", Capability.CHAT)
    assert registry.get("bge-m3").capability is Capability.EMBEDDING
    assert registry.get("bge-m3").backend is Backend.LITELLM
    assert [m.name for m in registry.by_capability(Capability.RERANK)] == ["rerank-default"]


def test_registry_registers_local_embedding_when_provider_is_local(tmp_path: Path) -> None:
    registry = build_registry(_settings(tmp_path), None)
    assert registry.get("bge-m3") == LogicalModel("bge-m3", Capability.EMBEDDING, Backend.LOCAL)
    assert registry.by_capability(Capability.CHAT) == []


def test_registry_rejects_bad_mode_and_conflicts(tmp_path: Path) -> None:
    settings = _settings(tmp_path, embedding_provider="litellm")
    bad_mode = {"model_list": [{"model_name": "a", "model_info": {"mode": "image"}}]}
    with pytest.raises(ConfigError, match="mode"):
        build_registry(settings, bad_mode)
    conflict = {
        "model_list": [
            {"model_name": "a", "model_info": {"mode": "embedding"}},
            {"model_name": "a"},
        ]
    }
    with pytest.raises(ConfigError, match="冲突"):
        build_registry(settings, conflict)
    # provider=local 时，配置里不能再定义同名的 embedding 逻辑模型
    with pytest.raises(ConfigError, match="不能同时"):
        build_registry(_settings(tmp_path), load_model_config(_config_file(tmp_path)))


def test_registry_and_router_lookup(tmp_path: Path) -> None:
    registry = ModelRegistry([LogicalModel("m", Capability.CHAT)])
    registry.register(LogicalModel("m", Capability.CHAT))  # 相同的重复注册没问题
    with pytest.raises(ValueError, match="已注册"):
        registry.register(LogicalModel("m", Capability.EMBEDDING))
    with pytest.raises(ModelNotRegisteredError):
        registry.get("nope")

    settings = _settings(tmp_path, embedding_provider="litellm")
    full = build_registry(settings, load_model_config(_config_file(tmp_path)))
    full.register(LogicalModel("chat-fast", Capability.CHAT))
    router = build_router(settings, full)
    assert router.select(Capability.CHAT).name == "chat-default"
    assert router.select(Capability.CHAT, "chat-fast").name == "chat-fast"
    with pytest.raises(ModelNotRegisteredError, match="不能用作"):
        router.select(Capability.CHAT, "bge-m3")
    with pytest.raises(ModelNotRegisteredError, match="默认模型"):
        ModelRouter(full, {}).select(Capability.CHAT)


# ---- 密钥引用 os.environ/NAME ----


def test_referenced_env_is_exported_from_env_file_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DEEPSEEK_KEY=sk-from-file\nALREADY_SET=from-file\nDATABASE_URL=postgresql://secret\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RAG_ENV_FILE", str(env_file))
    monkeypatch.delenv("DEEPSEEK_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ALREADY_SET", "from-process")
    config = {
        "model_list": [
            {
                "model_name": "a",
                "litellm_params": {
                    "api_key": "os.environ/DEEPSEEK_KEY",
                    "extra_headers": {"x": "os.environ/ALREADY_SET"},
                },
            },
            {"model_name": "b", "litellm_params": {"api_key": "plain"}},
        ]
    }
    export_referenced_env(config)
    assert os.environ["DEEPSEEK_KEY"] == "sk-from-file"
    assert os.environ["ALREADY_SET"] == "from-process"  # 不覆盖已有的环境变量
    assert "DATABASE_URL" not in os.environ  # 不引用的内容不导出


# ---- ModelGateway：真实 litellm.Router（离线 mock_response） ----


def test_chat_through_real_litellm_router(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path, embedding_provider="litellm", model_config_path=_config_file(tmp_path)
    )
    result = (
        ModelGateway(settings)
        .chat()
        .complete([ChatMessage("user", "hi")], temperature=0.1, max_tokens=16)
    )
    assert result.text == "你好"
    assert result.finish_reason == "stop"
    assert result.model.startswith("gpt-4o")
    assert result.usage.total_tokens > 0
    assert result.estimated is False


def test_chat_stream_reports_usage(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path, embedding_provider="litellm", model_config_path=_config_file(tmp_path)
    )
    stream = ModelGateway(settings).chat().stream([ChatMessage("user", "hi")], temperature=0.1)
    text = "".join(stream)
    assert text == "你好"
    assert stream.usage.total_tokens > 0
    assert stream.estimated is False


def test_gateway_requires_model_config_for_litellm_models(tmp_path: Path) -> None:
    gateway = ModelGateway(_settings(tmp_path))  # provider=local，没有配置文件
    with pytest.raises(ModelNotRegisteredError):
        gateway.chat()
    gateway = ModelGateway(_settings(tmp_path), router=None)
    gateway.registry.register(LogicalModel("chat-default", Capability.CHAT))
    with pytest.raises(ModelUnavailableError, match="RAG_MODEL_CONFIG"):
        gateway.chat()


def test_gateway_rejects_invalid_router_settings(tmp_path: Path) -> None:
    text = CONFIG_YAML.replace("{num_retries: 0}", "{no_such_option: 1}")
    settings = _settings(
        tmp_path, embedding_provider="litellm", model_config_path=_config_file(tmp_path, text)
    )
    with pytest.raises(ConfigError, match="litellm.Router"):
        ModelGateway(settings).chat()


def test_gateway_picks_embedding_backend_from_settings(tmp_path: Path) -> None:
    from rag_agent.infrastructure.embedders.bge_m3 import BgeM3Embedder

    assert isinstance(ModelGateway(_settings(tmp_path)).embedder(), BgeM3Embedder)
    settings = _settings(
        tmp_path, embedding_provider="litellm", model_config_path=_config_file(tmp_path)
    )
    embedder = ModelGateway(settings, router=FakeRouter()).embedder()
    assert isinstance(embedder, LiteLLMEmbedder)
    assert embedder.logical_model == "bge-m3"


# ---- Embedding ----


def test_embedder_batches_orders_and_normalizes() -> None:
    def respond(kwargs: dict[str, Any]) -> Any:
        assert kwargs["model"] == "bge-m3"
        data = [
            {"index": i, "embedding": _vector(float(i + 1) * 3)}
            for i in range(len(kwargs["input"]))
        ]
        return SimpleNamespace(data=list(reversed(data)))  # 乱序返回

    router = FakeRouter(embedding=respond)
    embedder = LiteLLMEmbedder(router, "bge-m3", batch_size=2)
    vectors = embedder.embed(["a", "bb", "ccc"])
    assert [len(kwargs["input"]) for _, kwargs in router.calls] == [2, 1]
    assert len(vectors) == 3 and all(len(v) == EMBEDDING_DIM for v in vectors)
    assert all(math.isclose(math.sqrt(sum(x * x for x in v)), 1.0) for v in vectors)
    assert embedder.model_name == "BAAI/bge-m3" and embedder.dim == EMBEDDING_DIM


def test_embedder_restores_input_order_and_accepts_object_items() -> None:
    def respond(kwargs: dict[str, Any]) -> Any:
        items = []
        for i in range(len(kwargs["input"])):
            vec = [0.0] * EMBEDDING_DIM
            vec[i] = 1.0  # 用「哪一维是 1」标记这是第几条
            items.append(SimpleNamespace(index=i, embedding=vec))
        items.reverse()
        return SimpleNamespace(data=items)

    ordered = LiteLLMEmbedder(FakeRouter(embedding=respond), "bge-m3").embed(["x", "y", "z"])
    assert [v.index(1.0) for v in ordered] == [0, 1, 2]


def test_embedder_rejects_wrong_dimension_count_and_shape() -> None:
    wrong_dim = SimpleNamespace(data=[{"index": 0, "embedding": [0.1, 0.2]}])
    with pytest.raises(ModelResponseError, match="维度不符"):
        LiteLLMEmbedder(FakeRouter(embedding=wrong_dim), "bge-m3").embed(["x"])
    with pytest.raises(ModelResponseError, match="条数"):
        LiteLLMEmbedder(FakeRouter(embedding=SimpleNamespace(data=[])), "bge-m3").embed(["x"])
    bad_shape = SimpleNamespace(data=[{"oops": 1}])
    with pytest.raises(ModelResponseError, match="缺少"):
        LiteLLMEmbedder(FakeRouter(embedding=bad_shape), "bge-m3").embed(["x"])


def test_embedder_check_available_surfaces_translated_errors() -> None:
    error = litellm.exceptions.ServiceUnavailableError(
        message="down", llm_provider="openai", model="bge-m3"
    )
    with pytest.raises(ModelUnavailableError):
        LiteLLMEmbedder(FakeRouter(error=error), "bge-m3").check_available()


# ---- Chat 响应解析 / Rerank ----


def test_chat_rejects_malformed_response_and_empty_messages(tmp_path: Path) -> None:
    chat = ChatModel(FakeRouter(completion=SimpleNamespace(choices=[])), "chat-default")
    with pytest.raises(ModelResponseError):
        chat.complete([ChatMessage("user", "hi")])
    with pytest.raises(ValueError):
        chat.complete([])


def test_chat_complete_timeout_is_optional_and_forwarded(tmp_path: Path) -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="你好"), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=2, completion_tokens=1, total_tokens=3),
    )
    router = FakeRouter(completion=response)
    chat = ChatModel(router, "chat-default")

    chat.complete([ChatMessage("user", "hi")])
    assert "timeout" not in router.calls[0][1]

    chat.complete([ChatMessage("user", "hi")], timeout=1.5)
    assert router.calls[1][1]["timeout"] == 1.5

    for bad in (0, -1.0):
        with pytest.raises(ValueError, match="timeout"):
            chat.complete([ChatMessage("user", "hi")], timeout=bad)
    assert len(router.calls) == 2


def test_chat_complete_timeout_error_still_becomes_unavailable() -> None:
    error = litellm.exceptions.Timeout(message="slow", model="m", llm_provider="openai")
    chat = ChatModel(FakeRouter(error=error), "chat-default")
    with pytest.raises(ModelUnavailableError):
        chat.complete([ChatMessage("user", "hi")], timeout=0.5)


def test_reranker_sorts_by_score_and_validates_index() -> None:
    from rag_agent.model_gateway.reranker import Reranker

    response = SimpleNamespace(
        results=[
            {"index": 0, "relevance_score": 0.2},
            {"index": 2, "relevance_score": 0.9},
            SimpleNamespace(index=1, relevance_score=0.5),
        ]
    )
    router = FakeRouter(rerank=response)
    reranker = Reranker(router, "rerank-default")
    hits = reranker.rerank("q", ["a", "b", "c"], top_n=2)
    assert [(h.index, h.score) for h in hits] == [(2, 0.9), (1, 0.5)]
    assert router.calls[0][1]["top_n"] == 2
    assert asyncio.run(reranker.arerank("q", ["a", "b", "c"]))[0].index == 2
    assert reranker.rerank("q", []) == []

    bad = SimpleNamespace(results=[{"index": 9, "relevance_score": 1}])
    with pytest.raises(ModelResponseError, match="超出"):
        Reranker(FakeRouter(rerank=bad), "r").rerank("q", ["a"])


# ---- 异常翻译 ----


def _litellm_error(cls: Any, **extra: Any) -> Exception:
    return cls(message="boom", llm_provider="openai", model="m", **extra)


@pytest.mark.parametrize(
    "cls",
    [
        litellm.exceptions.RateLimitError,
        litellm.exceptions.ServiceUnavailableError,
        litellm.exceptions.InternalServerError,
        litellm.exceptions.APIConnectionError,
        litellm.exceptions.BadGatewayError,
    ],
)
def test_retryable_litellm_errors_become_unavailable(cls: type[Exception]) -> None:
    assert isinstance(translate_litellm_error(_litellm_error(cls)), ModelUnavailableError)


def test_timeout_becomes_unavailable() -> None:
    error = litellm.exceptions.Timeout(message="slow", model="m", llm_provider="openai")
    assert isinstance(translate_litellm_error(error), ModelUnavailableError)


@pytest.mark.parametrize(
    "cls",
    [
        litellm.exceptions.AuthenticationError,
        litellm.exceptions.BadRequestError,
        litellm.exceptions.NotFoundError,
    ],
)
def test_client_litellm_errors_become_request_errors(cls: type[Exception]) -> None:
    translated = translate_litellm_error(_litellm_error(cls))
    assert isinstance(translated, ModelRequestError)
    assert "boom" in str(translated)


def test_generic_api_error_uses_status_code() -> None:
    server = litellm.exceptions.APIError(status_code=502, message="x", llm_provider="p", model="m")
    client = litellm.exceptions.APIError(status_code=418, message="x", llm_provider="p", model="m")
    assert isinstance(translate_litellm_error(server), ModelUnavailableError)
    assert isinstance(translate_litellm_error(client), ModelRequestError)


def test_unknown_errors_pass_through_unchanged() -> None:
    bug = TypeError("编程错误不该被吞掉")
    assert translate_litellm_error(bug) is bug
    known = ModelResponseError("已经是统一异常")
    assert translate_litellm_error(known) is known
    with pytest.raises(TypeError):
        ChatModel(FakeRouter(error=bug), "m").complete([ChatMessage("user", "x")])


def test_translated_errors_are_gateway_errors() -> None:
    error = _litellm_error(litellm.exceptions.RateLimitError)
    with pytest.raises(ModelGatewayError) as info:
        ChatModel(FakeRouter(error=error), "m").complete([ChatMessage("user", "x")])
    assert isinstance(info.value, ModelUnavailableError)
    assert info.value.__cause__ is error


async def test_async_chat_through_real_litellm_router(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path, embedding_provider="litellm", model_config_path=_config_file(tmp_path)
    )
    chat = ModelGateway(settings).chat()
    messages = [ChatMessage("user", "hi")]
    result = await chat.acomplete(messages, temperature=0.1, max_tokens=16, timeout=1.5)
    assert result.text == "你好"
    assert result.finish_reason == "stop"
    assert result.model.startswith("gpt-4o")
    assert result.usage.total_tokens > 0
    assert not result.estimated

    stream = chat.astream(messages, temperature=0.1)
    assert "".join([delta async for delta in stream]) == "你好"
    assert stream.model.startswith("gpt-4o")
    assert stream.usage.total_tokens > 0
    assert not stream.estimated


async def test_acomplete_validates_request_and_forwards_options() -> None:
    router = FakeRouter(completion=SimpleNamespace(choices=[]))
    chat = ChatModel(router, "default")
    messages = [ChatMessage("user", "hi")]
    with pytest.raises(ValueError, match="timeout"):
        await chat.acomplete(messages, timeout=0)
    with pytest.raises(ValueError, match="messages"):
        await chat.acomplete([])
    with pytest.raises(ValueError, match="messages"):
        chat.astream([])
    assert not router.calls
    with pytest.raises(ModelResponseError, match="choices"):
        await chat.acomplete(messages, temperature=0, max_tokens=5, timeout=2)
    assert router.calls == [
        (
            "acompletion",
            {
                "model": "default",
                "messages": [{"role": "user", "content": "hi"}],
                "temperature": 0,
                "max_tokens": 5,
                "timeout": 2,
            },
        )
    ]


@pytest.mark.parametrize("reported", [True, False])
async def test_astream_yields_deltas_and_finalizes_usage(reported: bool) -> None:
    async def chunks() -> AsyncIterator[SimpleNamespace]:
        for delta in ["first", " second"]:
            yield SimpleNamespace(
                model="gpt-4o", choices=[SimpleNamespace(delta=SimpleNamespace(content=delta))]
            )
        if reported:
            yield SimpleNamespace(
                choices=[],
                usage=SimpleNamespace(prompt_tokens=2, completion_tokens=3, total_tokens=5),
            )

    router = FakeRouter(completion=chunks())
    stream = ChatModel(router, "default").astream(
        [ChatMessage("user", "hi")], temperature=0, max_tokens=5
    )
    assert not router.calls
    assert [delta async for delta in stream] == ["first", " second"]
    assert stream.model == "gpt-4o"
    assert stream.estimated is not reported
    if reported:
        assert stream.usage == Usage(2, 3, 5)
    else:
        assert stream.usage.prompt_tokens > 0
        assert stream.usage.completion_tokens > 0
    method, request = router.calls[0]
    assert method == "acompletion"
    assert request["stream"] and request["stream_options"] == {"include_usage": True}
    assert request["temperature"] == 0 and request["max_tokens"] == 5


async def test_async_chat_translates_startup_and_iteration_errors() -> None:
    error = _litellm_error(litellm.exceptions.Timeout)

    async def chunks() -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="prefix"))])
        raise error

    messages = [ChatMessage("user", "hi")]
    failing_chat = ChatModel(FakeRouter(error=error), "default")
    with pytest.raises(ModelUnavailableError) as complete_error:
        await failing_chat.acomplete(messages)
    assert complete_error.value.__cause__ is error
    with pytest.raises(ModelUnavailableError) as start_error:
        await anext(aiter(failing_chat.astream(messages)))
    assert start_error.value.__cause__ is error

    chat = ChatModel(FakeRouter(completion=chunks()), "default")
    iterator = aiter(chat.astream(messages))
    assert await anext(iterator) == "prefix"
    with pytest.raises(ModelUnavailableError) as iteration_error:
        await anext(iterator)
    assert iteration_error.value.__cause__ is error


@pytest.mark.parametrize("close_fails", [False, True])
async def test_astream_cancellation_closes_provider(close_fails: bool) -> None:
    waiting = asyncio.Event()
    closed = asyncio.Event()

    class ProviderStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            waiting.set()
            await asyncio.Future()

        async def aclose(self):
            closed.set()
            if close_fails:
                raise OSError("provider cleanup failed")

    chat = ChatModel(FakeRouter(completion=ProviderStream()), "default")
    iterator = aiter(chat.astream([ChatMessage("user", "hi")]))
    task = asyncio.create_task(anext(iterator))
    await asyncio.wait_for(waiting.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    assert closed.is_set()


@pytest.mark.parametrize("iteration_fails", [False, True])
async def test_astream_classifies_provider_failure_when_close_fails(iteration_fails: bool) -> None:
    error = _litellm_error(litellm.exceptions.BadRequestError)
    close_error = OSError("provider cleanup failed")

    class ProviderStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            if iteration_fails:
                raise error
            raise StopAsyncIteration

        async def aclose(self):
            raise close_error

    chat = ChatModel(FakeRouter(completion=ProviderStream()), "default")
    iterator = aiter(chat.astream([ChatMessage("user", "hi")]))
    if iteration_fails:
        with pytest.raises(ModelRequestError) as caught:
            await anext(iterator)
        assert caught.value.__cause__ is error
    else:
        with pytest.raises(OSError) as caught:
            await anext(iterator)
        assert caught.value is close_error


async def test_arerank_runs_inside_existing_loop() -> None:
    from rag_agent.model_gateway.reranker import Reranker

    router = FakeRouter(rerank=SimpleNamespace(results=[{"index": 0, "relevance_score": 0.8}]))
    hits = await Reranker(router, "rerank-default").arerank("q", ["a"], top_n=1)
    assert [(hit.index, hit.score) for hit in hits] == [(0, 0.8)]
    assert router.calls == [
        ("arerank", {"model": "rerank-default", "query": "q", "documents": ["a"], "top_n": 1})
    ]
