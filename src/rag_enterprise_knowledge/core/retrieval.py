"""BM25、向量与混合检索实现。"""

import json
import logging
import os
import pickle
import time
from pathlib import Path

import faiss
import numpy as np
from dotenv import load_dotenv
from openai import OpenAI

from core.reranking import LLMReranker

_log = logging.getLogger(__name__)


class BM25Retriever:
    def __init__(self, bm25_db_dir: Path, documents_dir: Path):
        """初始化 BM25 检索器并记录索引与文档目录路径。

        参数:
            bm25_db_dir: 存放 BM25 pickle 索引的目录
            documents_dir: 存放分块 JSON 文档的目录

        返回:
            无
        """
        self.bm25_db_dir = bm25_db_dir
        self.documents_dir = documents_dir

    def retrieve_by_company_name(
        self,
        company_name: str,
        query: str,
        top_n: int = 3,
        return_parent_pages: bool = False,
    ) -> list[dict]:
        """按公司名称定位报告并用 BM25 检索最相关的文本块或整页。

        参数:
            company_name: 报告元信息中的公司名称
            query: 检索查询字符串
            top_n: 返回结果数量上限，默认 3
            return_parent_pages: 为 True 时按页去重返回整页文本，默认 False 返回分块

        返回:
            含 distance（BM25 分）、page、text 的结果字典列表
        """
        document_path = None
        for path in self.documents_dir.glob("*.json"):
            with open(path, "r", encoding="utf-8") as f:
                doc = json.load(f)
                if doc["metainfo"]["company_name"] == company_name:
                    document_path = path
                    document = doc
                    break
        if document_path is None:
            raise ValueError(f"No report found with '{company_name}' company name.")
        bm25_path = self.bm25_db_dir / f"{document['metainfo']['sha1']}.pkl"
        with open(bm25_path, "rb") as f:
            bm25_index = pickle.load(f)

        document = document
        chunks = document["content"]["chunks"]
        pages = document["content"]["pages"]

        tokenized_query = query.split()
        scores = bm25_index.get_scores(tokenized_query)

        actual_top_n = min(top_n, len(scores))
        top_indices = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[
            :actual_top_n
        ]

        retrieval_results = []
        seen_pages = set()

        for index in top_indices:
            score = round(float(scores[index]), 4)
            chunk = chunks[index]
            parent_page = next(page for page in pages if page["page"] == chunk["page"])

            if return_parent_pages:
                if parent_page["page"] not in seen_pages:
                    seen_pages.add(parent_page["page"])
                    result = {
                        "distance": score,
                        "page": parent_page["page"],
                        "text": parent_page["text"],
                    }
                    retrieval_results.append(result)
            else:
                result = {
                    "distance": score,
                    "page": chunk["page"],
                    "text": chunk["text"],
                }
                retrieval_results.append(result)

        return retrieval_results


