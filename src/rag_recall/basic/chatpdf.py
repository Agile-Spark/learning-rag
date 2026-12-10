"""基础 PDF 向量检索问答。"""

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

from libs.format import render_template
from libs.provider import LLMProvider, create_provider

_ANSWER_PROMPT = _RECALL_ROOT / "common" / "prompts" / "answer.j2"


class BasicChatPDF:
    """PDF → FAISS 相似度检索 → LLM 回答。"""

    def __init__(
        self,
        provider: str | LLMProvider = "deepseek",
        model: str | None = None,
        *,
        embedding_backend: str = "local",
        embedding_model: str | None = None,
        embedding_dimensions: int | None = None,
    ):
        """初始化基础 PDF 问答器。

        参数:
            provider: Provider 名称（如 deepseek / qianwen）或已构造的 LLMProvider
            model: 覆盖默认聊天模型
            embedding_backend: ``local``（默认）或 ``provider`` 远程 embedding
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
            pdf_path: PDF 路径，默认 assets/客户经理考核办法.pdf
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

    def ask(self, query: str, *, k: int = 10) -> tuple[str, set]:
        """相似度检索并生成回答。

        参数:
            query: 用户问题
            k: 召回文档数，默认 10

        返回:
            (回答文本, 来源页码集合)
        """
        if self.knowledge_base is None:
            raise RuntimeError("请先调用 load_or_build() 加载知识库")

        docs = self.knowledge_base.similarity_search(query, k=k)
        context = "\n\n".join(doc.page_content for doc in docs)
        prompt = render_template(_ANSWER_PROMPT, {"context": context, "query": query})
        answer = self.provider.chat(prompt, temperature=0.3)

        page_info = getattr(self.knowledge_base, "page_info", {}) or {}
        pages: set = set()
        for doc in docs:
            pages.add(page_info.get(doc.page_content.strip(), "未知"))
        return answer, pages
