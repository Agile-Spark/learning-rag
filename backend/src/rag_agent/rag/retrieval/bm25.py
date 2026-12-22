"""内存 BM25（Okapi，Lucene 风格 idf，保证非负）。

只做倒排索引加打分，不依赖第三方库。语料是一次性的快照，更新时整体重建。
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict


class Bm25Index:
    def __init__(self, documents: list[list[str]], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.size = len(documents)
        self._lengths = [len(tokens) for tokens in documents]
        self._avg_length = (sum(self._lengths) / self.size) if self.size else 0.0
        self._postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for doc_index, tokens in enumerate(documents):
            for term, freq in Counter(tokens).items():
                self._postings[term].append((doc_index, freq))
        self._idf = {
            term: math.log(1 + (self.size - len(postings) + 0.5) / (len(postings) + 0.5))
            for term, postings in self._postings.items()
        }

    def search(self, query_tokens: list[str], top_k: int) -> list[tuple[int, float]]:
        """返回 [(文档下标, 分数)]，分数降序；没有任何查询词命中的文档不返回。"""
        if not self.size or top_k < 1:
            return []
        scores: dict[int, float] = defaultdict(float)
        for term in set(query_tokens):
            postings = self._postings.get(term)
            if not postings:
                continue
            idf = self._idf[term]
            for doc_index, freq in postings:
                norm = 1 - self.b + self.b * self._lengths[doc_index] / self._avg_length
                scores[doc_index] += idf * freq * (self.k1 + 1) / (freq + self.k1 * norm)
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return ranked[:top_k]
