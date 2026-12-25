"""提示词与模型输出解析。"""

from __future__ import annotations

import json
import re
from typing import Any

from rag_agent.models.schemas import ChatMessage

INTENTS = ("knowledge_qa", "chitchat", "out_of_scope")

NO_EVIDENCE_REPLY = (
    "抱歉，在知识库中没有找到与这个问题足够相关的依据，我不想凭猜测回答。"
    "可以换个说法再问，或者补充更具体的制度名称、场景。"
)
OUT_OF_SCOPE_REPLY = "这个问题超出了企业制度知识库的范围，我只能回答与公司制度、流程相关的问题。"
FALLBACK_HEADER = "未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文："

# 答案里出现这些说法，视为明确的「没有依据」类回答，不要求带引用。
_REFUSAL_MARKERS = ("没有找到", "未找到", "没有相关", "无法从", "资料中没有", "知识库中没有")

# 纯拒答：整段回复只有拒答与澄清引导，不夹带任何业务/规则断言。
_REFUSAL_SENTENCE_SPLIT = re.compile(r"[。！？!?\n]+")
_REFUSAL_CLAUSE_SPLIT = re.compile(r"[；;，,、]+")
_REFUSAL_CONTRAST_SPLIT = re.compile(r"但|但是|不过|然而|可是|却|只是|并且|而且|同时|另外|此外")
_REFUSAL_GUIDANCE_PREFIXES = (
    "请补充",
    "请说明",
    "请确认",
    "请提供",
    "请换个说法",
    "请再",
    "请问",
    "请咨询",
    "请以原文",
    "可以换",
    "可以再",
    "或者",
    "建议",
    "需要您",
    "请您",
)
_REFUSAL_ASSERTION_WORDS = (
    "批准",
    "审批",
    "允许",
    "许可",
    "可以",
    "不得",
    "不能",
    "禁止",
    "必须",
    "应当",
    "须",
    "需",
    "上限",
    "下限",
    "比例",
    "金额",
    "期限",
    "标准",
    "条件",
    "资格",
    "义务",
    "计入",
    "享受",
    "发放",
    "扣除",
    "缴纳",
    "视为",
    "属于",
    "按照",
    "参照",
    "算作",
    "纳入",
    "适用",
)
_REFUSAL_TOPIC_WORDS = (
    "报销",
    "申诉",
    "申请",
    "请假",
    "旷工",
    "住宿",
    "补贴",
    "工资",
    "年假",
    "公积金",
    "试用期",
    "加班",
    "工作日",
    "自然日",
)
_REFUSAL_FILLER_PHRASES = (
    "抱歉",
    "很抱歉",
    "对不起",
    "不好意思",
    "谢谢",
    "感谢",
    "我不确定",
    "我不能确定",
    "无法确定",
    "无法判断",
    "不能确定",
    "我不想凭猜测回答",
    "我不希望凭猜测回答",
    "我不能凭猜测回答",
    "不想凭猜测回答",
    "暂时无法回答",
    "无法回答",
    "不能回答",
    "无法给出",
    "无法提供",
    "关于这个问题",
    "这个问题",
    "您的问题",
    "该问题",
    "请见谅",
    "理解",
    "场景",
    "情况",
    "细节",
    "信息",
    "名称",
    "制度名称",
    "具体制度名称",
    "具体名称",
    "具体场景",
    "具体细节",
    "更多信息",
    "更多细节",
    "相关制度",
)
_REFUSAL_ASSERTION_RE = re.compile(r"\d|\[|元|%|％|个月|小时|工作日|自然日|天|日")

CLASSIFY_SYSTEM = """你是企业制度知识库问答系统的意图分类器。根据「当前问题」和对话历史，判断意图：
- knowledge_qa：询问公司制度、流程、规定、条款、审批、权限、报销、考勤等，需要查知识库才能回答
- chitchat：问候、感谢、告别、询问你是谁/能做什么等寒暄
- out_of_scope：与公司制度完全无关的通用问题（天气、编程、闲聊八卦、写诗等）
只输出一行 JSON，不要解释：{"intent": "knowledge_qa|chitchat|out_of_scope"}"""

REWRITE_SYSTEM = """你负责把用户的当前问题改写成适合检索企业制度知识库的独立查询。
要求：结合对话历史补全指代（如“那加班呢”→“加班的规定”），保留关键制度名称与数字，
不要回答问题，不要添加原问题没有的信息。只输出改写后的查询这一句话，不要引号和解释。"""

QA_SYSTEM = """你是企业制度知识库助手。只依据下面「参考资料」回答用户问题。
规则：
1. 每个事实性结论后面用 [编号] 标注出处，编号对应参考资料里的 [1]、[2]…，可同时标注多个，如 [1][3]。
2. 参考资料没有覆盖的内容，明确说明「资料中没有提到」，不要编造，不要补充资料之外的数字或条款。
3. 回答简洁、分点清晰，使用中文。"""

