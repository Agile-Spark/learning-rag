"""DashScope 文本嵌入接口调用示例。"""

import os

import dashscope
from dashscope import TextEmbedding

api_key = os.getenv("DASHSCOPE_API_KEY")
dashscope.api_key = api_key


def get_single_text_embedding():
    """调用 DashScope 对单条文本生成嵌入向量并打印响应。

    参数:
        无

    返回:
        无
    """
    resp = TextEmbedding.call(
        model=TextEmbedding.Models.text_embedding_v1, input="这是要转换为嵌入向量的文本"
    )
    print(resp)


def get_batch_text_embedding():
    """调用 DashScope 对多条文本批量生成嵌入向量并打印响应。

    参数:
        无

    返回:
        无
    """
    resp = TextEmbedding.call(
        model=TextEmbedding.Models.text_embedding_v1, input=["文本1", "文本2", "文本3"]
    )
    print(resp)


if __name__ == "__main__":
    get_single_text_embedding()
    get_batch_text_embedding()
