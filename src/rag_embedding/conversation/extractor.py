"""对话知识提取器：从对话抽取知识点并合并相似条目。"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from libs.format import render_template
from libs.provider import LLMProvider, create_provider

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_EXTRACT_PROMPT = _PROMPTS_DIR / "extract_knowledge.j2"
_MERGE_PROMPT = _PROMPTS_DIR / "merge_knowledge.j2"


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


class ConversationKnowledgeExtractor:
    def __init__(
        self,
        provider: str | LLMProvider = "qianwen",
        model: str | None = None,
    ):
        """初始化对话知识提取器。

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
        self.extracted_knowledge = []
        self.knowledge_frequency = Counter()

    def extract_knowledge_from_conversation(self, conversation):
        """从单段对话文本中抽取结构化知识点及摘要。

        参数:
            conversation: 用户与 AI 的完整对话文本

        返回:
            含 extracted_knowledge、conversation_summary、user_intent 的字典；解析失败时返回空知识与占位摘要
        """
        prompt = render_template(
            _EXTRACT_PROMPT,
            {"conversation": conversation},
        )
        response = self.provider.chat(prompt, temperature=0.3)
        response = preprocess_json_response(response)

        try:
            result = json.loads(response)
            return result
        except json.JSONDecodeError as e:
            print(f"对话知识提取JSON解析失败: {e}")
            print(f"AI返回内容: {response[:200]}...")
            return {
                "extracted_knowledge": [],
                "conversation_summary": "无法解析对话",
                "user_intent": "未知",
            }

    def batch_extract_knowledge(self, conversations):
        """对多段对话依次抽取知识并累计出现频次。

        参数:
            conversations: 对话文本列表

        返回:
            所有对话合并后的 extracted_knowledge 列表
        """
        all_knowledge = []

        for i, conversation in enumerate(conversations):
            print(f"正在处理对话 {i + 1}/{len(conversations)}...")

            result = self.extract_knowledge_from_conversation(conversation)
            all_knowledge.extend(result.get("extracted_knowledge", []))

            for knowledge in result.get("extracted_knowledge", []):
                key = f"{knowledge['knowledge_type']}:{knowledge['content'][:50]}"
                self.knowledge_frequency[key] += 1

        return all_knowledge

    def merge_similar_knowledge(self, knowledge_list):
        """过滤临时类知识后，按类型分组并用模型合并相似条目。

        参数:
            knowledge_list: 知识点字典列表

        返回:
            合并后的知识点列表
        """
        filtered_knowledge = [
            knowledge
            for knowledge in knowledge_list
            if knowledge.get("knowledge_type") not in ["需求", "问题"]
        ]

        print(f"过滤前知识点数量: {len(knowledge_list)}")
        print(f"过滤后知识点数量: {len(filtered_knowledge)}")
        print(
            f"过滤掉的'需求'和'问题'类型知识点: {len(knowledge_list) - len(filtered_knowledge)}"
        )

        knowledge_by_type = {}
        for knowledge in filtered_knowledge:
            knowledge_type = knowledge.get("knowledge_type", "其他")
            if knowledge_type not in knowledge_by_type:
                knowledge_by_type[knowledge_type] = []
            knowledge_by_type[knowledge_type].append(knowledge)

        merged_knowledge = []

        for knowledge_type, knowledge_group in knowledge_by_type.items():
            if len(knowledge_group) == 1:
                merged_knowledge.append(knowledge_group[0])
            else:
                merged = self.merge_knowledge_with_llm(knowledge_group, knowledge_type)
                merged_knowledge.append(merged)

        return merged_knowledge

    def merge_knowledge_with_llm(self, knowledge_group, knowledge_type):
        """将同一知识类型下的多条记录合并为一条结构化知识点。

        参数:
            knowledge_group: 待合并的同类型知识点列表
            knowledge_type: 知识类型标识

        返回:
            合并后的知识点字典；JSON 解析失败时退回置信度最高的一条并附带聚合元数据
        """
        knowledge_contents = []
        all_keywords = set()
        all_sources = []

        for i, knowledge in enumerate(knowledge_group, 1):
            content = knowledge.get("content", "")
            confidence = knowledge.get("confidence", 0.5)
            keywords = knowledge.get("keywords", [])
            source = knowledge.get("source", "")
            category = knowledge.get("category", "")

            knowledge_contents.append(f"{i}. 内容: {content}")
            knowledge_contents.append(f"   置信度: {confidence}")
            knowledge_contents.append(f"   分类: {category}")
            knowledge_contents.append(f"   来源: {source}")
            knowledge_contents.append(f"   关键词: {', '.join(keywords)}")
            knowledge_contents.append("")

            all_keywords.update(keywords)
            if source and source not in all_sources:
                all_sources.append(source)

        prompt = render_template(
            _MERGE_PROMPT,
            {
                "knowledge_type": knowledge_type,
                "knowledge_contents": "\n".join(knowledge_contents),
                "frequency": len(knowledge_group),
            },
        )
        response = self.provider.chat(prompt, temperature=0.3)
        response = preprocess_json_response(response)

        try:
            result = json.loads(response)
            return result
        except json.JSONDecodeError as e:
            print(f"知识合并JSON解析失败: {e}")
            print(f"AI返回内容: {response[:200]}...")

            best_knowledge = max(knowledge_group, key=lambda x: x.get("confidence", 0))
            return {
                "knowledge_type": knowledge_type,
                "content": best_knowledge["content"],
                "confidence": best_knowledge.get("confidence", 0.5),
                "frequency": len(knowledge_group),
                "keywords": list(all_keywords),
                "category": best_knowledge["category"],
                "sources": all_sources,
            }
