"""多查询 PDF 问答示例入口。"""

from __future__ import annotations

import sys
from pathlib import Path

_RECALL_ROOT = Path(__file__).resolve().parents[1]
if str(_RECALL_ROOT) not in sys.path:
    sys.path.insert(0, str(_RECALL_ROOT))
_DIR = Path(__file__).resolve().parent
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

from chatpdf import MultiQueryChatPDF


def main():
    """加载知识库并对示例问题执行多查询 RAG。

    参数:
        无

    返回:
        无
    """
    chatpdf = MultiQueryChatPDF(
        provider="deepseek",
        model="deepseek-v4-1-flash-economy-261017",
        embedding_backend="local",
    )
    chatpdf.load_or_build()

    print("=== 示例1: 仅多查询检索（不去生成答案）===\n")
    demo_query = "客户经理的考核标准是什么？"
    docs = chatpdf.multi_query_search(demo_query)
    print(f"查询: {demo_query}")
    print(f"找到 {len(docs)} 个相关文档:")
    for i, doc in enumerate(docs, 1):
        preview = doc.page_content[:200]
        suffix = "..." if len(doc.page_content) > 200 else ""
        print(f"\n文档 {i}:\n{preview}{suffix}")

    print("\n" + "=" * 50 + "\n")
    print("=== 示例2: 多查询 RAG 问答 ===\n")

    queries = [
        "客户经理被投诉了，投诉一次扣多少分",
        "客户经理每年评聘申报时间是怎样的？",
        "客户经理的考核标准是什么？",
    ]
    for query in queries:
        print("=" * 50)
        print(f"查询: {query}")
        answer, pages = chatpdf.ask(query)
        print("\n回答:")
        print(answer)
        print("\n来源页码:")
        for page in sorted(pages, key=lambda x: (isinstance(x, str), x)):
            print(f"- 第 {page} 页")
        print("=" * 50 + "\n")


if __name__ == "__main__":
    main()
