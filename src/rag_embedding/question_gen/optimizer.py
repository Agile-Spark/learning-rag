"""知识库问题生成与 BM25 检索优化。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import jieba
import numpy as np
from rank_bm25 import BM25Okapi

from libs.format import render_template
from libs.provider import LLMProvider, create_provider

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_GENERATE_QUESTIONS_PROMPT = _PROMPTS_DIR / "generate_questions.j2"
_GENERATE_DIVERSE_QUESTIONS_PROMPT = _PROMPTS_DIR / "generate_diverse_questions.j2"


def preprocess_json_response(response):
    """预处理 AI 返回文本，剥离 Markdown 代码块包裹。

    参数:
        response: 模型返回的原始字符串

    返回:
        去除代码块标记并去除首尾空白后的纯文本；空输入返回空字符串
    """
    if not response:
        return ""

    if response.startswith("```json"):
        response = response[7:]
    elif response.startswith("```"):
        response = response[3:]

    response = response.removesuffix("```")

    return response.strip()


def preprocess_text(text):
    """清洗文本并用 jieba 分词，过滤停用词与过短词。

    参数:
        text: 待处理的原始文本

    返回:
        可用于 BM25 的分词列表；空文本返回空列表
    """
    if not text:
        return []

    text = re.sub(r"[^\w\s]", "", text)

    words = jieba.lcut(text)

    stop_words = {
        "的",
        "了",
        "在",
        "是",
        "我",
        "有",
        "和",
        "就",
        "不",
        "人",
        "都",
        "一",
        "一个",
        "上",
        "也",
        "很",
        "到",
        "说",
        "要",
        "去",
        "你",
        "会",
        "着",
        "没有",
        "看",
        "好",
        "自己",
        "这",
    }
    words = [word for word in words if len(word) > 1 and word not in stop_words]

    return words


class KnowledgeBaseOptimizer:
    def __init__(
        self,
        provider: str | LLMProvider = "qianwen",
        model: str | None = None,
    ):
        """初始化知识库 BM25 优化器及索引容器。

        参数:
            provider: Provider 名称（如 qianwen / deepseek）或已构造的 LLMProvider
            model: 覆盖默认聊天模型；为空则使用 Provider 默认模型

        返回:
            无
        """
        if isinstance(provider, LLMProvider):
            self.provider = provider
            if model:
                self.provider.chat_model = model
        else:
            self.provider = create_provider(provider, model=model)
        self.knowledge_base = []
        self.content_bm25 = None
        self.question_bm25 = None
        self.content_documents = []
        self.question_documents = []
        self.content_metadata = []
        self.question_metadata = []

    def generate_questions_for_chunk(self, knowledge_chunk, num_questions=5):
        """为单条知识内容生成若干多样化问句。

        参数:
            knowledge_chunk: 知识正文文本
            num_questions: 期望生成的问题数量，默认 5

        返回:
            问题字典列表（含 question、question_type、difficulty 等）；解析失败时返回占位问题
        """
        prompt = render_template(
            _GENERATE_QUESTIONS_PROMPT,
            {
                "knowledge_chunk": knowledge_chunk,
                "num_questions": num_questions,
            },
        )

        response = self.provider.chat(prompt, temperature=0.7)

        response = preprocess_json_response(response)

        try:
            result = json.loads(response)
            return result.get("questions", [])
        except json.JSONDecodeError as e:
            print(f"JSON解析失败: {e}")
            print(f"AI返回内容: {response[:50]}...")
            return [
                {
                    "question": f"关于{knowledge_chunk[:50]}...的问题",
                    "question_type": "直接问",
                    "keywords": [],
                    "difficulty": "中等",
                }
            ]

    def build_knowledge_index(self, knowledge_base):
        """为知识库原文与生成问题分别构建 BM25 索引。

        参数:
            knowledge_base: 知识切片列表，可含 generated_questions 字段

        返回:
            无（索引写入实例属性 content_bm25、question_bm25 等）
        """
        print("正在构建知识库索引...")

        self.knowledge_base = knowledge_base
        content_documents = []
        question_documents = []
        content_metadata = []
        question_metadata = []

        for i, chunk in enumerate(knowledge_base):
            text = chunk.get("content", "")
            if not text.strip():
                continue

            content_words = preprocess_text(text)
            if content_words:
                content_documents.append(content_words)
                content_metadata.append(
                    {
                        "id": chunk.get("id", f"chunk_{i}"),
                        "content": text,
                        "category": chunk.get("category", ""),
                        "chunk": chunk,
                        "type": "content",
                    }
                )

            if chunk.get("generated_questions"):
                for j, question_data in enumerate(chunk["generated_questions"]):
                    question = question_data.get("question", "")
                    if question.strip():
                        # 拼接全文和问题，保持上下文
                        combined_text = f"内容：{text} 问题：{question}"
                        question_words = preprocess_text(combined_text)

                        if question_words:
                            question_documents.append(question_words)
                            question_metadata.append(
                                {
                                    "id": f"{chunk.get('id', f'chunk_{i}')}_q{j}",
                                    "content": question,
                                    "combined_content": combined_text,
                                    "category": chunk.get("category", ""),
                                    "chunk": chunk,
                                    "type": "question",
                                    "question_data": question_data,
                                }
                            )

        if content_documents:
            self.content_bm25 = BM25Okapi(content_documents)
            self.content_documents = content_documents
            self.content_metadata = content_metadata
            print(f"原文索引构建完成，共索引 {len(content_documents)} 个知识切片")

        if question_documents:
            self.question_bm25 = BM25Okapi(question_documents)
            self.question_documents = question_documents
            self.question_metadata = question_metadata
            print(f"问题索引构建完成，共索引 {len(question_documents)} 个问题")

        if not content_documents and not question_documents:
            print("没有有效的内容可以索引")

    def search_similar_chunks(self, query, k=3, search_type="content"):
        """用 BM25 检索与查询最相近的原文或问题文档。

        参数:
            query: 用户查询文本
            k: 返回的 Top-K 条数，默认 3
            search_type: 检索索引类型，content 或 question

        返回:
            含 metadata、score、similarity 的结果列表；无索引或失败时返回空列表
        """
        if search_type == "content":
            if not self.content_bm25:
                return []
            bm25 = self.content_bm25
            metadata_store = self.content_metadata
        elif search_type == "question":
            if not self.question_bm25:
                return []
            bm25 = self.question_bm25
            print("question_bm25=", bm25)
            metadata_store = self.question_metadata
        else:
            return []

        try:
            query_words = preprocess_text(query)
            if not query_words:
                return []

            scores = bm25.get_scores(query_words)

            top_indices = np.argsort(scores)[::-1][:k]

            results = []
            for idx in top_indices:
                if scores[idx] > 0:
                    metadata = metadata_store[idx]
                    # 将 BM25 分数转换为 0-1 范围的相似度
                    similarity = min(1.0, scores[idx] / 10.0)
                    results.append(
                        {
                            "metadata": metadata,
                            "score": scores[idx],
                            "similarity": similarity,
                        }
                    )

            return results

        except Exception as e:
            print(f"搜索失败: {e}")
            return []

    def calculate_similarity(self, query, knowledge_chunk):
        """用临时 BM25 索引估算查询与单段知识的相似度。

        参数:
            query: 用户查询文本
            knowledge_chunk: 知识正文文本

        返回:
            0 到 1 的归一化相似度；无法计算时返回 0.0
        """
        try:
            query_words = preprocess_text(query)
            chunk_words = preprocess_text(knowledge_chunk)

            if not query_words or not chunk_words:
                return 0.0

            temp_bm25 = BM25Okapi([chunk_words])
            scores = temp_bm25.get_scores(query_words)

            max_score = max(scores) if scores else 0.0
            return min(1.0, max_score / 10.0)

        except Exception as e:
            print(f"相似度计算失败: {e}")
            return 0.0

    def calculate_question_similarity(self, user_query, generated_questions):
        """取用户查询与多条生成问题相似度中的最大值。

        参数:
            user_query: 用户查询文本
            generated_questions: 生成的问题字典列表，每项含 question 字段

        返回:
            最高相似度；无问题时返回 0.0
        """
        similarities = []
        for question_data in generated_questions:
            question = question_data["question"]
            similarity = self.calculate_similarity(user_query, question)
            similarities.append(similarity)
        return max(similarities) if similarities else 0.0

    def evaluate_retrieval_methods(self, knowledge_base, test_queries):
        """对比原文 BM25 与问题 BM25 在测试集上的检索效果。

        参数:
            knowledge_base: 已含生成问题的知识库列表
            test_queries: 测试项列表，每项含 query 与 correct_chunk

        返回:
            含准确率、分数及逐条 query_details 的评估结果字典
        """
        self.build_knowledge_index(knowledge_base)

        results = {
            "content_similarity": [],
            "question_similarity": [],
            "improvement": [],
            "content_scores": [],
            "question_scores": [],
            "query_details": [],
        }

        for i, query_info in enumerate(test_queries):
            user_query = query_info["query"]
            correct_chunk = query_info["correct_chunk"]

            content_results = self.search_similar_chunks(
                user_query, k=1, search_type="content"
            )
            content_correct = False
            content_score = 0.0
            content_chunk_id = None
            if content_results:
                best_match = content_results[0]["metadata"]["chunk"]
                content_correct = best_match["content"] == correct_chunk
                content_score = content_results[0]["similarity"]
                content_chunk_id = best_match["id"]

            question_results = self.search_similar_chunks(
                user_query, k=1, search_type="question"
            )
            question_correct = False
            question_score = 0.0
            question_chunk_id = None
            if question_results:
                best_match = question_results[0]["metadata"]["chunk"]
                question_correct = best_match["content"] == correct_chunk
                question_score = question_results[0]["similarity"]
                question_chunk_id = best_match["id"]

            results["content_similarity"].append(content_correct)
            results["question_similarity"].append(question_correct)
            results["improvement"].append(question_correct and not content_correct)
            results["content_scores"].append(content_score)
            results["question_scores"].append(question_score)

            results["query_details"].append(
                {
                    "query": user_query,
                    "content_score": content_score,
                    "question_score": question_score,
                    "content_correct": content_correct,
                    "question_correct": question_correct,
                    "score_diff": question_score - content_score,
                    "content_chunk_id": content_chunk_id,
                    "question_chunk_id": question_chunk_id,
                }
            )

        return results

    def generate_diverse_questions(self, knowledge_chunk, num_questions=8):
        """为知识内容生成类型与角度更丰富的一批问句。

        参数:
            knowledge_chunk: 知识正文文本
            num_questions: 期望生成的问题数量，默认 8

        返回:
            扩展字段的问题字典列表；解析失败时返回空列表
        """
        prompt = render_template(
            _GENERATE_DIVERSE_QUESTIONS_PROMPT,
            {
                "knowledge_chunk": knowledge_chunk,
                "num_questions": num_questions,
            },
        )

        response = self.provider.chat(prompt, temperature=0.7)

        response = preprocess_json_response(response)

        try:
            result = json.loads(response)
            return result.get("questions", [])
        except json.JSONDecodeError as e:
            print(f"多样化问题生成JSON解析失败: {e}")
            print(f"AI返回内容: {response[:200]}...")
            return []