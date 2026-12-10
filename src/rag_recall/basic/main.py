"""基础 PDF 向量检索问答示例入口。"""

from __future__ import annotations

import sys
from pathlib import Path

# 保证可 import common / chatpdf
_RECALL_ROOT = Path(__file__).resolve().parents[1]
if str(_RECALL_ROOT) not in sys.path:
    sys.path.insert(0, str(_RECALL_ROOT))
_BASIC_DIR = Path(__file__).resolve().parent
if str(_BASIC_DIR) not in sys.path:
    sys.path.insert(0, str(_BASIC_DIR))

from chatpdf import BasicChatPDF


def main():
    """演示 PDF 入库与基础相似度检索问答。

    参数:
        无

    返回:
        无
    """
    chatpdf = BasicChatPDF(
        provider="deepseek",
        model="deepseek-v4-1-flash-economy-261017",
        embedding_backend="local",
    )
    chatpdf.load_or_build()

    query = "客户经理被投诉了，投诉一次扣多少分"
    print(f"查询: {query}\n")
    answer, pages = chatpdf.ask(query)
    print(answer)
    print("\n来源:")
    for page in sorted(pages, key=lambda x: (isinstance(x, str), x)):
        print(f"文本块页码: {page}")


if __name__ == "__main__":
    main()