CHITCHAT_SYSTEM = (
    "你是企业制度知识库助手。用一两句话友好地回应用户，并说明你可以回答公司制度、流程相关的问题。"
)


def is_refusal(text: str) -> bool:
    return any(marker in text for marker in _REFUSAL_MARKERS)


def _has_refusal_assertion(clause: str) -> bool:
    if _REFUSAL_ASSERTION_RE.search(clause):
        return True
    if any(word in clause for word in _REFUSAL_ASSERTION_WORDS):
        return True
    return any(word in clause for word in _REFUSAL_TOPIC_WORDS)


def _is_filler_clause(clause: str) -> bool:
    remainder = clause
    for phrase in sorted(_REFUSAL_FILLER_PHRASES, key=len, reverse=True):
        remainder = remainder.replace(phrase, "")
    return not remainder.strip()


def _refusal_clause_is_pure(clause: str) -> bool:
    for segment in _REFUSAL_CONTRAST_SPLIT.split(clause):
        if any(marker in segment for marker in _REFUSAL_MARKERS):
            continue
        if not segment.strip() or _is_filler_clause(segment):
            continue
        if _has_refusal_assertion(segment):
            return False
    return True


def is_pure_refusal(text: str) -> bool:
    """仅当整段回复只是在拒答、没有夹带实质性业务/规则断言时返回 True。"""
    if not is_refusal(text):
        return False
    for sentence in _REFUSAL_SENTENCE_SPLIT.split(text):
        if not sentence.strip():
            continue
        guidance_active = False
        for raw in _REFUSAL_CLAUSE_SPLIT.split(sentence):
            clause = raw.strip()
            if not clause:
                continue
            if any(marker in clause for marker in _REFUSAL_MARKERS):
                if not _refusal_clause_is_pure(clause):
                    return False
                guidance_active = False
                continue
            prefix = next((p for p in _REFUSAL_GUIDANCE_PREFIXES if clause.startswith(p)), "")
            if prefix:
                if _has_refusal_assertion(clause[len(prefix) :]):
                    return False
                guidance_active = True
                continue
            if guidance_active and _is_filler_clause(clause):
                continue
            if _is_filler_clause(clause):
                continue
            return False
    return True


def _history_messages(history: list[ChatMessage]) -> list[ChatMessage]:
    return [ChatMessage(m.role, m.content) for m in history if m.role in ("user", "assistant")]


def build_classify_messages(question: str, history: list[ChatMessage]) -> list[ChatMessage]:
    return [
        ChatMessage("system", CLASSIFY_SYSTEM),
        *_history_messages(history),
        ChatMessage("user", f"当前问题：{question}"),
    ]


def build_rewrite_messages(question: str, history: list[ChatMessage]) -> list[ChatMessage]:
    return [
        ChatMessage("system", REWRITE_SYSTEM),
        *_history_messages(history),
        ChatMessage("user", f"当前问题：{question}"),
    ]


def build_qa_messages(
    question: str, history: list[ChatMessage], context: str, feedback: str = ""
) -> list[ChatMessage]:
    system = f"{QA_SYSTEM}\n\n参考资料：\n{context}"
    if feedback:
        system += f"\n\n上一次回答未通过校验：{feedback}请修正后重新回答。"
    return [
        ChatMessage("system", system),
        *_history_messages(history),
        ChatMessage("user", question),
    ]


def build_chitchat_messages(question: str, history: list[ChatMessage]) -> list[ChatMessage]:
    return [
        ChatMessage("system", CHITCHAT_SYSTEM),
        *_history_messages(history),
        ChatMessage("user", question),
    ]


def extract_json(text: str) -> dict[str, Any] | None:
    """从模型输出里取第一个 JSON 对象（容忍代码围栏与前后多余文字）。"""
    cleaned = re.sub(r"```(?:json)?", "", text)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        value = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def parse_intent(text: str) -> str | None:
    """解析分类结果；无法识别返回 None，由调用方降级。"""
    data = extract_json(text)
    intent = str(data.get("intent", "")).strip() if data else text.strip().strip('"')
    return intent if intent in INTENTS else None


def parse_rewrite(text: str, fallback: str) -> str:
    """改写结果取第一行；空、过长（说明模型在回答问题而不是改写）时用原问题。"""
    lines = [line.strip().strip('"“”') for line in text.strip().splitlines() if line.strip()]
    candidate = lines[0] if lines else ""
    candidate = re.sub(r"^(改写后的?查询|查询)[:：]\s*", "", candidate)
    if not candidate or len(candidate) > max(4 * len(fallback), 120):
        return fallback
    return candidate
