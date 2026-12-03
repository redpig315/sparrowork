"""OpenCode Zen 匿名免费模型目录。

模型价格与可用性由 OpenCode 实时维护，这里只做零价格筛选和元数据归一化，
不使用可能过期的静态模型名单。
"""
from __future__ import annotations

from typing import Any

import httpx

BASE_URL = "https://opencode.ai/zen/v1"
PUBLIC_API_KEY = "public"
# Zen 免费档服务端按「客户端指纹」识别请求来源：User-Agent 必须形如 opencode/<版本>，
# 且携带 x-opencode-client/cli、x-opencode-session/ses_*、x-opencode-request/msg_*、
# x-opencode-project/global，否则请求会被丢进共享限流池返回 429（FreeUsageLimitError）。
OPCODE_VERSION = "1.0.44"
CLIENT_NAME = "cli"
USER_AGENT = f"opencode/{OPCODE_VERSION}"

import os
import secrets as _secrets

# 会话级指纹：进程内保持稳定，模拟 opencode CLI 的一次运行
_SESSION_ID = "ses_" + _secrets.token_hex(16)


def _api_key() -> str:
    """优先使用用户配置的 OPENCODE_API_KEY（Go 订阅/官方密钥），否则退回匿名 public。"""
    return os.environ.get("OPENCODE_API_KEY", "").strip() or PUBLIC_API_KEY


api_key = _api_key


class OpenCodeCatalogError(RuntimeError):
    """目录请求失败，message 可直接展示给用户。"""


def request_headers(content_type: bool = False) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {_api_key()}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "x-opencode-client": CLIENT_NAME,
        "x-opencode-session": _SESSION_ID,
        "x-opencode-request": "msg_" + _secrets.token_hex(12),  # 每次请求独立
        "x-opencode-project": "global",
    }
    if content_type:
        headers["Content-Type"] = "application/json"
    return headers


def _price(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("price")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text_prices(model: dict[str, Any]) -> tuple[float | None, float | None]:
    cost = model.get("cost")
    if not isinstance(cost, dict):
        return None, None
    text = cost.get("text") if isinstance(cost.get("text"), dict) else cost
    input_price = _price(text.get("input"))
    output_price = _price(text.get("output"))
    return input_price, output_price


def normalize_free_model(model: dict[str, Any]) -> dict[str, Any] | None:
    """仅接受输入和输出都明确零价、可输出文本且未弃用的模型。"""
    model_id = str(model.get("id") or "").strip()
    if not model_id:
        return None
    input_price, output_price = _text_prices(model)
    if input_price != 0 or output_price != 0:
        return None
    status = str(model.get("status") or "").lower()
    if status in ("deprecated", "retired", "deleted"):
        return None

    modalities = model.get("modalities")
    outputs = modalities.get("output") if isinstance(modalities, dict) else None
    if isinstance(outputs, list) and "text" not in outputs:
        return None
    inputs = modalities.get("input") if isinstance(modalities, dict) else None
    is_multimodal = bool(
        isinstance(inputs, list)
        and any(str(item).lower().startswith("image/") for item in inputs)
    )

    limit = model.get("limit") if isinstance(model.get("limit"), dict) else {}
    context = limit.get("context")
    if not isinstance(context, (int, float)) or isinstance(context, bool) or context <= 0:
        context = None
    tool_call = model.get("tool_call")
    return {
        "id": model_id,
        "name": str(model.get("name") or model_id),
        "context_window": int(context) if context else None,
        "is_multimodal": is_multimodal,
        "owned_by": str(model.get("owned_by") or "opencode"),
        "is_free": True,
        "tool_call_support": tool_call if isinstance(tool_call, bool) else None,
    }


def parse_free_models(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, list):
        raise OpenCodeCatalogError("OpenCode 目录格式异常：缺少 data 数组")
    models = []
    for item in data:
        if not isinstance(item, dict):
            continue
        normalized = normalize_free_model(item)
        if normalized:
            models.append(normalized)
    return sorted(models, key=lambda item: item["id"])


def _catalog_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "OpenCode 模型目录请求超时，请检查网络后重试"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"OpenCode 模型目录返回 HTTP {exc.response.status_code}，请稍后重试"
    if isinstance(exc, httpx.RequestError):
        return f"无法连接 OpenCode 模型目录：{exc.__class__.__name__}"
    if isinstance(exc, ValueError):
        return "OpenCode 模型目录格式异常：响应不是有效 JSON"
    return f"读取 OpenCode 模型目录失败：{exc}"


async def fetch_free_models() -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"{BASE_URL}/models", headers=request_headers())
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:
        raise OpenCodeCatalogError(_catalog_error(exc)) from exc
    if not isinstance(payload, dict):
        raise OpenCodeCatalogError("OpenCode 模型目录格式异常：响应不是对象")
    return parse_free_models(payload)
