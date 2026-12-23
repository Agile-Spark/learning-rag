"""Agent 可调用的取证工具：条文检索与文档查询。"""

from rag_agent.agent.tools.actions import action_key, run_action
from rag_agent.agent.tools.documents import list_documents
from rag_agent.agent.tools.passages import search_passages

__all__ = ["action_key", "list_documents", "run_action", "search_passages"]