class VectorRetriever:
    def __init__(
        self,
        vector_db_dir: Path,
        documents_dir: Path,
        embedding_provider: str = "dashscope",
    ):
        """初始化向量检索器，加载所有 FAISS 索引与对应 JSON 文档。

        参数:
            vector_db_dir: 存放 .faiss 向量索引的目录
            documents_dir: 存放分块 JSON 文档的目录
            embedding_provider: 嵌入服务提供方，openai 或 dashscope，默认 dashscope

        返回:
            无
        """
        self.vector_db_dir = vector_db_dir
        self.documents_dir = documents_dir
        self.all_dbs = self._load_dbs()
        self.embedding_provider = embedding_provider.lower()
        self.llm = self._set_up_llm()

    def _set_up_llm(self):
        """根据 embedding_provider 初始化 OpenAI 客户端或 DashScope 环境。

        参数:
            无

        返回:
            OpenAI 客户端实例，DashScope 模式下为 None
        """
        load_dotenv()
        if self.embedding_provider == "openai":
            llm = OpenAI(
                api_key=os.getenv("OPENAI_API_KEY"), timeout=None, max_retries=2
            )
            return llm
        elif self.embedding_provider == "dashscope":
            import dashscope

            dashscope.api_key = os.getenv("DASHSCOPE_API_KEY")
            return None
        else:
            raise ValueError(f"不支持的 embedding provider: {self.embedding_provider}")

    def _get_embedding(self, text: str):
        """将单条查询文本编码为嵌入向量。

        参数:
            text: 待嵌入的查询文本

        返回:
            浮点数嵌入向量列表
        """
        if self.embedding_provider == "openai":
            embedding = self.llm.embeddings.create(
                input=text, model="text-embedding-3-large"
            )
            return embedding.data[0].embedding
        elif self.embedding_provider == "dashscope":
            import dashscope

            rsp = dashscope.TextEmbedding.call(model="text-embedding-v1", input=[text])
            # 兼容 dashscope 返回格式，不能用 resp.output，需用 rsp['output']
            if "output" in rsp and "embeddings" in rsp["output"]:
                emb = rsp["output"]["embeddings"][0]
                if emb["embedding"] is None or len(emb["embedding"]) == 0:
                    raise RuntimeError(
                        f"DashScope返回的embedding为空，text_index={emb.get('text_index', None)}"
                    )
                return emb["embedding"]
            elif "output" in rsp and "embedding" in rsp["output"]:
                if (
                    rsp["output"]["embedding"] is None
                    or len(rsp["output"]["embedding"]) == 0
                ):
                    raise RuntimeError("DashScope返回的embedding为空")
                return rsp["output"]["embedding"]
            else:
                raise RuntimeError(f"DashScope embedding API返回格式异常: {rsp}")
        else:
            raise ValueError(f"不支持的 embedding provider: {self.embedding_provider}")

    @staticmethod
    def set_up_llm():
        """创建并返回用于嵌入的 OpenAI 客户端（静态入口）。

        参数:
            无

        返回:
            配置好 API 密钥的 OpenAI 客户端
        """
        load_dotenv()
        llm = OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=None, max_retries=2)
        return llm

    def _load_dbs(self):
        """扫描文档目录并将 JSON 与同名 sha1 的 FAISS 索引配对加载。

        参数:
            无

        返回:
            每项含 name、vector_db、document 的报告字典列表
        """
        all_dbs = []
        all_documents_paths = list(self.documents_dir.glob("*.json"))
        for document_path in all_documents_paths:
            try:
                with open(document_path, "r", encoding="utf-8") as f:
                    document = json.load(f)
            except Exception as e:
                _log.error(f"Error loading JSON from {document_path.name}: {e}")
                continue
            sha1 = document.get("metainfo", {}).get("sha1", None)
            if not sha1:
                _log.warning(
                    f"No sha1 found in metainfo for document {document_path.name}"
                )
                continue
            faiss_path = self.vector_db_dir / f"{sha1}.faiss"
            if not faiss_path.exists():
                _log.warning(
                    f"No matching vector DB found for document {document_path.name} (sha1={sha1})"
                )
                continue
            try:
                vector_db = faiss.read_index(str(faiss_path))
            except Exception as e:
                _log.error(f"Error reading vector DB for {document_path.name}: {e}")
                continue
            report = {"name": sha1, "vector_db": vector_db, "document": document}
            all_dbs.append(report)
        return all_dbs

    @staticmethod
    def get_strings_cosine_similarity(str1, str2):
        """计算两段文本经 OpenAI 嵌入后的余弦相似度。

        参数:
            str1: 第一段文本
            str2: 第二段文本

        返回:
            四舍五入到 4 位小数的相似度标量
        """
        llm = VectorRetriever.set_up_llm()
        embeddings = llm.embeddings.create(
            input=[str1, str2], model="text-embedding-3-large"
        )
        embedding1 = embeddings.data[0].embedding
        embedding2 = embeddings.data[1].embedding
        similarity_score = np.dot(embedding1, embedding2) / (
            np.linalg.norm(embedding1) * np.linalg.norm(embedding2)
        )
        similarity_score = round(similarity_score, 4)
        return similarity_score

    def retrieve_by_company_name(
        self,
        company_name: str,
        query: str,
        llm_reranking_sample_size: int = None,
        top_n: int = 3,
        return_parent_pages: bool = False,
    ) -> list[tuple[str, float]]:
        """按公司名在 FAISS 索引中检索与查询最相似的分块或整页。

        参数:
            company_name: 公司名称或文件名匹配关键字
            query: 检索查询文本
            llm_reranking_sample_size: 预留参数，当前未使用
            top_n: 返回的最近邻数量，默认 3
            return_parent_pages: 为 True 时返回去重后的整页内容，默认 False

        返回:
            含 distance、page、text 的结果字典列表
        """
        target_report = None
        for report in self.all_dbs:
            document = report.get("document", {})
            metainfo = document.get("metainfo", {})
            if metainfo.get(
                "company_name"
            ) == company_name or company_name in metainfo.get("file_name", ""):
                target_report = report
                break
        if target_report is None:
            _log.error(f"No report found with '{company_name}' company name.")
            raise ValueError(f"No report found with '{company_name}' company name.")
        sha1 = target_report["document"]["metainfo"].get("sha1")
        if not sha1:
            raise ValueError(f"No sha1 found in metainfo for company '{company_name}'")
        faiss_path = self.vector_db_dir / f"{sha1}.faiss"
        if not faiss_path.exists():
            raise ValueError(f"No vector DB found for '{company_name}' (sha1: {sha1})")
        document = target_report["document"]
        vector_db = target_report["vector_db"]
        chunks = document["content"]["chunks"]
        pages = document["content"].get("pages", [])
        actual_top_n = min(top_n, len(chunks))
        embedding = self._get_embedding(query)
        embedding_array = np.array(embedding, dtype=np.float32).reshape(1, -1)
        distances, indices = vector_db.search(x=embedding_array, k=actual_top_n)
        retrieval_results = []
        seen_pages = set()
        for distance, index in zip(distances[0], indices[0]):
            distance = round(float(distance), 4)
            chunk = chunks[index]
            parent_page = None
            if pages:
                parent_page = next(
                    (page for page in pages if page["page"] == chunk.get("page")), None
                )
            if return_parent_pages and parent_page:
                if parent_page["page"] not in seen_pages:
                    seen_pages.add(parent_page["page"])
                    result = {
                        "distance": distance,
                        "page": parent_page["page"],
                        "text": parent_page["text"],
                    }
                    retrieval_results.append(result)
            else:
                result = {
                    "distance": distance,
                    "page": chunk.get("page", 0),
                    "text": chunk["text"],
                }
                retrieval_results.append(result)
        return retrieval_results

    def retrieve_all(self, company_name: str) -> list[dict]:
        """返回指定公司报告的全部页面内容（不做向量检索）。

        参数:
            company_name: 报告元信息中的公司名称

        返回:
            每页含固定 distance、page、text 的字典列表
        """
        target_report = None
        for report in self.all_dbs:
            document = report.get("document", {})
            metainfo = document.get("metainfo")
            if not metainfo:
                continue
            if metainfo.get("company_name") == company_name:
                target_report = report
                break

        if target_report is None:
            _log.error(f"No report found with '{company_name}' company name.")
            raise ValueError(f"No report found with '{company_name}' company name.")

        document = target_report["document"]
        pages = document["content"]["pages"]

        all_pages = []
        for page in sorted(pages, key=lambda p: p["page"]):
            result = {"distance": 0.5, "page": page["page"], "text": page["text"]}
            all_pages.append(result)

        return all_pages


