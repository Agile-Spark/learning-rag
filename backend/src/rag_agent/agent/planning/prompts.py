"""快路由、规划与 Agentic 取证的提示词。"""

from __future__ import annotations

from rag_agent.models.schemas import ChatMessage

FAST_ROUTE_SYSTEM = """你是企业制度知识库问答系统的快路由。根据「当前问题」和对话历史输出一行 JSON：
- intent：knowledge_qa（制度/流程/条款等需查库）、chitchat（寒暄）、out_of_scope（与制度库无关）
- needs_plan：仅当 intent 为 knowledge_qa 时有意义。简单单事实查询且问题本身已完整时为 false；
  有指代、列举、对比、总结、多条件、目标不清时为 true。
只输出：{"intent":"knowledge_qa|chitchat|out_of_scope","needs_plan":false}"""

PLAN_SYSTEM = """你是企业制度知识库的查询规划器。根据独立问题和对话历史，输出一行 JSON，不要解释。
字段：
- rewritten_query：补全指代后的独立查询
- task：lookup | enumerate | compare | summarize | followup
- targets：点名的文档或制度标题，没有则 []
- scope：{"category":"","title_keywords":[]}
- constraints：问题中的条件，没有则 []
- evidence_kind：passages（条文）| documents（文档清单）| mixed（先定文档再取条文）
- signals：{"multi_doc":false,"multi_condition":false,"depends_on_history":false,
  "underspecified":false,"needs_iteration":false}
- mode：standard | adaptive | agentic
- actions：数组，最多 5 项。每项 type 为 search_passages | list_documents | search_in_docs。
  search_passages / search_in_docs 带 query；search_in_docs 带 titles；
  list_documents 带 category、title_keywords。
规则：
- 单事实 lookup 用 standard，一条 search_passages。
- 列举文档用 adaptive + list_documents。
- 点名多文档对比且目标明确用 adaptive，按文档拆成多条 search_in_docs。
- 只有 needs_iteration 为 true 时才用 agentic。
- 不要发明库中不存在的过滤条件。"""

AGENTIC_SYSTEM = """你在为企业制度问答收集证据。根据问题和已有观察，决定下一步。
只输出一行 JSON：
- 调用工具：{"action":"tool","name":"search_passages|list_documents|search_in_docs",
  "query":"","titles":[],"category":"","title_keywords":[]}
- 结束取证：{"action":"finish"}
规则：只使用上述工具；不要重复已经执行过的相同调用；证据足够就 finish。
不要回答用户问题。"""


def _history_messages(history: list[ChatMessage]) -> list[ChatMessage]:
    return [ChatMessage(m.role, m.content) for m in history if m.role in ("user", "assistant")]


def build_fast_route_messages(question: str, history: list[ChatMessage]) -> list[ChatMessage]:
    return [
        ChatMessage("system", FAST_ROUTE_SYSTEM),
        *_history_messages(history),
        ChatMessage("user", f"当前问题：{question}"),
    ]


def build_plan_messages(question: str, history: list[ChatMessage]) -> list[ChatMessage]:
    return [
        ChatMessage("system", PLAN_SYSTEM),
        *_history_messages(history),
        ChatMessage("user", f"当前问题：{question}"),
    ]


def build_agentic_messages(
    question: str, observations: list[str], history: list[ChatMessage]
) -> list[ChatMessage]:
    observed = "\n".join(observations) if observations else "（尚无观察）"
    return [
        ChatMessage("system", AGENTIC_SYSTEM),
        *_history_messages(history),
        ChatMessage("user", f"当前问题：{question}\n\n已有观察：\n{observed}"),
    ]
