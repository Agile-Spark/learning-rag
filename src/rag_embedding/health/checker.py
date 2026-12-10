"""知识库健康度检查：覆盖、时效与一致性评估。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from libs.format import render_template
from libs.provider import LLMProvider, create_provider

_PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
_MISSING_PROMPT = _PROMPTS_DIR / "check_missing.j2"
_OUTDATED_PROMPT = _PROMPTS_DIR / "check_outdated.j2"
_CONFLICTING_PROMPT = _PROMPTS_DIR / "check_conflicting.j2"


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


def _as_float(value, default: float = 0.0) -> float:
    """将模型返回的评分字段安全转为 float。

    参数:
        value: 原始评分（可能是 float/int/str，或无法解析的值）
        default: 转换失败时的默认值，默认 0.0

    返回:
        浮点评分
    """
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class KnowledgeBaseHealthChecker:
    def __init__(
        self,
        provider: str | LLMProvider = "qianwen",
        model: str | None = None,
    ):
        """初始化知识库健康度检查器。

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
        self.health_report = {}

    def check_missing_knowledge(self, knowledge_base, test_queries):
        """借助大模型分析测试查询，识别知识库覆盖缺口。

        参数:
            knowledge_base: 知识切片列表，每项含 id、content 等字段
            test_queries: 测试查询列表，每项含 query 及可选 expected_answer

        返回:
            含 missing_knowledge、coverage_score 等的 JSON 字典；失败时返回 None
        """
        knowledge_summary = []
        for chunk in knowledge_base:
            knowledge_summary.append(
                f"ID: {chunk.get('id', 'unknown')} - {chunk.get('content', '')}"
            )

        knowledge_text = "\n".join(knowledge_summary)

        queries_lines = []
        for query_info in test_queries:
            query = query_info["query"]
            expected = query_info.get("expected_answer", "")
            queries_lines.append(f"查询: {query} | 期望答案: {expected}")

        queries_text = "\n".join(queries_lines)

        prompt = render_template(
            _MISSING_PROMPT,
            {
                "knowledge_text": knowledge_text,
                "queries_text": queries_text,
            },
        )

        try:
            response = self.provider.chat(prompt, temperature=0.3)
            response = preprocess_json_response(response)
            result = json.loads(response)
            return result

        except Exception as e:
            print(f"LLM检查缺少知识失败: {e}")
            return None

    def check_outdated_knowledge(self, knowledge_base):
        """借助大模型判断知识库中可能过时或需更新的内容。

        参数:
            knowledge_base: 知识切片列表，含 content、id、last_updated 等

        返回:
            含 outdated_knowledge、freshness_score 等的 JSON 字典；失败时返回 None
        """
        knowledge_lines = []
        for chunk in knowledge_base:
            content = chunk.get("content", "")
            chunk_id = chunk.get("id", "unknown")
            last_updated = chunk.get("last_updated", "unknown")
            knowledge_lines.append(
                f"ID: {chunk_id} | 更新时间: {last_updated} | 内容: {content}"
            )

        knowledge_text = "\n".join(knowledge_lines)
        current_time = datetime.now().strftime("%Y年%m月%d日")

        prompt = render_template(
            _OUTDATED_PROMPT,
            {
                "knowledge_text": knowledge_text,
                "current_time": current_time,
            },
        )

        try:
            response = self.provider.chat(prompt, temperature=0.3)
            response = preprocess_json_response(response)
            result = json.loads(response)
            return result

        except Exception as e:
            print(f"LLM检查过期知识失败: {e}")
            return None

    def check_conflicting_knowledge(self, knowledge_base):
        """借助大模型检测知识库内相互矛盾或不一致的信息。

        参数:
            knowledge_base: 知识切片列表

        返回:
            含 conflicting_knowledge、consistency_score 等的 JSON 字典；失败时返回 None
        """
        knowledge_lines = []
        for chunk in knowledge_base:
            content = chunk.get("content", "")
            chunk_id = chunk.get("id", "unknown")
            knowledge_lines.append(f"ID: {chunk_id} | 内容: {content}")

        knowledge_text = "\n".join(knowledge_lines)

        prompt = render_template(
            _CONFLICTING_PROMPT,
            {"knowledge_text": knowledge_text},
        )

        try:
            response = self.provider.chat(prompt, temperature=0.3)
            response = preprocess_json_response(response)
            result = json.loads(response)
            return result

        except Exception as e:
            print(f"LLM检查冲突知识失败: {e}")
            return None

    def calculate_overall_health_score(
        self, missing_result, outdated_result, conflicting_result
    ):
        """根据覆盖、新鲜度与一致性分项得分加权得到综合健康分。

        参数:
            missing_result: 缺失知识检查结果字典
            outdated_result: 过期知识检查结果字典
            conflicting_result: 冲突知识检查结果字典

        返回:
            0 到 1 之间的综合健康度浮点数
        """
        missing_result = missing_result or {}
        outdated_result = outdated_result or {}
        conflicting_result = conflicting_result or {}

        coverage_score = _as_float(missing_result.get("coverage_score", 0))
        freshness_score = _as_float(outdated_result.get("freshness_score", 0))
        consistency_score = _as_float(conflicting_result.get("consistency_score", 0))

        # 写回数值，避免后续打印/计算再次遇到字符串评分
        missing_result["coverage_score"] = coverage_score
        outdated_result["freshness_score"] = freshness_score
        conflicting_result["consistency_score"] = consistency_score

        overall_score = (
            coverage_score * 0.4
            + freshness_score * 0.3
            + consistency_score * 0.3
        )

        return overall_score

    def generate_health_report(self, knowledge_base, test_queries):
        """执行全流程健康检查并汇总为结构化报告。

        参数:
            knowledge_base: 待检查的知识切片列表
            test_queries: 用于覆盖率评估的测试查询列表

        返回:
            含综合分、分项结果、建议与检查时间的完整报告字典
        """
        print("正在检查知识库健康度...")

        print("1. 检查缺少的知识...")
        missing_result = self.check_missing_knowledge(knowledge_base, test_queries)

        print("2. 检查过期的知识...")
        outdated_result = self.check_outdated_knowledge(knowledge_base)

        print("3. 检查冲突的知识...")
        conflicting_result = self.check_conflicting_knowledge(knowledge_base)

        missing_result = missing_result or {
            "missing_knowledge": [],
            "coverage_score": 0.0,
            "completeness_analysis": "检查失败",
        }
        outdated_result = outdated_result or {
            "outdated_knowledge": [],
            "freshness_score": 0.0,
            "update_recommendations": "检查失败",
        }
        conflicting_result = conflicting_result or {
            "conflicting_knowledge": [],
            "consistency_score": 0.0,
            "conflict_analysis": "检查失败",
        }

        overall_score = self.calculate_overall_health_score(
            missing_result, outdated_result, conflicting_result
        )

        report = {
            "overall_health_score": overall_score,
            "health_level": self.get_health_level(overall_score),
            "missing_knowledge": missing_result,
            "outdated_knowledge": outdated_result,
            "conflicting_knowledge": conflicting_result,
            "recommendations": self.generate_recommendations(
                missing_result, outdated_result, conflicting_result
            ),
            "check_date": datetime.now().isoformat(),
        }

        return report

    def get_health_level(self, score):
        """将数值健康分映射为中文等级描述。

        参数:
            score: 综合健康度评分

        返回:
            等级字符串（优秀、良好、一般、需要改进）
        """
        if score >= 0.8:
            return "优秀"
        elif score >= 0.6:
            return "良好"
        elif score >= 0.4:
            return "一般"
        else:
            return "需要改进"

    def generate_recommendations(
        self, missing_result, outdated_result, conflicting_result
    ):
        """依据三项检查结果生成可执行的维护建议列表。

        参数:
            missing_result: 缺失知识检查结果
            outdated_result: 过期知识检查结果
            conflicting_result: 冲突知识检查结果

        返回:
            字符串建议列表
        """
        recommendations = []
        missing_result = missing_result or {}
        outdated_result = outdated_result or {}
        conflicting_result = conflicting_result or {}

        missing_count = len(missing_result.get("missing_knowledge", []) or [])
        if missing_count > 0:
            recommendations.append(f"补充{missing_count}个缺少的知识点，提高覆盖率")

        outdated_count = len(outdated_result.get("outdated_knowledge", []) or [])
        if outdated_count > 0:
            recommendations.append(f"更新{outdated_count}个过期知识点，确保信息时效性")

        conflicting_count = len(
            conflicting_result.get("conflicting_knowledge", []) or []
        )
        if conflicting_count > 0:
            recommendations.append(f"解决{conflicting_count}个知识冲突，提高一致性")

        if not recommendations:
            recommendations.append("知识库状态良好，建议定期维护")

        return recommendations