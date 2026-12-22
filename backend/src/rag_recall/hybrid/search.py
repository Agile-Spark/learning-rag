"""BM25 + 向量混合检索的 PDF 问答。"""

from __future__ import annotations

import sys
from pathlib import Path

_RECALL_ROOT = Path(__file__).resolve().parents[1]
if str(_RECALL_ROOT) not in sys.path:
    sys.path.insert(0, str(_RECALL_ROOT))

import jieba
from common.embeddings import create_embeddings
from common.paths import DEFAULT_PDF_PATH, VECTOR_DB_HYBRID_DIR
from common.pdf_store import PDFKnowledgeStore
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from rank_bm25 import BM25Okapi

from libs.format import render_template
from libs.provider import LLMProvider, create_provider

_PROMPTS = _RECALL_ROOT / "common" / "prompts"
_ANSWER_PROMPT = _PROMPTS / "answer.j2"
_MULTI_QUERY_PROMPT = _PROMPTS / "multi_queries.j2"


def tokenize_chinese(text: str) -> list[str]:
    """对中文文本进行 jieba 分词。

    参数:
        text: 待分词的字符串

    返回:
        分词后的词元列表
    """
    return list(jieba.cut(text))


class HybridRetriever:
    """混合检索器: BM25 + Vector。"""

    def __init__(self, chunks: list[str], vectorstore: FAISS, alpha: float = 0.5):
        """初始化 BM25 与向量检索融合的混合检索器。

        参数:
            chunks: 用于 BM25 索引的文本块列表
            vectorstore: 已构建的 FAISS 向量存储
            alpha: 向量分在融合中的权重，取值 0–1，BM25 权重为 1-alpha
        """
        self.chunks = chunks
        self.vectorstore = vectorstore
        self.alpha = alpha
        tokenized_chunks = [tokenize_chinese(chunk) for chunk in chunks]
        self.bm25 = BM25Okapi(tokenized_chunks)
        self.chunk_to_idx = {chunk: idx for idx, chunk in enumerate(chunks)}

    def search(self, query: str, k: int = 4) -> list[Document]:
        """融合 BM25 与向量相似度分数并返回 Top-K 文档。

        参数:
            query: 用户查询文本
            k: 返回的文档数量，默认 4

        返回:
            带 hybrid_score 元数据的 Document 列表
        """
        tokenized_query = tokenize_chinese(query)
        bm25_scores = self.bm25.get_scores(tokenized_query)
        max_bm25 = max(bm25_scores) if max(bm25_scores) > 0 else 1
        bm25_scores_normalized = [s / max_bm25 for s in bm25_scores]

        vector_results = self.vectorstore.similarity_search_with_score(
            query, k=len(self.chunks)
        )
        vector_scores: dict[int, float] = {}
        max_distance = (
            max(score for _, score in vector_results) if vector_results else 1
        )
        for doc, distance in vector_results:
            idx = self.chunk_to_idx.get(doc.page_content)
            if idx is not None:
                vector_scores[idx] = (
                    1 - (distance / max_distance) if max_distance > 0 else 0
                )

        hybrid_scores = []
        for idx in range(len(self.chunks)):
            combined = (
                self.alpha * vector_scores.get(idx, 0)
                + (1 - self.alpha) * bm25_scores_normalized[idx]
            )
            hybrid_scores.append((idx, combined))

        hybrid_scores.sort(key=lambda x: x[1], reverse=True)
        return [
            Document(
                page_content=self.chunks[idx],
                metadata={"hybrid_score": score},
            )
            for idx, score in hybrid_scores[:k]
        ]


