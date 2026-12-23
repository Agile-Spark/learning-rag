"""正确性裁判：对照参考答案，用聊天模型给 0~1 分。"""

from __future__ import annotations

from rag_agent.evaluation.scores import Score
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.models.schemas import ChatMessage
from rag_agent.rag.generation.prompts import extract_json

JUDGE_PROMPT = """你是严格的评测员。对照「参考答案」判断「模型答案」是否正确回答了「问题」。
只看事实是否一致（数字、结论、条件），不看措辞与详略；模型答案漏掉关键事实或与参考答案矛盾要扣分。
只输出一个 JSON：{{"score": 0 到 1 的小数, "reason": "一句话理由"}}
评分：1=完全正确；0.5=部分正确；0=错误或没有回答。

问题：{question}
参考答案：{reference}
模型答案：{answer}"""


def judge_correctness(judge: ChatClient, *, question: str, reference: str, answer: str) -> Score:
    text = answer.strip()
    if not text:
        return Score("correctness", 0.0, "没有回答")
    prompt = JUDGE_PROMPT.format(question=question, reference=reference, answer=text)
    result = judge.complete([ChatMessage("user", prompt)], temperature=0)
    parsed = extract_json(result.text) or {}
    try:
        score = max(0.0, min(1.0, float(parsed["score"])))
    except (ValueError, KeyError, TypeError):
        return Score("correctness", comment=f"裁判输出无法解析：{result.text[:200]}")
    return Score("correctness", score, str(parsed.get("reason", "")))
