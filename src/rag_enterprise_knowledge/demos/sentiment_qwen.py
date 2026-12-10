"""通义千问舆情正负向判断示例脚本。"""

import os

import dashscope

dashscope.api_key = os.getenv("DASHSCOPE_API_KEY")


def get_response(messages):
    """调用通义千问模型完成对话生成并返回原始 API 响应。

    参数:
        messages: OpenAI 风格的对话消息列表，每项含 role 与 content

    返回:
        DashScope Generation 接口的完整响应对象
    """
    response = dashscope.Generation.call(
        model="qwen-turbo", messages=messages, result_format="message"
    )
    return response


review = "这款音效特别好 给你意想不到的音质。"
messages = [
    {
        "role": "system",
        "content": "你是一名舆情分析师，帮我判断产品口碑的正负向，回复请用一个词语：正向 或者 负向",
    },
    {"role": "user", "content": review},
]

response = get_response(messages)
print(response.output.choices[0].message.content)