class HybridChatPDF:
    """混合检索（BM25+向量）+ 多查询 + LLM 回答。"""

    def __init__(
        self,
        provider: str | LLMProvider = "deepseek",
        model: str | None = None,
        *,
        embedding_backend: str = "local",
        embedding_model: str | None = None,
        embedding_dimensions: int | None = None,
        alpha: float = 0.5,
    ):
        """初始化混合检索 PDF 问答器。

        参数:
            provider: Provider 名称或已构造的 LLMProvider
            model: 覆盖默认聊天模型
            embedding_backend: ``local``（默认）或 ``provider``
            embedding_model: 覆盖嵌入模型名
            embedding_dimensions: 远程 embedding 可选维度
            alpha: 向量分融合权重，默认 0.5
        """
        if isinstance(provider, LLMProvider):
            self.provider = provider
            if model:
                self.provider.chat_model = model
        else:
            self.provider = create_provider(provider, model=model)

        self.alpha = alpha
        self.embeddings = create_embeddings(
            embedding_backend,
            provider=self.provider,
            model=embedding_model,
            dimensions=embedding_dimensions,
        )
        self.store = PDFKnowledgeStore(self.embeddings)
        self.knowledge_base: FAISS | None = None
        self.chunks: list[str] = []
        self.hybrid_retriever: HybridRetriever | None = None

    def load_or_build(
        self,
        pdf_path: str | Path | None = None,
        vector_db_path: str | Path | None = None,
        *,
        force_rebuild: bool = False,
    ) -> FAISS:
        """加载或构建混合检索所需的向量库与 chunks。

        参数:
            pdf_path: PDF 路径
            vector_db_path: 向量库目录，默认 data/vector_db_hybrid
            force_rebuild: 强制重建

        返回:
            FAISS 向量库
        """
        kb, chunks = self.store.load_or_build(
            pdf_path or DEFAULT_PDF_PATH,
            vector_db_path or VECTOR_DB_HYBRID_DIR,
            save_chunks=True,
            force_rebuild=force_rebuild,
        )
        if not chunks:
            # 旧库可能无 chunks.pkl，从 page_info 的 key 恢复
            chunks = list(getattr(kb, "page_info", {}) or {})
        self.knowledge_base = kb
        self.chunks = chunks
        self.hybrid_retriever = HybridRetriever(chunks, kb, alpha=self.alpha)
        print(f"混合检索器已创建 (BM25 + Vector, alpha={self.alpha})")
        return kb

    def generate_multi_queries(self, query: str, *, num_queries: int = 3) -> list[str]:
        """生成多角度查询变体。

        参数:
            query: 用户原始问题
            num_queries: 额外变体条数，默认 3

        返回:
            原始问题与变体列表
        """
        prompt = render_template(
            _MULTI_QUERY_PROMPT,
            {"query": query, "num_queries": num_queries},
        )
        response = self.provider.chat(prompt, temperature=0.3)
        variants = [q.strip() for q in response.strip().split("\n") if q.strip()]
        return [query] + variants[:num_queries]

    def hybrid_multi_query_search(
        self, query: str, *, k: int = 4, num_queries: int = 3
    ) -> list[Document]:
        """多查询 + 混合检索并去重。

        参数:
            query: 用户问题
            k: 每条查询召回数
            num_queries: 额外变体数

        返回:
            去重后的 Document 列表
        """
        if self.hybrid_retriever is None:
            raise RuntimeError("请先调用 load_or_build() 加载知识库")

        queries = self.generate_multi_queries(query, num_queries=num_queries)
        print(f"生成的查询变体: {queries}")

        seen: set[str] = set()
        unique_docs: list[Document] = []
        for q in queries:
            for doc in self.hybrid_retriever.search(q, k=k):
                if doc.page_content not in seen:
                    seen.add(doc.page_content)
                    unique_docs.append(doc)
        return unique_docs

    def ask(self, query: str, *, k: int = 4, num_queries: int = 3) -> tuple[str, set]:
        """混合多查询检索并由大模型生成答案。

        参数:
            query: 用户问题
            k: 每条查询召回数
            num_queries: 额外变体数

        返回:
            (回答文本, 来源页码集合)
        """
        docs = self.hybrid_multi_query_search(query, k=k, num_queries=num_queries)
        print(f"找到 {len(docs)} 个相关文档")

        context = "\n\n".join(doc.page_content for doc in docs)
        prompt = render_template(_ANSWER_PROMPT, {"context": context, "query": query})
        answer = self.provider.chat(prompt, temperature=0.3)

        page_info = getattr(self.knowledge_base, "page_info", {}) or {}
        pages = {page_info.get(doc.page_content.strip(), "未知") for doc in docs}
        return answer, pages
