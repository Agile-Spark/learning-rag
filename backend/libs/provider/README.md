# libs.provider

统一的模型 Provider 构造：默认支持 **DeepSeek** 与 **通义千问（qianwen）**，密钥与 `base_url` 均可从 env 配置。

## 快速开始

`backend/.env`（可参考 `backend/.env.example`；也兼容仓库根 `.env`）：

```bash
DEEPSEEK_API_KEY=sk-...
DEEPSEEK_BASE_URL=https://api.deepseek.com

DASHSCOPE_API_KEY=sk-...
# 也可使用 QIANWEN_API_KEY 作为千问别名
QIANWEN_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
```

```python
from libs.provider import create_provider, list_providers

print(list_providers())  # ['deepseek', 'qianwen']

# 千问（默认，base_url 读 env 或内置默认）
qwen = create_provider("qianwen")
print(qwen.chat("用一句话介绍 RAG"))

# DeepSeek
ds = create_provider("deepseek")
print(ds.chat("用一句话介绍向量检索"))

# 覆盖模型 / base_url
qwen = create_provider(
    "qianwen",
    model="qwen-plus",
    base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
)
```

## 环境变量

| Provider | API Key（按优先级） | Base URL 环境变量 | 默认 Base URL | 默认聊天模型 |
|----------|---------------------|-------------------|---------------|--------------|
| `deepseek` | `DEEPSEEK_API_KEY` | `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | `deepseek-chat` |
| `qianwen` | `DASHSCOPE_API_KEY` / `QIANWEN_API_KEY` | `QIANWEN_BASE_URL` / `DASHSCOPE_BASE_URL` | DashScope compatible-mode | `qwen-turbo-latest` |

`base_url` 解析优先级：`create_provider(..., base_url=...)` > 环境变量 > 内置默认值。

`create_provider` 会自动查找并加载：`backend/.env`、`env`，当前工作目录的 `.env` / `env`，`backend/src/rag_enterprise_knowledge/.env` / `env`，以及仓库根 `.env`。
