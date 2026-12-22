"""模型调用的统一异常。上层只需要区分「不可用」「请求有误」「响应异常」「未注册」。"""

from __future__ import annotations


class ModelGatewayError(Exception):
    """模型相关错误的基类。"""


class ModelUnavailableError(ModelGatewayError):
    """模型暂时用不了：缺依赖、缺权重、没配模型配置、连不上、超时、限流或供应商 5xx。

    属于运行前提问题，入库时不按单份文档失败处理。
    """


class ModelRequestError(ModelGatewayError):
    """请求本身有问题：鉴权失败、模型不存在、参数不合法、超出上下文长度（供应商返回 4xx）。"""


class ModelResponseError(ModelGatewayError):
    """响应不符合约定：结构缺字段、条数或向量维度不对。"""


class ModelNotRegisteredError(ModelGatewayError):
    """逻辑模型没有注册，或能力类型不匹配。"""


def translate_litellm_error(exc: Exception) -> Exception:
    """把 LiteLLM SDK 抛出的异常转成上面的统一异常。

    只翻译 litellm / openai 包里定义的异常（LiteLLM 的异常体系继承自 openai 的）；
    其余异常多半是程序错误，原样返回，不吞掉。litellm 导入较慢，所以放在函数里，
    只有真的出错时才导入。
    """
    if isinstance(exc, ModelGatewayError):
        return exc
    if type(exc).__module__.split(".")[0] not in ("litellm", "openai"):
        return exc
    import litellm

    detail = f"{type(exc).__name__}: {str(exc)[:300]}"
    status = getattr(exc, "status_code", None)
    retryable_status = isinstance(status, int) and (status == 429 or status >= 500)
    if retryable_status or isinstance(
        exc,
        litellm.exceptions.Timeout
        | litellm.exceptions.APIConnectionError
        | litellm.exceptions.RateLimitError
        | litellm.exceptions.ServiceUnavailableError
        | litellm.exceptions.InternalServerError
        | litellm.exceptions.BadGatewayError,
    ):
        return ModelUnavailableError(f"模型暂不可用：{detail}")
    return ModelRequestError(f"模型调用被拒绝：{detail}")
