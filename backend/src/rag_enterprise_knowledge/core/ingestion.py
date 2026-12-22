"""BM25 与 FAISS 向量库构建及报告批量入库。"""

import json
import os
import pickle
from pathlib import Path

import dashscope
import faiss
import numpy as np
from dashscope import TextEmbedding
from rank_bm25 import BM25Okapi
from tenacity import retry, stop_after_attempt, wait_fixed
from tqdm import tqdm


class BM25Ingestor:
    def __init__(self):
        """初始化 BM25 索引入库器实例。"""

    def create_bm25_index(self, chunks: list[str]) -> BM25Okapi:
        """根据文本块列表构建 BM25 检索索引。

        参数:
            chunks: 待索引的文本块字符串列表

        返回:
            可用于检索的 BM25Okapi 索引对象
        """
        tokenized_chunks = [chunk.split() for chunk in chunks]
        return BM25Okapi(tokenized_chunks)

    def process_reports(self, all_reports_dir: Path, output_dir: Path):
        """批量读取 JSON 报告并为每份报告生成并保存 BM25 索引。

        参数:
            all_reports_dir: 存放分块后 JSON 报告文件的目录
            output_dir: 保存 BM25 索引 pickle 文件的目录

        返回:
            无
        """
        output_dir.mkdir(parents=True, exist_ok=True)
        all_report_paths = list(all_reports_dir.glob("*.json"))

        for report_path in tqdm(all_report_paths, desc="Processing reports for BM25"):
            with open(report_path, "r", encoding="utf-8") as f:
                report_data = json.load(f)

            text_chunks = [chunk["text"] for chunk in report_data["content"]["chunks"]]
            bm25_index = self.create_bm25_index(text_chunks)

            sha1_name = report_data["metainfo"]["sha1"]
            output_file = output_dir / f"{sha1_name}.pkl"
            with open(output_file, "wb") as f:
                pickle.dump(bm25_index, f)

        print(f"Processed {len(all_report_paths)} reports")


class VectorDBIngestor:
    def __init__(self):
        """初始化向量库入库器并配置 DashScope API 密钥。"""
        dashscope.api_key = os.getenv("DASHSCOPE_API_KEY")

    @retry(wait=wait_fixed(20), stop=stop_after_attempt(2))
    def _get_embeddings(
        self, text: str | list[str], model: str = "text-embedding-v1"
    ) -> list[float]:
        """调用 DashScope 文本嵌入接口获取向量，支持分批与失败重试。

        参数:
            text: 单个字符串或字符串列表，待嵌入的文本
            model: 嵌入模型名称，默认 text-embedding-v1

        返回:
            与输入文本一一对应的嵌入向量列表
        """
        if isinstance(text, str) and not text.strip():
            raise ValueError("Input text cannot be an empty string.")

        if isinstance(text, list):
            text_chunks = text
        else:
            text_chunks = [text]

        if not all(isinstance(x, str) for x in text_chunks):
            raise ValueError(
                f"所有待嵌入文本必须为字符串类型！实际类型: {[type(x) for x in text_chunks]}"
            )

        text_chunks = [x for x in text_chunks if x.strip()]
        if not text_chunks:
            raise ValueError("所有待嵌入文本均为空字符串！")
        print("start embedding ================================")
        embeddings = []
        MAX_BATCH_SIZE = 25
        LOG_FILE = "embedding_error.log"
        for i in range(0, len(text_chunks), MAX_BATCH_SIZE):
            batch = text_chunks[i : i + MAX_BATCH_SIZE]
            resp = TextEmbedding.call(
                model=TextEmbedding.Models.text_embedding_v1, input=batch
            )
            if "output" in resp and "embeddings" in resp["output"]:
                print("11111111")
                for emb in resp["output"]["embeddings"]:
                    if emb["embedding"] is None or len(emb["embedding"]) == 0:
                        error_text = (
                            batch[emb.text_index]
                            if hasattr(emb, "text_index")
                            else None
                        )
                        with open(LOG_FILE, "a", encoding="utf-8") as f:
                            f.write(
                                f"DashScope返回的embedding为空，text_index={getattr(emb, 'text_index', None)}，文本内容如下：\n{error_text}\n{'-' * 60}\n"
                            )
                        raise RuntimeError(
                            f"DashScope返回的embedding为空，text_index={getattr(emb, 'text_index', None)}，文本内容已写入 {LOG_FILE}"
                        )
                    embeddings.append(emb["embedding"])
            elif "output" in resp and "embedding" in resp["output"]:
                if (
                    resp["output"]["embedding"] is None
                    or len(resp["output"]["embedding"]) == 0
                ):
                    print("22222222")
                    with open(LOG_FILE, "a", encoding="utf-8") as f:
                        f.write(
                            "DashScope返回的embedding为空，文本内容如下：\n{}\n{}\n".format(
                                batch[0] if batch else None, "-" * 60
                            )
                        )
                    raise RuntimeError(
                        f"DashScope返回的embedding为空，文本内容已写入 {LOG_FILE}"
                    )
                embeddings.append(resp.output.embedding)
            else:
                print("33333333")
                raise RuntimeError(f"DashScope embedding API返回格式异常: {resp}")
        return embeddings

    def _create_vector_db(self, embeddings: list[float]):
        """使用 FAISS 内积索引将嵌入向量构建为可检索的向量库。

        参数:
            embeddings: 文本块对应的嵌入向量列表

        返回:
            已写入全部向量的 FAISS IndexFlatIP 索引
        """
        embeddings_array = np.array(embeddings, dtype=np.float32)
        dimension = len(embeddings[0])
        index = faiss.IndexFlatIP(dimension)
        index.add(embeddings_array)
        return index

    def _process_report(self, report: dict):
        """对单份报告提取文本块、生成嵌入并构建 FAISS 向量索引。

        参数:
            report: 含 content.chunks 分块内容的报告字典

        返回:
            该报告文本块对应的 FAISS 向量索引
        """
        text_chunks = [chunk["text"] for chunk in report["content"]["chunks"]]
        max_len = 2048
        text_chunks = [t[:max_len] for t in text_chunks if len(t) > 0]
        embeddings = self._get_embeddings(text_chunks)
        index = self._create_vector_db(embeddings)
        return index

    def process_reports(self, all_reports_dir: Path, output_dir: Path):
        """批量处理目录下 JSON 报告并为每份报告保存 FAISS 向量索引文件。

        参数:
            all_reports_dir: 存放分块 JSON 报告的目录
            output_dir: 保存 .faiss 向量索引文件的目录

        返回:
            无
        """
        all_report_paths = list(all_reports_dir.glob("*.json"))
        output_dir.mkdir(parents=True, exist_ok=True)

        for report_path in tqdm(all_report_paths, desc="Processing reports for FAISS"):
            with open(report_path, "r", encoding="utf-8") as f:
                report_data = json.load(f)
            index = self._process_report(report_data)
            sha1 = report_data["metainfo"].get("sha1", "")
            if not sha1:
                raise ValueError(
                    f"分块报告 {report_path} 缺少 sha1 字段，无法保存 faiss 文件！"
                )
            faiss_file_path = output_dir / f"{sha1}.faiss"
            faiss.write_index(index, str(faiss_file_path))

        print(f"Processed {len(all_report_paths)} reports")