class HybridRetriever:
    def __init__(self, vector_db_dir: Path, documents_dir: Path):
        """组合向量检索与 LLM 重排构建混合检索器。

        参数:
            vector_db_dir: FAISS 向量索引目录
            documents_dir: 分块 JSON 文档目录

        返回:
            无
        """
        self.vector_retriever = VectorRetriever(vector_db_dir, documents_dir)
        self.reranker = LLMReranker()

    def retrieve_by_company_name(
        self,
        company_name: str,
        query: str,
        llm_reranking_sample_size: int = 28,
        documents_batch_size: int = 10,
        top_n: int = 6,
        llm_weight: float = 0.7,
        return_parent_pages: bool = False,
    ) -> list[dict]:
        """先向量检索候选集，再经 LLM 重排后返回 top_n 结果。

        参数:
            company_name: 目标公司名称
            query: 检索查询语句
            llm_reranking_sample_size: 首轮向量检索候选数量，默认 28
            documents_batch_size: 每批送入 LLM 重排的文档数，默认 10
            top_n: 最终返回条数，默认 6
            llm_weight: LLM 分数在融合中的权重（0–1），默认 0.7
            return_parent_pages: 向量阶段是否返回整页而非分块，默认 False

        返回:
            经重排且截断为 top_n 的文档字典列表
        """
        t0 = time.time()
        print("[计时] [HybridRetriever] 开始向量检索 ...")
        vector_results = self.vector_retriever.retrieve_by_company_name(
            company_name=company_name,
            query=query,
            top_n=llm_reranking_sample_size,
            return_parent_pages=return_parent_pages,
        )
        t1 = time.time()
        print(f"[计时] [HybridRetriever] 向量检索耗时: {t1 - t0:.2f} 秒")
        print("[计时] [HybridRetriever] 开始LLM重排 ...")
        reranked_results = self.reranker.rerank_documents(
            query=query,
            documents=vector_results,
            documents_batch_size=documents_batch_size,
            llm_weight=llm_weight,
        )
        t2 = time.time()
        print(f"[计时] [HybridRetriever] LLM重排耗时: {t2 - t1:.2f} 秒")
        print(f"[计时] [HybridRetriever] 总耗时: {t2 - t0:.2f} 秒")
        return reranked_results[:top_n]
