"""Jina 与 LLM 文档重排实现。"""

import os
from concurrent.futures import ThreadPoolExecutor

import requests
from dotenv import load_dotenv
from openai import OpenAI

from core import prompts


class JinaReranker:
    def __init__(self):
        """初始化 Jina 重排客户端并组装 API 请求头。"""
        self.url = "https://api.jina.ai/v1/rerank"
        self.headers = self.get_headers()

    def get_headers(self):
        """从环境变量加载 Jina API 密钥并生成 HTTP 请求头。

        参数:
            无

        返回:
            含 Content-Type 与 Authorization 的请求头字典
        """
        load_dotenv()
        jina_api_key = os.getenv("JINA_API_KEY")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {jina_api_key}",
        }
        return headers

    def rerank(self, query, documents, top_n=10):
        """调用 Jina Rerank API 对文档列表按查询相关性重排。

        参数:
            query: 检索查询文本
            documents: 待重排的文档字符串列表
            top_n: 返回的最相关文档数量，默认 10

        返回:
            Jina API 返回的 JSON 响应（含重排结果）
        """
        data = {
            "model": "jina-reranker-v2-base-multilingual",
            "query": query,
            "top_n": top_n,
            "documents": documents,
        }

        response = requests.post(url=self.url, headers=self.headers, json=data)

        return response.json()


