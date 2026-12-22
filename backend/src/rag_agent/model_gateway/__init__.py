"""模型接入层：统一的 Chat / Embedding / Reranker 客户端、逻辑模型注册与选择。

底层用 LiteLLM SDK。对外入口是 ModelGateway（见 client.py）；本包 __init__ 不做导入，
避免与 config 循环引用。
"""
