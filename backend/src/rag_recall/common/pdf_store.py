"""PDF 抽取、切分与 FAISS 向量库读写。"""

from __future__ import annotations

import pickle
from pathlib import Path

from langchain_community.vectorstores import FAISS
from langchain_core.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from PyPDF2 import PdfReader


def extract_text_with_page_numbers(pdf: PdfReader) -> tuple[str, list[int]]:
    """从 PDF 提取全文，并按字符粒度记录页码。

    参数:
        pdf: PyPDF2 的 PDF 阅读器对象

    返回:
        全文文本与字符级页码列表组成的二元组
    """
    text = ""
    char_page_mapping: list[int] = []

    for page_number, page in enumerate(pdf.pages, start=1):
        extracted_text = page.extract_text()
        if extracted_text:
            text += extracted_text
            char_page_mapping.extend([page_number] * len(extracted_text))
        else:
            print(f"No text found on page {page_number}.")

    return text, char_page_mapping


def _build_page_info(
    text: str, chunks: list[str], char_page_mapping: list[int]
) -> dict[str, int]:
    """为每个 chunk 推断归属页码（取块内出现最多的页）。"""
    page_info: dict[str, int] = {}
    current_pos = 0
    for chunk in chunks:
        chunk_start = current_pos
        chunk_end = current_pos + len(chunk)
        chunk_pages = char_page_mapping[chunk_start:chunk_end]
        if chunk_pages:
            page_counts: dict[int, int] = {}
            for page in chunk_pages:
                page_counts[page] = page_counts.get(page, 0) + 1
            page_info[chunk] = max(page_counts, key=page_counts.get)
        else:
            # 回退：在原文中定位片段
            start_idx = text.find(chunk[: min(100, len(chunk))])
            if start_idx >= 0 and start_idx < len(char_page_mapping):
                page_info[chunk] = char_page_mapping[start_idx]
            else:
                page_info[chunk] = 1
        current_pos = chunk_end
    return page_info


