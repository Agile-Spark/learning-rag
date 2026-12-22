"""FastAPI 入口：提供健康检查与基于 libs 的轻量接口。

启动（在 backend/ 目录）::

    uv run uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from libs.format import render_template
from libs.helpers import parse_json_response
from libs.provider import list_providers

app = FastAPI(title="learning-rag backend", version="0.1.0")

# 本地前端（Vite 默认端口）调用后端所需的 CORS 白名单
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class RenderRequest(BaseModel):
    """模板渲染请求体。"""

    template: str
    context: dict[str, object] = {}


class RenderResponse(BaseModel):
    """模板渲染结果。"""

    text: str


@app.get("/health")
def health() -> dict[str, str]:
    """存活探针。

    返回:
        固定的 ``{"status": "ok"}``
    """
    return {"status": "ok"}


@app.get("/providers")
def providers() -> dict[str, list[str]]:
    """列出 libs.provider 内置支持的模型厂商（不读取密钥、不发起外部调用）。

    返回:
        ``{"providers": [...]}``
    """
    return {"providers": list_providers()}


@app.post("/render", response_model=RenderResponse)
def render(body: RenderRequest) -> RenderResponse:
    """用 libs.format 渲染 Jinja2 提示词模板。

    参数:
        body: 模板字符串与变量

    返回:
        渲染后的文本

    抛出:
        HTTPException: 模板语法错误或缺少变量时返回 400
    """
    try:
        return RenderResponse(text=render_template(body.template, body.context))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/parse-json")
def parse_json(payload: dict[str, str]) -> dict[str, object]:
    """用 libs.helpers 从模型回复文本中解析 JSON。

    参数:
        payload: 形如 ``{"text": "..."}``

    返回:
        ``{"data": <解析结果或 null>}``
    """
    return {"data": parse_json_response(payload.get("text", ""), default=None)}
