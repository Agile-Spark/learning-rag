"""混合检索 + BGE Rerank 精排的 PDF 问答。"""

from __future__ import annotations

import sys
from pathlib import Path

_RECALL_ROOT = Path(__file__).resolve().parents[1]
if str(_RECALL_ROOT) not in sys.path:
    sys.path.insert(0, str(_RECALL_ROOT))
_DIR = Path(__file__).resolve().parent
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import torch
from common.embeddings import create_embeddings
from common.paths import DEFAULT_PDF_PATH, MODELS_DIR, VECTOR_DB_HYBRID_DIR
from common.pdf_store import PDFKnowledgeStore
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from modelscope import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    snapshot_download,
)
from search import HybridRetriever

from libs.format import render_template
from libs.provider import LLMProvider, create_provider

_PROMPTS = _RECALL_ROOT / "common" / "prompts"
_ANSWER_PROMPT = _PROMPTS / "answer.j2"
_MULTI_QUERY_PROMPT = _PROMPTS / "multi_queries.j2"


class Reranker:
    """基于 ModelScope 的 Rerank 模型。"""

    def __init__(
        self,
        model_name: str = "BAAI/bge-reranker-base",
        cache_dir: str | Path | None = None,
    ):
        """从 ModelScope 下载并加载序列分类重排序模型。

        参数:
            model_name: ModelScope 模型 ID，默认 BAAI/bge-reranker-base
            cache_dir: 本地模型缓存目录，默认 rag_recall/models
        """
        if cache_dir is None:
            cache_dir = MODELS_DIR
        cache_dir = Path(cache_dir)
        print(f"正在加载Rerank模型: {model_name}")
        print(f"模型缓存目录: {cache_dir}")
        cache_dir.mkdir(parents=True, exist_ok=True)

        model_dir = snapshot_download(model_name, cache_dir=str(cache_dir))
        print(f"模型已下载到: {model_dir}")

        self.tokenizer = AutoTokenizer.from_pretrained(model_dir)
        self.model = AutoModelForSequenceClassification.from_pretrained(model_dir)
        self.model.eval()
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model.to(self.device)
        print(f"Rerank模型已加载，使用设备: {self.device}")

    def rerank(
        self,
        query: str,
        documents: list[Document],
        top_k: int | None = None,
    ) -> list[Document]:
        """按查询与文档相关性分数重排序。

        参数:
            query: 用户查询文本
            documents: 待重排的 Document 列表
            top_k: 保留文档数；None 表示全部返回

        返回:
            按 rerank_score 降序排列的 Document 列表
        """
        if not documents:
            return []

        pairs = [[query, doc.page_content] for doc in documents]
        with torch.no_grad():
            inputs = self.tokenizer(
                pairs,
                padding=True,
                truncation=True,
                max_length=512,
                return_tensors="pt",
            ).to(self.device)
            scores = self.model(**inputs).logits.squeeze(-1).cpu().tolist()

        if isinstance(scores, float):
            scores = [scores]

        scored_docs = sorted(zip(documents, scores, strict=False), key=lambda x: x[1], reverse=True)
        results = []
        for doc, score in scored_docs:
            doc.metadata["rerank_score"] = score
            results.append(doc)
        if top_k is not None:
            results = results[:top_k]
        return results


class HybridRerankChatPDF:
    """混合召回 + Rerank 精排 + LLM 回答。"""

    def __init__(
        self,
        provider: str | LLMProvider = "deepseek",
        model: str | None = None,
        *,
        embedding_backend: str = "local",
        embedding_model: str | None = None,
        embedding_dimensions: int | None = None,
        alpha: float = 0.5,
        rerank_model: str = "BAAI/bge-reranker-base",
        rerank_cache_dir: str | Path | None = None,
    ):
        """初始化混合检索 + Rerank 问答器。

        参数:
            provider: Provider 名称或已构造的 LLMProvider
            model: 覆盖默认聊天模型
            embedding_backend: ``local``（默认）或 ``provider``
            embedding_model: 覆盖嵌入模型名
            embedding_dimensions: 远程 embedding 可选维度
            alpha: 向量分融合权重
            rerank_model: ModelScope rerank 模型 ID
            rerank_cache_dir: rerank 模型缓存目录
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
        self.reranker = Reranker(model_name=rerank_model, cache_dir=rerank_cache_dir)

    def load_or_build(
        self,
        pdf_path: str | Path | None = None,
        vector_db_path: str | Path | None = None,
        *,
        force_rebuild: bool = False,
    ) -> FAISS:
        """加载或构建向量库与混合检索器。

        参数:
            pdf_path: PDF 路径
            vector_db_path: 向量库目录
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
            chunks = list(getattr(kb, "page_info", {}) or {})
        self.knowledge_base = kb
        self.chunks = chunks
        self.hybrid_retriever = HybridRetriever(chunks, kb, alpha=self.alpha)
        print("混合检索器已创建 (BM25 + Vector)")
        return kb

    def generate_multi_queries(self, query: str, *, num_queries: int = 3) -> list[str]:
        """生成多角度查询变体。

        参数:
            query: 用户原始问题
            num_queries: 额外变体条数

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

    def search_with_rerank(
        self,
        query: str,
        *,
        initial_k: int = 10,
        final_k: int = 4,
        num_queries: int = 3,
    ) -> list[Document]:
        """多查询混合召回后再 Rerank。

        参数:
            query: 用户问题
            initial_k: 每条混合检索召回候选数
            final_k: Rerank 后保留数
            num_queries: 额外变体数

        返回:
            精排后的 Document 列表
        """
        if self.hybrid_retriever is None:
            raise RuntimeError("请先调用 load_or_build() 加载知识库")

        queries = self.generate_multi_queries(query, num_queries=num_queries)
        print(f"生成的查询变体: {queries}")

        seen: set[str] = set()
        candidates: list[Document] = []
        for q in queries:
            for doc in self.hybrid_retriever.search(q, k=initial_k):
                if doc.page_content not in seen:
                    seen.add(doc.page_content)
                    candidates.append(doc)

        print(f"初步召回 {len(candidates)} 个候选文档")
        reranked = self.reranker.rerank(query, candidates, top_k=final_k)
        print(f"Rerank后保留 {len(reranked)} 个文档")
        return reranked

    def ask(
        self,
        query: str,
        *,
        initial_k: int = 10,
        final_k: int = 4,
        num_queries: int = 3,
    ) -> tuple[str, set]:
        """混合检索 + Rerank 后生成答案。

        参数:
            query: 用户问题
            initial_k: 召回候选数
            final_k: 精排保留数
            num_queries: 额外变体数

        返回:
            (回答文本, 来源页码集合)
        """
        docs = self.search_with_rerank(
            query,
            initial_k=initial_k,
            final_k=final_k,
            num_queries=num_queries,
        )
        context = "\n\n".join(doc.page_content for doc in docs)
        prompt = render_template(_ANSWER_PROMPT, {"context": context, "query": query})
        answer = self.provider.chat(prompt, temperature=0.3)

        page_info = getattr(self.knowledge_base, "page_info", {}) or {}
        pages = {page_info.get(doc.page_content.strip(), "未知") for doc in docs}
        return answer, pages