class PDFKnowledgeStore:
    """基于 PDF 的 FAISS 知识库构建 / 加载。"""

    def __init__(
        self,
        embeddings: Embeddings,
        *,
        chunk_size: int = 1000,
        chunk_overlap: int = 200,
    ):
        """初始化知识库工具。

        参数:
            embeddings: LangChain Embeddings 实例
            chunk_size: 文本切分大小，默认 1000
            chunk_overlap: 切分重叠长度，默认 200
        """
        self.embeddings = embeddings
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    def build_from_pdf(
        self,
        pdf_path: str | Path,
        *,
        save_path: str | Path | None = None,
        save_chunks: bool = False,
    ) -> tuple[FAISS, list[str]]:
        """从 PDF 构建 FAISS 向量库。

        参数:
            pdf_path: PDF 文件路径
            save_path: 可选持久化目录
            save_chunks: 是否额外保存 chunks.pkl（混合检索需要）

        返回:
            (FAISS 向量库, 文本块列表)
        """
        pdf_reader = PdfReader(str(pdf_path))
        text, char_page_mapping = extract_text_with_page_numbers(pdf_reader)
        print(f"提取的文本长度: {len(text)} 个字符。")
        return self.build_from_text(
            text,
            char_page_mapping,
            save_path=save_path,
            save_chunks=save_chunks,
        )

    def build_from_text(
        self,
        text: str,
        char_page_mapping: list[int],
        *,
        save_path: str | Path | None = None,
        save_chunks: bool = False,
    ) -> tuple[FAISS, list[str]]:
        """切分文本并构建带页码元数据的 FAISS 库。

        参数:
            text: 全文
            char_page_mapping: 与 text 逐字符对应的页码
            save_path: 可选持久化目录
            save_chunks: 是否保存 chunks.pkl

        返回:
            (FAISS 向量库, 文本块列表)
        """
        splitter = RecursiveCharacterTextSplitter(
            separators=["\n\n", "\n", ".", " ", ""],
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
            length_function=len,
        )
        chunks = splitter.split_text(text)
        print(f"文本被分割成 {len(chunks)} 个块。")

        knowledge_base = FAISS.from_texts(chunks, self.embeddings)
        page_info = _build_page_info(text, chunks, char_page_mapping)
        knowledge_base.page_info = page_info
        print(f"已从文本块创建知识库，页码映射 {len(page_info)} 条。")

        if save_path:
            self.save(knowledge_base, chunks, save_path, save_chunks=save_chunks)

        return knowledge_base, chunks

    def save(
        self,
        knowledge_base: FAISS,
        chunks: list[str],
        save_path: str | Path,
        *,
        save_chunks: bool = False,
    ) -> None:
        """持久化向量库、页码信息与可选 chunks。"""
        path = Path(save_path)
        path.mkdir(parents=True, exist_ok=True)
        knowledge_base.save_local(str(path))
        print(f"向量数据库已保存到: {path}")

        with open(path / "page_info.pkl", "wb") as f:
            pickle.dump(getattr(knowledge_base, "page_info", {}), f)

        if save_chunks:
            with open(path / "chunks.pkl", "wb") as f:
                pickle.dump(chunks, f)
            print(f"chunks 已保存到: {path / 'chunks.pkl'}")

    def load(
        self, load_path: str | Path, *, load_chunks: bool = False
    ) -> tuple[FAISS, list[str]]:
        """从磁盘加载向量库与页码信息。

        参数:
            load_path: 向量库目录
            load_chunks: 是否加载 chunks.pkl

        返回:
            (FAISS 向量库, chunks；未加载时 chunks 为空列表)
        """
        path = Path(load_path)
        knowledge_base = FAISS.load_local(
            str(path),
            self.embeddings,
            allow_dangerous_deserialization=True,
        )
        print(f"向量数据库已从 {path} 加载。")

        page_info_path = path / "page_info.pkl"
        if page_info_path.is_file():
            with open(page_info_path, "rb") as f:
                knowledge_base.page_info = pickle.load(f)
            print("页码信息已加载。")
        else:
            knowledge_base.page_info = {}
            print("警告: 未找到页码信息文件。")

        chunks: list[str] = []
        if load_chunks:
            chunks_path = path / "chunks.pkl"
            if chunks_path.is_file():
                with open(chunks_path, "rb") as f:
                    chunks = pickle.load(f)
                print("chunks 已加载。")

        return knowledge_base, chunks

    def _is_compatible(self, knowledge_base: FAISS) -> bool:
        """检查已加载索引维度是否与当前 embeddings 一致。"""
        try:
            probe_dim = len(self.embeddings.embed_query("dim-check"))
            index = getattr(knowledge_base, "index", None)
            return index is not None and int(index.d) == probe_dim
        except Exception:  # noqa: BLE001
            return False

    def load_or_build(
        self,
        pdf_path: str | Path,
        vector_db_path: str | Path,
        *,
        save_chunks: bool = False,
        force_rebuild: bool = False,
    ) -> tuple[FAISS, list[str]]:
        """若向量库目录存在则加载，否则从 PDF 构建。

        参数:
            pdf_path: 源 PDF
            vector_db_path: 向量库目录
            save_chunks: 构建时是否保存 chunks
            force_rebuild: 强制重建

        返回:
            (FAISS 向量库, chunks)
        """
        path = Path(vector_db_path)
        index_faiss = path / "index.faiss"
        if not force_rebuild and path.is_dir() and index_faiss.is_file():
            print(f"发现现有向量数据库: {path}")
            try:
                kb, chunks = self.load(path, load_chunks=save_chunks)
                if self._is_compatible(kb):
                    return kb, chunks
                print("嵌入维度与当前 backend 不兼容，将重建向量库")
            except Exception as exc:  # noqa: BLE001 — 损坏或不兼容时重建
                print(f"加载失败（将重建）: {exc}")

        print("将从 PDF 创建新的向量数据库")
        return self.build_from_pdf(pdf_path, save_path=path, save_chunks=save_chunks)


def ensure_recall_path() -> Path:
    """确保 ``src/rag_recall`` 在 sys.path 中，便于 ``import common``。

    返回:
        rag_recall 根目录
    """
    import sys

    root = Path(__file__).resolve().parents[1]
    root_str = str(root)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    return root
