"""问题级高风险判定：只看当前问题文本与可配置词表。"""

from __future__ import annotations

DEFAULT_HIGH_RISK_KEYWORDS = (
    "审批",
    "批准",
    "报销",
    "资格",
    "义务",
    "例外",
    "金额",
    "比例",
    "期限",
    "否定",
    "不得",
    "不能",
    "不可以",
    "住宿费",
    "上限",
    "下限",
    "公积金",
    "试用期",
    "请假",
    "加班",
    "工资",
    "工作日",
    "自然日",
    "补贴",
    "年假",
)


def is_high_risk(question: str, keywords: tuple[str, ...] | list[str]) -> bool:
    compact = "".join(question.split())
    if not compact or not keywords:
        return False
    return any(keyword and keyword in compact for keyword in keywords)
