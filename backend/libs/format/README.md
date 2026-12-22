# libs.format

基于 Jinja2 的通用字符串模板引擎：传入提示词模板（字符串或 `.j2` 文件）+ 结构化替换内容，返回渲染结果。

## 用法

```python
from libs.format import render_template, StringTemplateEngine

template = "你好 {{ a }}，金额={{ b }}"

# dict
print(render_template(template, {"a": 111, "b": 22222}))

# JSON 字符串
print(render_template(template, '{"a":111,"b":22222}'))

# 简化字面量（自动补全 key 引号）
print(render_template(template, "{a:111,b:22222}"))

# .j2 / .jinja / .jinja2 文件路径
print(render_template("prompts/demo.j2", {"a": 111, "b": 22222}))

# 引擎实例（可配置 strict）
engine = StringTemplateEngine(strict=True)
print(engine.render("Q: {{ question }}", {"question": "什么是 RAG？"}))
```

模板语法使用 Jinja2：`{{ name }}`、`{% if ... %}`、`{% include %}`（相对模板文件目录）等均可用。
