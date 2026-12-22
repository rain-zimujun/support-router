"""
统一的 HiveMall Java 接口调用封装。

所有 Tool 都应该通过 call_api() 调用 Java 后端，而不是各自直连 httpx：
- 网络异常（超时/连不上/其它 HTTPError）统一转成中文提示，不让异常炸穿整个 Agent 回合
- 统一校验业务层 resultCode，非 200 时区分"登录过期"和"其它失败"
- 对响应体做防御性取值，不假设 data/list 一定存在
"""

import os

import httpx


def _base_url() -> str:
    return os.getenv("HIVEMALL_BASE_URL", "http://localhost:28019").rstrip("/")


# HiveMall 后端里表示 token 失效/未登录的 resultCode（见 ServiceResultEnum）
_TOKEN_EXPIRED_CODES = {401, 416, 419}


class ApiCallError(Exception):
    """携带用户可读中文提示的调用失败异常。Tool 里 catch 住直接把 str(e) 返回给 LLM。"""


def call_api(method: str, path: str, token: str, **kwargs) -> dict:
    """
    调用 HiveMall Java 接口，成功时返回完整响应 JSON（resultCode == 200）。
    失败时抛出 ApiCallError，附带面向用户的中文错误信息。
    """
    url = f"{_base_url()}{path}"
    headers = {"token": token, **kwargs.pop("headers", {})}
    kwargs.setdefault("timeout", 5)
    kwargs.setdefault("trust_env", False)
    kwargs.setdefault("follow_redirects", False)

    try:
        resp = httpx.request(method, url, headers=headers, **kwargs)
    except httpx.TimeoutException:
        raise ApiCallError("商城服务响应超时，请稍后再试")
    except httpx.ConnectError:
        raise ApiCallError("商城服务暂时无法访问，请稍后再试")
    except httpx.HTTPError as e:
        raise ApiCallError(f"请求商城服务失败：{e}")

    try:
        result = resp.json()
    except ValueError:
        raise ApiCallError("商城服务返回了无法解析的数据，请稍后再试")

    if not isinstance(result, dict):
        raise ApiCallError("商城服务返回了无法解析的数据，请稍后再试")

    result_code = result.get("resultCode")
    if result_code == 200:
        return result
    if result_code in _TOKEN_EXPIRED_CODES:
        raise ApiCallError("登录已过期，请重新登录后再试")
    raise ApiCallError(f"操作失败：{result.get('message', '未知错误')}")
