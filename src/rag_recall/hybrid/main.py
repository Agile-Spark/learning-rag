"""混合检索 PDF 问答示例入口。"""

from __future__ import annotations

import sys
from pathlib import Path

_RECALL_ROOT = Path(__file__).resolve().parents[1]
if str(_RECALL_ROOT) not in sys.path:
    sys.path.insert(0, str(_RECALL_ROOT))
_DIR = Path(__file__).resolve().parent
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

from search import HybridChatPDF


def main():
    """构建混合检索管道并对示例问题运行 RAG。

    参数:
        无

    返回:
        无
    """
    chatpdf = HybridChatPDF(
        provider="deepseek",
        model="deepseek-v4-1-flash-economy-261017",
        embedding_backend="local",
        alpha=0.5,
    )
    chatpdf.load_or_build()

    queries = [
        "客户经理被投诉了，投诉一次扣多少分",
        "客户经理每年评聘申报时间是怎样的？",
        "客户经理的考核标准是什么？",
    ]
    for query in queries:
        print("\n" + "=" * 50)
        print(f"查询: {query}")
        answer, pages = chatpdf.ask(query)
        print("\n回答:")
        print(answer)
        print("\n来源页码:")
        for page in sorted(pages, key=lambda x: (isinstance(x, str), x)):
            print(f"- 第 {page} 页")
        print("=" * 50)


if __name__ == "__main__":
    main()
