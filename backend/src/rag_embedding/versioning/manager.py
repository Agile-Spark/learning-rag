"""知识库版本管理与检索性能对比。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import faiss
import numpy as np

from libs.provider import LLMProvider, create_provider

# 网关无 embedding 通道时的本地默认模型（中英多语，体积较小）
_DEFAULT_LOCAL_EMBEDDING_MODEL = (
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)


class _LocalEmbedder:
    """基于 sentence-transformers 的本地文本向量化器。"""

    def __init__(self, model_name: str = _DEFAULT_LOCAL_EMBEDDING_MODEL):
        from sentence_transformers import SentenceTransformer

        self.model_name = model_name
        self._model = SentenceTransformer(model_name)
        dim_fn = getattr(
            self._model,
            "get_embedding_dimension",
            self._model.get_sentence_embedding_dimension,
        )
        self.embedding_dim = int(dim_fn())

    def embed(self, text: str) -> list[float]:
        vector = self._model.encode(text, normalize_embeddings=True)
        return vector.tolist()


class KnowledgeBaseVersionManager:
    def __init__(
        self,
        provider: str | LLMProvider = "local",
        model: str | None = None,
        embedding_model: str | None = None,
        embedding_dim: int | None = None,
    ):
        """初始化知识库版本管理器。

        参数:
            provider: ``local`` 使用本地 sentence-transformers；
                或 ``qianwen`` 等远程 Provider / 已构造的 LLMProvider。
                当前常用中转网关往往无 embedding 通道，默认 ``local``。
            model: 远程 Provider 的聊天模型覆盖（本地模式忽略）
            embedding_model: 向量模型名；local 默认为多语 MiniLM，
                远程为空则用厂商默认（如 text-embedding-v3）
            embedding_dim: 远程向量维度；local 模式忽略并由模型输出维度决定

        返回:
            无
        """
        self.provider: LLMProvider | None = None
        self._local_embedder: _LocalEmbedder | None = None

        provider_name = provider if isinstance(provider, str) else provider.name
        if isinstance(provider, str) and provider.lower() == "local":
            self._local_embedder = _LocalEmbedder(
                embedding_model or _DEFAULT_LOCAL_EMBEDDING_MODEL
            )
            self.embedding_model = self._local_embedder.model_name
            self.embedding_dim = self._local_embedder.embedding_dim
        else:
            if isinstance(provider, LLMProvider):
                self.provider = provider
                if model:
                    self.provider.chat_model = model
                if embedding_model:
                    self.provider.embedding_model = embedding_model
            else:
                self.provider = create_provider(
                    provider,
                    model=model,
                    embedding_model=embedding_model,
                )
            if self.provider.embedding_model is None:
                raise ValueError(
                    f"Provider '{provider_name}' 未配置 embedding 模型。"
                    "请改用 provider='local'，或换有 embedding 通道的 base_url / 厂商。"
                )
            self.embedding_model = self.provider.embedding_model
            self.embedding_dim = embedding_dim

        self.versions: dict[str, Any] = {}

    def get_text_embedding(self, text: str) -> list[float]:
        """将文本转为向量表示。

        参数:
            text: 待嵌入的文本

        返回:
            浮点数嵌入向量列表
        """
        if self._local_embedder is not None:
            return self._local_embedder.embed(text)

        assert self.provider is not None
        kwargs: dict[str, Any] = {"model": self.embedding_model}
        if self.embedding_dim is not None:
            kwargs["dimensions"] = self.embedding_dim
        vector = self.provider.embed(text, **kwargs)[0]
        if self.embedding_dim is None:
            self.embedding_dim = len(vector)
        return vector

    def create_version(self, knowledge_base, version_name, description=""):
        """为知识库快照创建命名版本并构建向量索引。

        参数:
            knowledge_base: 知识切片列表
            version_name: 版本唯一名称
            description: 版本说明，默认空字符串

        返回:
            含索引、统计与元数据的版本信息字典
        """
        metadata_store, text_index = self.build_vector_index(knowledge_base)

        version_info = {
            "version_name": version_name,
            "description": description,
            "created_date": datetime.now().isoformat(),
            "knowledge_base": knowledge_base,
            "metadata_store": metadata_store,
            "text_index": text_index,
            "statistics": self.calculate_version_statistics(knowledge_base),
        }

        self.versions[version_name] = version_info
        return version_info

    def build_vector_index(self, knowledge_base):
        """为知识库各切片计算嵌入并建立 FAISS 向量索引。

        参数:
            knowledge_base: 知识切片列表

        返回:
            (metadata_store, text_index_map) 元组，分别为元数据列表与 FAISS 索引
        """
        metadata_store = []
        text_vectors = []

        for i, chunk in enumerate(knowledge_base):
            content = chunk.get("content", "")
            if not content.strip():
                continue

            metadata = {
                "id": i,
                "content": content,
                "chunk_id": chunk.get("id", f"chunk_{i}"),
            }

            vector = self.get_text_embedding(content)
            text_vectors.append(vector)
            metadata_store.append(metadata)

        if self.embedding_dim is None:
            if not text_vectors:
                raise ValueError("知识库为空，无法推断 embedding 维度")
            self.embedding_dim = len(text_vectors[0])

        text_index = faiss.IndexFlatL2(self.embedding_dim)
        text_index_map = faiss.IndexIDMap(text_index)

        if text_vectors:
            text_ids = [m["id"] for m in metadata_store]
            text_index_map.add_with_ids(
                np.array(text_vectors).astype("float32"), np.array(text_ids)
            )

        return metadata_store, text_index_map

    def calculate_version_statistics(self, knowledge_base):
        """汇总知识库切片的数量与长度统计。

        参数:
            knowledge_base: 知识切片列表

        返回:
            含 total_chunks、total_content_length、average_chunk_length 的字典
        """
        total_chunks = len(knowledge_base)
        total_content_length = sum(
            len(chunk.get("content", "")) for chunk in knowledge_base
        )

        return {
            "total_chunks": total_chunks,
            "total_content_length": total_content_length,
            "average_chunk_length": total_content_length / total_chunks
            if total_chunks > 0
            else 0,
        }

    def compare_versions(self, version1_name, version2_name):
        """对比两个已注册版本的内容变更与统计差异。

        参数:
            version1_name: 基准版本名称
            version2_name: 对比版本名称

        返回:
            含 changes、statistics_comparison 的字典；版本不存在时含 error 键
        """
        if version1_name not in self.versions or version2_name not in self.versions:
            return {"error": "版本不存在"}

        v1 = self.versions[version1_name]
        v2 = self.versions[version2_name]

        kb1 = v1["knowledge_base"]
        kb2 = v2["knowledge_base"]

        comparison = {
            "version1": version1_name,
            "version2": version2_name,
            "comparison_date": datetime.now().isoformat(),
            "changes": self.detect_changes(kb1, kb2),
            "statistics_comparison": self.compare_statistics(
                v1["statistics"], v2["statistics"]
            ),
        }

        return comparison

    def detect_changes(self, kb1, kb2):
        """按切片 ID 比对两份知识库的新增、删除、修改与未变条目。

        参数:
            kb1: 较早或基准知识库列表
            kb2: 较新或目标知识库列表

        返回:
            含 added_chunks、removed_chunks、modified_chunks、unchanged_chunks 的字典
        """
        changes = {
            "added_chunks": [],
            "removed_chunks": [],
            "modified_chunks": [],
            "unchanged_chunks": [],
        }

        kb1_dict = {chunk.get("id"): chunk for chunk in kb1}
        kb2_dict = {chunk.get("id"): chunk for chunk in kb2}

        kb1_ids = set(kb1_dict.keys())
        kb2_ids = set(kb2_dict.keys())

        added_ids = kb2_ids - kb1_ids
        removed_ids = kb1_ids - kb2_ids
        common_ids = kb1_ids & kb2_ids

        for chunk_id in added_ids:
            changes["added_chunks"].append(
                {"id": chunk_id, "content": kb2_dict[chunk_id].get("content", "")}
            )

        for chunk_id in removed_ids:
            changes["removed_chunks"].append(
                {"id": chunk_id, "content": kb1_dict[chunk_id].get("content", "")}
            )

        for chunk_id in common_ids:
            chunk1 = kb1_dict[chunk_id]
            chunk2 = kb2_dict[chunk_id]

            if chunk1.get("content") != chunk2.get("content"):
                changes["modified_chunks"].append(
                    {
                        "id": chunk_id,
                        "old_content": chunk1.get("content", ""),
                        "new_content": chunk2.get("content", ""),
                    }
                )
            else:
                changes["unchanged_chunks"].append(chunk_id)

        return changes

    def compare_statistics(self, stats1, stats2):
        """逐项对比两个版本的统计指标并计算差值与百分比变化。

        参数:
            stats1: 版本一的统计字典
            stats2: 版本二的统计字典

        返回:
            各统计键对应的对比结果字典
        """
        comparison = {}

        for key in stats1.keys():
            if key in stats2:
                if isinstance(stats1[key], (int, float)):
                    comparison[key] = {
                        "version1": stats1[key],
                        "version2": stats2[key],
                        "difference": stats2[key] - stats1[key],
                        "percentage_change": (
                            (stats2[key] - stats1[key]) / stats1[key] * 100
                        )
                        if stats1[key] != 0
                        else 0,
                    }
                elif isinstance(stats1[key], dict):
                    comparison[key] = self.compare_dict_statistics(
                        stats1[key], stats2[key]
                    )

        return comparison

    def compare_dict_statistics(self, dict1, dict2):
        """对比两个嵌套统计字典中同名键的数值差异。

        参数:
            dict1: 版本一侧的字典统计
            dict2: 版本另一侧的字典统计

        返回:
            各键含 version1、version2、difference 的对比字典
        """
        comparison = {}
        all_keys = set(dict1.keys()) | set(dict2.keys())

        for key in all_keys:
            val1 = dict1.get(key, 0)
            val2 = dict2.get(key, 0)
            comparison[key] = {
                "version1": val1,
                "version2": val2,
                "difference": val2 - val1,
            }

        return comparison

    def evaluate_version_performance(self, version_name, test_queries):
        """在测试查询集上评估指定版本的检索准确率与响应耗时。

        参数:
            version_name: 已注册的版本名称
            test_queries: 测试项列表，含 query 与可选 expected_answer

        返回:
            含逐条 query_results 与 overall_metrics 的字典；版本不存在时含 error
        """
        if version_name not in self.versions:
            return {"error": "版本不存在"}

        performance_metrics = {
            "version_name": version_name,
            "evaluation_date": datetime.now().isoformat(),
            "query_results": [],
            "overall_metrics": {},
        }

        total_queries = len(test_queries)
        correct_answers = 0
        response_times = []

        for query_info in test_queries:
            query = query_info["query"]
            expected_answer = query_info.get("expected_answer", "")

            start_time = datetime.now()
            retrieved_chunks = self.retrieve_relevant_chunks(query, version_name)
            end_time = datetime.now()

            response_time = (end_time - start_time).total_seconds()
            response_times.append(response_time)

            is_correct = self.evaluate_retrieval_quality(
                query, retrieved_chunks, expected_answer
            )
            if is_correct:
                correct_answers += 1

            performance_metrics["query_results"].append(
                {
                    "query": query,
                    "retrieved_chunks": len(retrieved_chunks),
                    "response_time": response_time,
                    "is_correct": is_correct,
                }
            )

        accuracy = correct_answers / total_queries if total_queries > 0 else 0
        avg_response_time = (
            sum(response_times) / len(response_times) if response_times else 0
        )

        performance_metrics["overall_metrics"] = {
            "accuracy": accuracy,
            "avg_response_time": avg_response_time,
            "total_queries": total_queries,
            "correct_answers": correct_answers,
        }

        return performance_metrics

    def retrieve_relevant_chunks(self, query, version_name, k=3):
        """基于嵌入向量与 FAISS 在指定版本中检索最相关的知识切片。

        参数:
            query: 用户查询文本
            version_name: 版本名称
            k: 返回切片数量，默认 3

        返回:
            含 id、content、similarity_score 的切片列表；版本无效时返回空列表
        """
        if version_name not in self.versions:
            return []

        version_info = self.versions[version_name]
        metadata_store = version_info["metadata_store"]
        text_index = version_info["text_index"]

        query_vector = np.array([self.get_text_embedding(query)]).astype("float32")

        distances, indices = text_index.search(query_vector, k)

        relevant_chunks = []
        for i, doc_id in enumerate(indices[0]):
            if doc_id != -1:  # faiss 返回 -1 表示未命中
                match = next(
                    (item for item in metadata_store if item["id"] == doc_id), None
                )
                if match:
                    chunk = {
                        "id": match["chunk_id"],
                        "content": match["content"],
                        "similarity_score": 1.0
                        / (1.0 + distances[0][i]),  # L2 距离转相似度
                    }
                    relevant_chunks.append(chunk)

        return relevant_chunks

    def evaluate_retrieval_quality(self, query, retrieved_chunks, expected_answer):
        """判断检索结果中是否包含期望答案关键词（简化命中率）。

        参数:
            query: 用户查询文本（当前逻辑未直接使用）
            retrieved_chunks: 检索到的知识切片列表
            expected_answer: 期望答案或需匹配的关键词子串

        返回:
            任一切片内容包含期望答案（忽略大小写）时返回 True，否则 False
        """
        if not retrieved_chunks:
            return False

        for chunk in retrieved_chunks:
            content = chunk.get("content", "").lower()
            if expected_answer.lower() in content:
                return True

        return False

    def compare_version_performance(self, version1_name, version2_name, test_queries):
        """在同一测试集上对比两版本的准确率与响应时间并给出建议。

        参数:
            version1_name: 第一个版本名称
            version2_name: 第二个版本名称
            test_queries: 测试查询列表

        返回:
            含 performance_comparison 与 recommendation 的字典；评估失败时含 error
        """
        perf1 = self.evaluate_version_performance(version1_name, test_queries)
        perf2 = self.evaluate_version_performance(version2_name, test_queries)

        if "error" in perf1 or "error" in perf2:
            return {"error": "版本评估失败"}

        comparison = {
            "version1": version1_name,
            "version2": version2_name,
            "comparison_date": datetime.now().isoformat(),
            "performance_comparison": {
                "accuracy": {
                    "version1": perf1["overall_metrics"]["accuracy"],
                    "version2": perf2["overall_metrics"]["accuracy"],
                    "improvement": perf2["overall_metrics"]["accuracy"]
                    - perf1["overall_metrics"]["accuracy"],
                },
                "response_time": {
                    "version1": perf1["overall_metrics"]["avg_response_time"],
                    "version2": perf2["overall_metrics"]["avg_response_time"],
                    "improvement": perf1["overall_metrics"]["avg_response_time"]
                    - perf2["overall_metrics"]["avg_response_time"],
                },
            },
            "recommendation": self.generate_performance_recommendation(perf1, perf2),
        }

        return comparison

    def generate_performance_recommendation(self, perf1, perf2):
        """根据两版本准确率与耗时生成简短选型建议文案。

        参数:
            perf1: 版本一的性能评估结果
            perf2: 版本二的性能评估结果

        返回:
            面向业务的中文建议字符串
        """
        acc1 = perf1["overall_metrics"]["accuracy"]
        acc2 = perf2["overall_metrics"]["accuracy"]
        time1 = perf1["overall_metrics"]["avg_response_time"]
        time2 = perf2["overall_metrics"]["avg_response_time"]

        if acc2 > acc1 and time2 <= time1:
            return f"推荐使用版本2，准确率提升{(acc2 - acc1) * 100:.1f}%，响应时间{'提升' if time2 < time1 else '相当'}"
        elif acc2 > acc1 and time2 > time1:
            return "版本2准确率更高但响应时间较长，需要权衡"
        elif acc2 < acc1 and time2 < time1:
            return "版本2响应更快但准确率较低，需要权衡"
        else:
            return "推荐使用版本1，性能更优"

    def generate_regression_test(self, version_name, test_queries):
        """对指定版本执行回归测试并统计通过率。

        参数:
            version_name: 待测版本名称
            test_queries: 回归用例列表，含 query 与 expected_answer

        返回:
            含 test_results 与 pass_rate 的字典；版本不存在时含 error
        """
        if version_name not in self.versions:
            return {"error": "版本不存在"}

        regression_results = {
            "version_name": version_name,
            "test_date": datetime.now().isoformat(),
            "test_results": [],
            "pass_rate": 0,
        }

        passed_tests = 0
        total_tests = len(test_queries)

        for query_info in test_queries:
            query = query_info["query"]
            expected_answer = query_info.get("expected_answer", "")

            retrieved_chunks = self.retrieve_relevant_chunks(query, version_name)
            is_passed = self.evaluate_retrieval_quality(
                query, retrieved_chunks, expected_answer
            )

            if is_passed:
                passed_tests += 1

            regression_results["test_results"].append(
                {
                    "query": query,
                    "expected": expected_answer,
                    "retrieved": len(retrieved_chunks),
                    "passed": is_passed,
                }
            )

        regression_results["pass_rate"] = (
            passed_tests / total_tests if total_tests > 0 else 0
        )

        return regression_results
