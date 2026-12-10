"""多查询扩展召回的 PDF 问答。"""

from __future__ import annotations

import sys
from pathlib import Path

_RECALL_ROOT = Path(__file__).resolve().parents[1]
if str(_RECALL_ROOT) not in sys.path:
    sys.path.insert(0, str(_RECALL_ROOT))

from common.embeddings import create_embeddings
from common.paths import DEFAULT_PDF_PATH, VECTOR_DB_DIR
from common.pdf_store import PDFKnowledgeStore
from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document

from libs.format import render_template
from libs.provider import LLMProvider, create_provider

_PROMPTS = _RECALL_ROOT / "common" / "prompts"
_ANSWER_PROMPT = _PROMPTS / "answer.j2"
_MULTI_QUERY_PROMPT = _PROMPTS / "multi_queries.j2"


class MultiQueryChatPDF:
    """多查询变体检索 + LLM 回答。"""

    def __init__(
        self,
        provider: str | LLMProvider = "deepseek",
        model: str | None = None,
        *,
        embedding_backend: str = "local",
        embedding_model: str | None = None,
        embedding_dimensions: int | None = None,
    ):
        """初始化多查询 PDF 问答器。

        参数:
            provider: Provider 名称或已构造的 LLMProvider
            model: 覆盖默认聊天模型
            embedding_backend: ``local``（默认）或 ``provider``
            embedding_model: 覆盖嵌入模型名
            embedding_dimensions: 远程 embedding 可选维度
        """
        if isinstance(provider, LLMProvider):
            self.provider = provider
            if model:
                self.provider.chat_model = model
        else:
            self.provider = create_provider(provider, model=model)

        self.embeddings = create_embeddings(
            embedding_backend,
            provider=self.provider,
            model=embedding_model,
            dimensions=embedding_dimensions,
        )
        self.store = PDFKnowledgeStore(self.embeddings)
        self.knowledge_base: FAISS | None = None

    def load_or_build(
        self,
        pdf_path: str | Path | None = None,
        vector_db_path: str | Path | None = None,
        *,
        force_rebuild: bool = False,
    ) -> FAISS:
        """加载或从 PDF 构建向量库。

        参数:
            pdf_path: PDF 路径，默认示例考核办法
            vector_db_path: 向量库目录，默认 data/vector_db
            force_rebuild: 强制重建

        返回:
            FAISS 向量库
        """
        kb, _ = self.store.load_or_build(
            pdf_path or DEFAULT_PDF_PATH,
            vector_db_path or VECTOR_DB_DIR,
            force_rebuild=force_rebuild,
        )
        self.knowledge_base = kb
        return kb

    def generate_multi_queries(self, query: str, *, num_queries: int = 3) -> list[str]:
        """用大模型生成多角度查询变体。

        参数:
            query: 用户原始问题
            num_queries: 额外变体条数，默认 3

        返回:
            原始问题与变体查询组成的列表
        """
        prompt = render_template(
            _MULTI_QUERY_PROMPT,
            {"query": query, "num_queries": num_queries},
        )
        response = self.provider.chat(prompt, temperature=0.3)
        variants = [q.strip() for q in response.strip().split("\n") if q.strip()]
        return [query] + variants[:num_queries]

    def multi_query_search(
        self, query: str, *, k: int = 4, num_queries: int = 3
    ) -> list[Document]:
        """对多条查询变体分别检索并合并去重。

        参数:
            query: 用户原始问题
            k: 每条查询返回的文档数，默认 4
            num_queries: 额外变体条数，默认 3

        返回:
            去重后的 Document 列表
        """
        if self.knowledge_base is None:
            raise RuntimeError("请先调用 load_or_build() 加载知识库")

        queries = self.generate_multi_queries(query, num_queries=num_queries)
        print(f"生成的查询变体: {queries}")

        seen: set[str] = set()
        unique_docs: list[Document] = []
        for q in queries:
            for doc in self.knowledge_base.similarity_search(q, k=k):
                if doc.page_content not in seen:
                    seen.add(doc.page_content)
                    unique_docs.append(doc)
        return unique_docs

    def ask(self, query: str, *, k: int = 4, num_queries: int = 3) -> tuple[str, set]:
        """多查询检索上下文并生成答案与来源页码。

        参数:
            query: 用户问题
            k: 每条查询召回数，默认 4
            num_queries: 额外变体数，默认 3

        返回:
            (回答文本, 来源页码集合)
        """
        docs = self.multi_query_search(query, k=k, num_queries=num_queries)
        print(f"找到 {len(docs)} 个相关文档")

        context = "\n\n".join(doc.page_content for doc in docs)
        prompt = render_template(_ANSWER_PROMPT, {"context": context, "query": query})
        answer = self.provider.chat(prompt, temperature=0.3)

        page_info = getattr(self.knowledge_base, "page_info", {}) or {}
        pages = {page_info.get(doc.page_content.strip(), "未知") for doc in docs}
        return answer, pages
