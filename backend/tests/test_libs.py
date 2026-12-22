"""libs 共享库的离线冒烟测试。"""

from __future__ import annotations

import pytest

from libs.format import render_template
from libs.helpers import parse_json_response
from libs.provider import create_provider, list_providers


def test_list_providers() -> None:
    assert list_providers() == ["deepseek", "qianwen"]


def test_render_template_literal_context() -> None:
    assert render_template("{{ a }}-{{ b }}", "{a:1,b:2}") == "1-2"


def test_parse_json_response_default_on_failure() -> None:
    assert parse_json_response("", default={"items": []}) == {"items": []}


def test_create_provider_without_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DASHSCOPE_API_KEY", "QIANWEN_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError):
        create_provider("qianwen", load_dotenv_file=False)


def test_create_provider_with_explicit_key_makes_no_network_call() -> None:
    provider = create_provider("deepseek", api_key="sk-test", load_dotenv_file=False)
    assert provider.chat_model == "deepseek-chat"
