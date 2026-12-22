# libs.helpers

跨模块复用的小工具。

## parse_json_response

从 LLM 回复中解析 JSON：自动去掉 ` ```json ` 代码块，并尽量从前后杂质文本中截取对象/数组；失败时可回退 `json_repair`。

```python
from libs.helpers import parse_json_response

data = parse_json_response(model_text)
# 失败时给默认值，不抛异常
data = parse_json_response(model_text, default={"items": []})
```
