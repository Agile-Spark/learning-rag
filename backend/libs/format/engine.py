"""基于 Jinja2 的通用字符串模板引擎。"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jinja2 import (
    BaseLoader,
    Environment,
    FileSystemLoader,
    StrictUndefined,
    TemplateError,
)

_BARE_KEY_RE = re.compile(r"([{\[,]\s*)([A-Za-z_][\w]*)(\s*:)")
_TEMPLATE_SUFFIXES = {".j2", ".jinja", ".jinja2"}


def normalize_context(context: Any) -> dict[str, Any]:
    """将结构化替换内容规范为字典。

    参数:
        context: 字典、JSON 字符串、类 dict 字面量字符串（如 `{a:111,b:22222}`），
            或带 model_dump/dict 方法的对象

    返回:
        可用于模板渲染的普通字典

    抛出:
        TypeError: 无法识别的类型
        ValueError: 字符串无法解析为对象字典
    """
    if context is None:
        return {}

    if isinstance(context, Mapping):
        return dict(context)

    if hasattr(context, "model_dump") and callable(context.model_dump):
        data = context.model_dump()
        if isinstance(data, Mapping):
            return dict(data)

    if hasattr(context, "dict") and callable(context.dict):
        data = context.dict()
        if isinstance(data, Mapping):
            return dict(data)

    if isinstance(context, str):
        return _parse_context_string(context)

    raise TypeError(
        f"不支持的 context 类型: {type(context)!r}，"
        "请传入 dict / JSON 字符串 / `{a:1,b:2}` 形式字符串"
    )


def _parse_context_string(raw: str) -> dict[str, Any]:
    """解析字符串形式的结构化替换内容。

    参数:
        raw: JSON 或类 dict 字面量，如 `{"a":111}` / `{a:111,b:22222}`

    返回:
        解析后的字典

    抛出:
        ValueError: 解析失败或结果不是字典
    """
    text = raw.strip()
    if not text:
        return {}

    candidates = [text]
    quoted = _BARE_KEY_RE.sub(r'\1"\2"\3', text)
    if quoted != text:
        candidates.append(quoted)

    last_error: Exception | None = None
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_error = exc
            continue
        if not isinstance(data, Mapping):
            raise ValueError(f"替换内容必须是对象/字典，实际为: {type(data)!r}")
        return dict(data)

    raise ValueError(
        f"无法解析替换内容: {raw!r}"
        + (f"；原因: {last_error}" if last_error else "")
    )


def resolve_template_path(template: str | Path) -> Path | None:
    """判断 template 是否为可读的 Jinja2 模板文件路径。

    参数:
        template: 模板字符串或文件路径（支持 .j2 / .jinja / .jinja2）

    返回:
        解析后的绝对路径；不是模板文件时返回 None
    """
    if isinstance(template, Path):
        path = template.expanduser()
    elif isinstance(template, str):
        text = template.strip()
        # 含换行的多行内容视为内联模板，不是路径
        if "\n" in text or "{{" in text or "{%" in text:
            return None
        path = Path(text).expanduser()
    else:
        return None

    if path.suffix.lower() not in _TEMPLATE_SUFFIXES:
        return None
    if not path.is_file():
        raise FileNotFoundError(f"模板文件不存在: {path.resolve()}")
    return path.resolve()


def undefined_silent():
    """构造静默未定义变量类型（渲染为空字符串）。

    参数:
        无

    返回:
        Jinja2 Undefined 子类
    """
    from jinja2 import Undefined

    class SilentUndefined(Undefined):
        def _fail_with_undefined_error(self, *args, **kwargs):  # noqa: ANN002, ANN003
            return ""

        def __str__(self) -> str:
            return ""

        def __iter__(self):
            return iter(())

        def __bool__(self) -> bool:
            return False

    return SilentUndefined


class StringTemplateEngine:
    """基于 Jinja2 的字符串模板引擎，支持提示词模板 + 结构化变量替换。"""

    def __init__(
        self,
        *,
        strict: bool = True,
        autoescape: bool = False,
        encoding: str = "utf-8",
    ):
        """初始化模板引擎。

        参数:
            strict: 为 True 时未定义变量会报错；False 时渲染为空字符串
            autoescape: 是否开启 HTML 自动转义，提示词场景默认关闭
            encoding: 读取 .j2 等模板文件时的编码，默认 utf-8

        返回:
            无
        """
        self.strict = strict
        self.autoescape = autoescape
        self.encoding = encoding
        self._undefined = StrictUndefined if strict else undefined_silent()
        self._string_env = Environment(
            loader=BaseLoader(),
            undefined=self._undefined,
            autoescape=autoescape,
            keep_trailing_newline=True,
        )

    def _file_env(self, template_dir: Path) -> Environment:
        """按模板所在目录构造支持 include/extends 的 Environment。

        参数:
            template_dir: 模板文件所在目录

        返回:
            绑定 FileSystemLoader 的 Jinja2 Environment
        """
        return Environment(
            loader=FileSystemLoader(str(template_dir), encoding=self.encoding),
            undefined=self._undefined,
            autoescape=self.autoescape,
            keep_trailing_newline=True,
        )

    def render(self, template: str | Path, context: Any = None) -> str:
        """用结构化内容渲染提示词模板。

        参数:
            template: Jinja2 模板字符串，或 `.j2` / `.jinja` / `.jinja2` 文件路径
            context: 替换内容，支持 dict、JSON 字符串或 ``{a:111,b:22222}``

        返回:
            渲染后的最终字符串

        抛出:
            FileNotFoundError: 传入了模板路径但文件不存在
            ValueError: 模板语法错误、缺变量（strict 模式）或 context 无法解析
        """
        if template is None:
            raise ValueError("template 不能为空")

        variables = normalize_context(context)
        template_path = resolve_template_path(template)

        try:
            if template_path is not None:
                env = self._file_env(template_path.parent)
                jinja_template = env.get_template(template_path.name)
            else:
                jinja_template = self._string_env.from_string(str(template))
            return jinja_template.render(**variables)
        except TemplateError as exc:
            raise ValueError(f"模板渲染失败: {exc}") from exc


_default_engine = StringTemplateEngine(strict=True)


def render_template(
    template: str | Path,
    context: Any = None,
    *,
    strict: bool = True,
) -> str:
    """便捷方法：渲染提示词模板并返回最终文本。

    参数:
        template: Jinja2 模板字符串，或 `.j2` / `.jinja` / `.jinja2` 文件路径
        context: 结构化替换内容，例如 ``{"a": 111, "b": 22222}`` 或 ``{a:111,b:22222}``
        strict: 是否在变量缺失时抛错，默认 True

    返回:
        完成变量替换后的字符串
    """
    if strict == _default_engine.strict:
        engine = _default_engine
    else:
        engine = StringTemplateEngine(strict=strict)
    return engine.render(template, context)
