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
TOOL_UNAVAILABLE_REPLY = "检索服务暂不可用，请稍后重试。"
FALLBACK_HEADER = "未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文："

# 答案里出现这些说法，视为明确的「没有依据」类回答，不要求带引用。
_REFUSAL_MARKERS = ("没有找到", "未找到", "没有相关", "无法从", "资料中没有", "知识库中没有")

# 纯拒答：整段回复只有拒答、不确定声明或纯粹的澄清引导，不夹带任何业务/规则断言。
# 默认 fail-closed：只有明确落入下列白名单的片段才放行。
_REFUSAL_SENTENCE_SPLIT = re.compile(r"[。！？!?\n]+")
_REFUSAL_CLAUSE_SPLIT = re.compile(r"[；;，,]+")
_REFUSAL_CITATION_RE = re.compile(r"\[\d{1,3}\]")
_REFUSAL_CONNECTOR_SPLIT = re.compile(
    r"但是|(?<!不)但|不过|然而|可是|却|只是|并且|而且|同时|另外|此外|"
    r"因此|所以|于是|从而|据此|由此可见|这意味着|这说明|进而"
)
_REFUSAL_UNCERTAINTY_RE = re.compile(
    r"^(?:暂时)?(?:无法确定|无法判断|不能确定|不能判断|不确定|难以确定|难以判断|"
    r"无法确认|不能确认|无法得知|无法核实|无法回答|不能回答|无法给出|无法提供|"
    r"无法从|难以从|无法据此|无法根据)"
)
_REFUSAL_START_RE = re.compile(
    r"^(?:在|根据|据|从|经查|经检索|目前|暂时|总体来看|总的来说|"
    r"抱歉|很抱歉|对不起|不好意思)?(?:" + "|".join(_REFUSAL_MARKERS) + r")"
)
_REFUSAL_META_PREFIX_RE = re.compile(r"^(?:或者|可以|请|请您|需要您|麻烦您|再|并|以及)+")
_REFUSAL_META_FIXED_RE = re.compile(
    r"^(?:换个?(?:说法|方式|角度)(?:再问|提问|问)?|再问|再提问|重新提问|"
    r"(?:直接)?(?:参考|以)?原文(?:为准|作准)?)$"
)
_REFUSAL_META_VERB_RE = re.compile(
    r"^(?:补充|提供|说明|告知|确认|描述|具体说明|进一步说明|举例子?|说明一下)"
)
_REFUSAL_META_TOPIC_RE = re.compile(
    r"^(?:更具体|具体|更多|一些|一下|相应的?)?(?:有关|关于|针对|对于|与)?"
    r"[^，。；！？]{0,20}?(?:相关|有关)?的"
    r"(?=(?:制度名称|制度|文件名称|文件|规定名称|规定|名称|文档|场景|情况|细节|"
    r"信息|上下文|原文|出处|依据|条款|说法))"
)
_REFUSAL_META_MODIFIER_RE = re.compile(r"^(?:更具体|具体|更多|一些|一下|相应的?)?的?")
_REFUSAL_META_TARGET_RE = re.compile(
    r"(?:制度名称|制度|文件名称|文件|规定名称|规定|名称|文档|场景|情况|细节|"
    r"信息|上下文|原文|出处|依据|条款|说法|问题|"
    r"相关部门|部门|人事部门|人事部|人事|财务部门|财务部|财务|领导|主管|上级|HR)"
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


def _is_refusal_or_uncertainty_statement(segment: str) -> bool:
    return bool(_REFUSAL_UNCERTAINTY_RE.match(segment) or _REFUSAL_START_RE.match(segment))


def _is_meta_request(clause: str) -> bool:
    """只放行纯粹要求用户补充信息/文档名称/上下文的元请求。"""
    text = _REFUSAL_META_PREFIX_RE.sub("", clause.strip())
    if not text or _REFUSAL_META_FIXED_RE.fullmatch(text):
        return bool(text)
    if re.fullmatch(r"(?:应)?(?:以)?(?:哪份|哪|具体|相关)?(?:文件|原文|条款|制度)(?:为准)?", text):
        return True
    if re.fullmatch(
        r"咨询(?:相关)?(?:部门|人事(?:部门|部)?|财务(?:部门|部)?|领导|主管|上级|HR)",
        text,
    ):
        return True
    verb = _REFUSAL_META_VERB_RE.match(text)
    if not verb:
        return False
    rest = text[verb.end() :]
    if not rest:
        return False
    if re.fullmatch(r"(?:应)?(?:以)?(?:哪份|哪|具体|相关)?(?:文件|原文|条款|制度)(?:为准)?", rest):
        return True
    cleaned = _REFUSAL_META_TOPIC_RE.sub("", rest)
    cleaned = _REFUSAL_META_MODIFIER_RE.sub("", cleaned)
    if not cleaned or not _REFUSAL_META_TARGET_RE.search(cleaned):
        return False
    return not _has_refusal_assertion(cleaned)


def is_pure_refusal(text: str) -> bool:
    """仅当整段回复只是在拒答/不确定声明或纯澄清引导、没有夹带实质性业务断言时返回 True。"""
    if not text.strip():
        return False
    for sentence in _REFUSAL_SENTENCE_SPLIT.split(_REFUSAL_CITATION_RE.sub("", text)):
        if not sentence.strip():
            continue
        for raw in _REFUSAL_CLAUSE_SPLIT.split(sentence):
            clause = raw.strip()
            if not clause:
                continue
            for segment in _REFUSAL_CONNECTOR_SPLIT.split(clause):
                part = segment.strip()
                if not part:
                    continue
                if _is_refusal_or_uncertainty_statement(part):
                    continue
                if _is_meta_request(part):
                    continue
                if _is_filler_clause(part):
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
