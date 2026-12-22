"""BM25 用的中文分词。

- jieba：词级切分（搜索引擎模式，长词会额外切出子词），精度高，首次调用约 0.3s 加载词典。
- bigram：中文按相邻二字切分，英文数字按词；零依赖，召回稳，精度略低。

索引与查询必须使用同一个分词器。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

TOKENIZERS = ("bigram", "jieba")
# 默认 bigram：在 R12 近义查询上不比 jieba 差，且零依赖、无需词典。见 tests/model 的模式对比。
DEFAULT_TOKENIZER = "bigram"

# 只放高频虚词和问句词，避免它们在查询里贡献噪声；不要往里堆业务词。
STOPWORDS = frozenset(
    "的 了 是 在 和 与 及 或 也 就 都 而 并 把 被 对 于 为 以 其 之 "
    "怎么 怎样 如何 什么 哪些 哪个 多少 是否 能否 可否 吗 呢 吧 啊 "
    "有 无 不 可 应 需 要 该 本 这 那".split()
)

_WORD_CHAR = re.compile(r"\w")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9_]+")
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")

Tokenizer = Callable[[str], list[str]]


def _clean(tokens: list[str]) -> list[str]:
    result = []
    for token in tokens:
        token = token.strip().lower()
        if token and _WORD_CHAR.search(token) and token not in STOPWORDS:
            result.append(token)
    return result


def tokenize_jieba(text: str) -> list[str]:
    import jieba

    jieba.setLogLevel(logging.WARNING)
    return _clean(list(jieba.cut_for_search(text)))


def tokenize_bigram(text: str) -> list[str]:
    tokens: list[str] = []
    for run in _CJK_RUN.findall(text):
        if _CJK_CHAR.match(run):
            if len(run) == 1:
                tokens.append(run)
            else:
                tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
        else:
            tokens.append(run.lower())
    return tokens


def get_tokenizer(name: str) -> Tokenizer:
    if name == "jieba":
        return tokenize_jieba
    if name == "bigram":
        return tokenize_bigram
    raise ValueError(f"未知分词器 {name}，可选：{'、'.join(TOKENIZERS)}。")
