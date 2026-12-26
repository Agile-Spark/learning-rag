"""Agent 可调用的取证工具：条文检索与文档查询。"""

from rag_agent.agent.tools.actions import action_key, aexecute_action
from rag_agent.agent.tools.documents import alist_documents
from rag_agent.agent.tools.passages import asearch_passages

__all__ = ["action_key", "aexecute_action", "alist_documents", "asearch_passages"]