class LLMReranker:
    def __init__(self, provider: str = "dashscope"):
        """初始化 LLM 重排器，加载提示词与结构化输出 schema。

        参数:
            provider: LLM 服务商，openai 或 dashscope，默认 dashscope

        返回:
            无
        """
        self.provider = provider.lower()
        self.llm = self.set_up_llm()
        self.system_prompt_rerank_single_block = (
            prompts.RerankingPrompt.system_prompt_rerank_single_block
        )
        self.system_prompt_rerank_multiple_blocks = (
            prompts.RerankingPrompt.system_prompt_rerank_multiple_blocks
        )
        self.schema_for_single_block = prompts.RetrievalRankingSingleBlock
        self.schema_for_multiple_blocks = prompts.RetrievalRankingMultipleBlocks

    def set_up_llm(self):
        """按 provider 配置并返回 OpenAI 客户端或 DashScope 模块。

        参数:
            无

        返回:
            OpenAI 客户端实例，或 dashscope 模块（DashScope 模式）
        """
        load_dotenv()
        if self.provider == "openai":
            return OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        elif self.provider == "dashscope":
            import dashscope

            dashscope.api_key = os.getenv("DASHSCOPE_API_KEY")
            return dashscope
        else:
            raise ValueError(f"不支持的 LLM provider: {self.provider}")

    def get_rank_for_single_block(self, query, retrieved_document):
        """使用 LLM 对单个检索文本块评估与查询的相关性。

        参数:
            query: 用户查询文本
            retrieved_document: 待评分的单个检索文本块内容

        返回:
            含 relevance_score 等字段的字典（OpenAI 为结构化解析结果）
        """
        user_prompt = f'/nHere is the query:/n"{query}"/n/nHere is the retrieved text block:/n"""/n{retrieved_document}/n"""/n'
        if self.provider == "openai":
            completion = self.llm.beta.chat.completions.parse(
                model="gpt-4o-mini-2024-07-18",
                temperature=0,
                messages=[
                    {
                        "role": "system",
                        "content": self.system_prompt_rerank_single_block,
                    },
                    {"role": "user", "content": user_prompt},
                ],
                response_format=self.schema_for_single_block,
            )
            response = completion.choices[0].message.parsed
            response_dict = response.model_dump()
            return response_dict
        elif self.provider == "dashscope":
            messages = [
                {"role": "system", "content": self.system_prompt_rerank_single_block},
                {"role": "user", "content": user_prompt},
            ]
            rsp = self.llm.Generation.call(
                model="qwen-turbo",
                messages=messages,
                temperature=0,
                result_format="message",
            )
            # 健壮性检查，防止 rsp 为 None 或非 dict
            if not rsp or not isinstance(rsp, dict):
                raise RuntimeError(f"DashScope返回None或非dict: {rsp}")
            if "output" in rsp and "choices" in rsp["output"]:
                content = rsp["output"]["choices"][0]["message"]["content"]
                return {"relevance_score": 0.0, "reasoning": content}
            else:
                raise RuntimeError(f"DashScope返回格式异常: {rsp}")
        else:
            raise ValueError(f"不支持的 LLM provider: {self.provider}")

    def get_rank_for_multiple_blocks(self, query, retrieved_documents):
        """使用 LLM 对一批文本块批量评估与查询的相关性。

        参数:
            query: 用户查询文本
            retrieved_documents: 待评分的文本块字符串列表

        返回:
            含 block_rankings 列表的字典，或与块数对应的评分结构
        """
        formatted_blocks = "\n\n---\n\n".join(
            [
                f'Block {i + 1}:\n\n"""\n{text}\n"""'
                for i, text in enumerate(retrieved_documents)
            ]
        )
        user_prompt = (
            f'Here is the query: "{query}"\n\n'
            "Here are the retrieved text blocks:\n"
            f"{formatted_blocks}\n\n"
            f"You should provide exactly {len(retrieved_documents)} rankings, in order."
        )
        if self.provider == "openai":
            completion = self.llm.beta.chat.completions.parse(
                model="gpt-4o-mini-2024-07-18",
                temperature=0,
                messages=[
                    {
                        "role": "system",
                        "content": self.system_prompt_rerank_multiple_blocks,
                    },
                    {"role": "user", "content": user_prompt},
                ],
                response_format=self.schema_for_multiple_blocks,
            )
            response = completion.choices[0].message.parsed
            response_dict = response.model_dump()
            return response_dict
        elif self.provider == "dashscope":
            messages = [
                {
                    "role": "system",
                    "content": self.system_prompt_rerank_multiple_blocks,
                },
                {"role": "user", "content": user_prompt},
            ]
            rsp = self.llm.Generation.call(
                model="qwen-turbo",
                messages=messages,
                temperature=0,
                result_format="message",
            )
            # 健壮性检查，防止 rsp 为 None 或非 dict
            if not rsp or not isinstance(rsp, dict):
                raise RuntimeError(f"DashScope返回None或非dict: {rsp}")
            if "output" in rsp and "choices" in rsp["output"]:
                content = rsp["output"]["choices"][0]["message"]["content"]
                return {
                    "block_rankings": [
                        {"relevance_score": 0.0, "reasoning": content}
                        for _ in retrieved_documents
                    ]
                }
            else:
                raise RuntimeError(f"DashScope返回格式异常: {rsp}")
        else:
            raise ValueError(f"不支持的 LLM provider: {self.provider}")

    def rerank_documents(
        self,
        query: str,
        documents: list,
        documents_batch_size: int = 4,
        llm_weight: float = 0.7,
    ):
        """并行分批调用 LLM 重排并与向量距离分数加权融合后排序。

        参数:
            query: 检索查询语句
            documents: 待重排文档列表，每项需含 text 与 distance
            documents_batch_size: 每批送入 LLM 的文档数，默认 4；为 1 时逐条重排
            llm_weight: LLM 相关性分数权重（0–1），其余为向量 distance 权重，默认 0.7

        返回:
            按 combined_score 降序排列的文档字典列表
        """
        doc_batches = [
            documents[i : i + documents_batch_size]
            for i in range(0, len(documents), documents_batch_size)
        ]
        vector_weight = 1 - llm_weight

        if documents_batch_size == 1:

            def process_single_doc(doc):
                """对单个文档调用 LLM 评分并计算融合分数。

                参数:
                    doc: 含 text、distance 等字段的检索结果字典

                返回:
                    附加 relevance_score、combined_score 的文档副本
                """
                ranking = self.get_rank_for_single_block(query, doc["text"])

                doc_with_score = doc.copy()
                doc_with_score["relevance_score"] = ranking["relevance_score"]
                doc_with_score["combined_score"] = round(
                    llm_weight * ranking["relevance_score"]
                    + vector_weight * doc["distance"],
                    4,
                )
                return doc_with_score

            # 多线程并行处理，max_workers=1 保证 dashscope LLM 串行调用，避免 QPS 超限
            with ThreadPoolExecutor(max_workers=1) as executor:
                all_results = list(executor.map(process_single_doc, documents))

        else:

            def process_batch(batch):
                """对一批文档批量 LLM 重排并计算各文档融合分数。

                参数:
                    batch: 同一批待重排的文档字典列表

                返回:
                    附加评分字段后的该批文档列表
                """
                texts = [doc["text"] for doc in batch]
                rankings = self.get_rank_for_multiple_blocks(query, texts)
                results = []
                block_rankings = rankings.get("block_rankings", [])

                if len(block_rankings) < len(batch):
                    print(
                        f"\nWarning: Expected {len(batch)} rankings but got {len(block_rankings)}"
                    )
                    for i in range(len(block_rankings), len(batch)):
                        doc = batch[i]
                        print(
                            f"Missing ranking for document on page {doc.get('page', 'unknown')}:"
                        )
                        print(f"Text preview: {doc['text'][:100]}...\n")

                    for _ in range(len(batch) - len(block_rankings)):
                        block_rankings.append(
                            {
                                "relevance_score": 0.0,
                                "reasoning": "Default ranking due to missing LLM response",
                            }
                        )

                for doc, rank in zip(batch, block_rankings):
                    doc_with_score = doc.copy()
                    doc_with_score["relevance_score"] = rank["relevance_score"]
                    doc_with_score["combined_score"] = round(
                        llm_weight * rank["relevance_score"]
                        + vector_weight * doc["distance"],
                        4,
                    )
                    results.append(doc_with_score)
                return results

            # 多线程并行处理，max_workers=1 保证 dashscope LLM 串行调用，避免 QPS 超限
            with ThreadPoolExecutor(max_workers=1) as executor:
                batch_results = list(executor.map(process_batch, doc_batches))

            all_results = []
            for batch in batch_results:
                all_results.extend(batch)

        all_results.sort(key=lambda x: x["combined_score"], reverse=True)
        return all_results
