"""模型适配层：OpenAI 兼容协议 + llama.cpp 优先 + 能力画像 + 推理控制。

llama.cpp 推理控制要点（已调研 2026-10 版本）：
- --reasoning-budget 0：立即结束推理
- chat_template_kwargs: {"enable_thinking": false}
- reasoning_effort: none（请求体级）
- 响应中 reasoning_content 与 content 分离

@author SparrowWork Contributors
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable

import httpx

from ..context.manager import (
    ContextMode,
    ModelProfile,
    ReasoningMode,
    count_tokens,
)
from . import opencode


@dataclass
class ChatResult:
    content: str
    reasoning: str = ""
    tool_calls: list[dict] | None = None
    usage: dict[str, Any] | None = None
    raw: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "reasoning": self.reasoning,
            "tool_calls": self.tool_calls,
            "usage": self.usage,
        }


class ModelAdapter:
    """统一模型客户端。所有推理控制在此收口，业务层不感知底层运行时。"""

    def __init__(self, config: dict[str, Any]):
        self.cfg = config
        self.base_url = config["base_url"].rstrip("/")
        self.api_key = config.get("api_key", "local")
        self.model_id = config["model_id"]
        self.provider = config.get("provider", "llamacpp")
        # request_timeout 只作为「读超时」：流式响应按 chunk 计时、非流式按整个响应体计时。
        # 本地小模型（如 llama.cpp 8 t/s）生成长回复可达数分钟，统一 120s 会把正常生成掐断，
        # 服务端日志表现为 "http client error: Connection handling canceled"。
        self.timeout = float(config.get("request_timeout", 600))
        # 细化超时：连接 15s / 写 60s / 读用 request_timeout / 连接池 15s
        self.http_timeout = httpx.Timeout(
            connect=15.0, read=self.timeout, write=60.0, pool=15.0)
        self.context_window = int(config.get("context_window", 32768))
        self.large_threshold = int(config.get("large_model_threshold", 65536))
        self.small_budget = int(config.get("small_model_budget", 16000))
        self.reasoning_setting = config.get("reasoning", "off")
        self.context_mode_setting = config.get("context_mode", "auto")
        self.profile: ModelProfile | None = None
        self.mode = ContextMode.SMALL
        # 连接状态：所有探测错误都留在这里，任何入口都能拿到明确原因，不再静默吞掉。
        self.connected = False
        self.last_error: str | None = None

    # ---------- 连接状态 ----------
    @staticmethod
    def is_masked_key(key: str) -> bool:
        """API Key 是否脱敏占位符（含 ***）。占位符绝不能写进配置/发往服务端。"""
        return "***" in str(key or "")

    @staticmethod
    def _error_text(e: Exception) -> str:
        """把 httpx 异常压成一行可读中文提示。"""
        if isinstance(e, httpx.HTTPStatusError):
            status = e.response.status_code
            body = e.response.text[:200].replace("\n", " ").strip()
            if status in (401, 403):
                return f"HTTP {status}：{ModelAdapter._describe_api_error(e.response)}"
            if status == 404:
                return f"HTTP 404：模型或端点不存在（{body}）"
            if status == 429:
                return f"HTTP 429：{ModelAdapter._describe_api_error(e.response)}"
            return f"HTTP {status}：{body}"
        if isinstance(e, httpx.TimeoutException):
            return f"连接超时（{e.__class__.__name__}），请检查端点或增大请求超时"
        if isinstance(e, httpx.ConnectError):
            return f"无法连接端点：{e}"
        return f"{e.__class__.__name__}: {e}"

    def connection_status(self) -> dict[str, Any]:
        """当前适配器连接状态，供配置接口 / 状态栏 / 前端提示消费。"""
        if not self.connected and not self.last_error:
            self.last_error = "尚未完成连接探测"
        return {
            "ok": bool(self.connected and not self.last_error),
            "error": self.last_error,
            "base_url": self.base_url,
            "model_id": self.model_id,
        }

    def _request_headers(self, content_type: bool = False) -> dict[str, str]:
        if self.provider == "opencode":
            return opencode.request_headers(content_type)
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if content_type:
            headers["Content-Type"] = "application/json"
        return headers

    # ---------- 能力画像 ----------
    async def probe(self, http_client: httpx.AsyncClient | None = None) -> ModelProfile:
        """探测模型能力：上下文、多模态、工具调用、推理家族。"""
        vision = False
        tool_support = "unknown"
        model_meta: dict | None = None
        family = self._detect_family(self.model_id)
        self.connected = False
        self.last_error = None

        if self.is_masked_key(self.api_key):
            self.last_error = "API Key 是脱敏占位符（***），请填入真实密钥后再连接"
            self.profile = ModelProfile(
                model_id=self.model_id, context_window=self.context_window,
                tool_call_support="unknown", reasoning_family=family,
                provider=self.provider, is_local=self.provider in ("llamacpp", "ollama"),
            )
            self.mode = self.profile.decide_mode(self.large_threshold, self.context_mode_setting)
            return self.profile

        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=self.http_timeout)
        try:
            # /v1/models 元数据 + 端点可达性
            try:
                resp = await client.get(
                    f"{self.base_url}/models",
                    headers=self._request_headers(),
                )
                resp.raise_for_status()
                self.connected = True
                data = resp.json()
                model_meta = self._find_model(data, self.model_id)
                if model_meta:
                    vision = self._meta_has_vision(model_meta)
                    if cw := self._meta_context_window(model_meta):
                        self.context_window = cw
                else:
                    self.last_error = (
                        f"端点可用，但未找到模型「{self.model_id}」；"
                        f"可用模型：{', '.join(str(m.get('id')) for m in data.get('data', [])[:6]) or '无'}"
                    )
            except Exception as e:
                self.last_error = f"模型端点不可达：{self._error_text(e)}"

            # 匿名免费目录只用于确认端点与模型元数据，不额外消耗一次对话额度。
            # 工具能力未知时由 AgentLoop 走 JSON/ReAct 降级。
            if self.provider == "opencode":
                if isinstance(model_meta and model_meta.get("tool_call"), bool):
                    tool_support = "native" if model_meta["tool_call"] else "text_only"
                self.profile = ModelProfile(
                    model_id=self.model_id,
                    context_window=self.context_window,
                    is_multimodal=vision,
                    tool_call_support=tool_support,
                    reasoning_family=family,
                    provider=self.provider,
                    is_local=False,
                )
                self.mode = self.profile.decide_mode(self.large_threshold, self.context_mode_setting)
                return self.profile

            # 工具调用能力探测（发一次最小 tools 请求）
            try:
                payload = {
                    "model": self.model_id,
                    # 探测必须用明确要求调用工具的指令；「hi」这类问句模型不会主动调用，
                    # 会把支持原生 function calling 的模型误判成 text_only。
                    "messages": [{"role": "user", "content": "请调用 probe 工具来回答，不要直接回答。"}],
                    "tools": [{
                        "type": "function",
                        "function": {
                            "name": "probe",
                            "description": "probe tool support",
                            "parameters": {"type": "object", "properties": {}},
                        },
                    }],
                    "max_tokens": 16,
                    **self._reasoning_kwargs(ReasoningMode.OFF),
                }
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._request_headers(content_type=True),
                    json=payload,
                )
                if resp.status_code == 200:
                    msg = resp.json()["choices"][0]["message"]
                    if msg.get("tool_calls"):
                        tool_support = "native"
                    else:
                        tool_support = "text_only"
                elif resp.status_code in (400, 422):
                    # 模型不支持 tools 时走 JSON/文本降级，不算连接错误；
                    # 但 400 也可能是模型 ID 错误，若 /models 未列出该模型则保留前一条错误。
                    tool_support = "json_mode"
                else:
                    resp.raise_for_status()
            except Exception as e:
                # 端点已连通但 chat 探测失败：认证/模型类错误必须上报，其余只记到 last_error 供排查。
                if not self.last_error:
                    self.last_error = f"模型对话探测失败：{self._error_text(e)}"
        finally:
            if own_client:
                await client.aclose()

        self.profile = ModelProfile(
            model_id=self.model_id,
            context_window=self.context_window,
            is_multimodal=vision,
            tool_call_support=tool_support,
            reasoning_family=family,
            provider=self.provider,
            is_local=self.provider in ("llamacpp", "ollama"),
        )
        self.mode = self.profile.decide_mode(self.large_threshold, self.context_mode_setting)
        return self.profile

    def set_mode(self, mode: str) -> None:
        if mode in (ContextMode.SMALL.value, ContextMode.LARGE.value):
            self.mode = ContextMode(mode)
        elif mode == "auto" and self.profile:
            self.mode = self.profile.decide_mode(self.large_threshold)

    def set_reasoning(self, mode: str) -> None:
        if mode in (ReasoningMode.AUTO.value, ReasoningMode.OFF.value, ReasoningMode.ON.value):
            self.reasoning_setting = mode

    # ---------- 推理控制 ----------
    def _reasoning_kwargs(self, mode: ReasoningMode | None = None) -> dict[str, Any]:
        """按运行时生成推理控制请求参数。"""
        effective = mode or ReasoningMode(self.reasoning_setting)
        # 大模型模式不注入推理控制
        if self.mode == ContextMode.LARGE:
            return {}

        if effective == ReasoningMode.ON:
            return {}  # 跟随模型默认

        # OFF / AUTO（小模型默认关）
        if self.provider == "ollama":
            return {"think": False}
        if self.provider in ("llamacpp", "openai_compatible"):
            return {
                "chat_template_kwargs": {"enable_thinking": False},
                "reasoning_effort": "none",
            }
        return {}

    # ---------- 对话 ----------
    def _build_payload(
        self, messages: list[dict], tools: list[dict] | None = None,
        stream: bool = False, reasoning: ReasoningMode | None = None,
        **kwargs,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": messages,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        payload.update(self._reasoning_kwargs(reasoning))
        payload.update(kwargs)
        return payload

    async def chat(
        self, messages: list[dict], tools: list[dict] | None = None,
        reasoning: ReasoningMode | None = None, **kwargs,
    ) -> ChatResult:
        payload = self._build_payload(messages, tools, False, reasoning, **kwargs)
        async with httpx.AsyncClient(timeout=self.http_timeout) as client:
            resp = None
            for attempt in (1, 2):
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._request_headers(content_type=True),
                    json=payload,
                )
                # 429（免费额度限流/暂不可用）自动退避重试一次，缓解偶发限流误报
                if resp.status_code == 429 and attempt == 1:
                    await asyncio.sleep(3.0)
                    continue
                break
            self._raise_with_detail(resp)
            data = resp.json()
        return self._parse_result(data)

    @staticmethod
    def _describe_api_error(resp: httpx.Response) -> str:
        try:
            payload = resp.json()
        except (ValueError, json.JSONDecodeError):
            payload = {}
        error = payload.get("error") if isinstance(payload, dict) else {}
        if not isinstance(error, dict):
            error = {}
        error_type = str(error.get("type") or payload.get("type") or "")
        message = str(error.get("message") or "").strip()
        if error_type == "FreeUsageLimitError" or "Free usage limit reached" in message:
            return ("OpenCode 免费档现在会校验真实客户端身份（仅官方 opencode 客户端可匿名使用），"
                    "第三方应用无法匿名调用；可在模型设置填入 OpenCode API Key（Go 订阅）切换到 "
                    "zen 付费通道，或改用其他服务商（如 DeepSeek 官方 API）")
        if error_type == "RegionError" or "not available in your country" in message.lower():
            return "OpenCode 当前模型不在你所在地区开放"
        if error_type in ("FreeTierError", "AuthenticationError") or "only be used from within opencode" in message.lower():
            return "OpenCode 免费层当前仅允许官方客户端调用，无法从本应用接入"
        return message or f"服务端未返回错误详情（{error_type or resp.status_code}）"

    @staticmethod
    def _raise_with_detail(resp: httpx.Response) -> None:
        """4xx/5xx 时把服务端响应体带进异常，便于定位 422 等格式错误的具体原因。"""
        if resp.status_code < 400:
            return
        detail = ModelAdapter._describe_api_error(resp)[:500].replace("\n", " ").strip()
        raise RuntimeError(f"HTTP {resp.status_code}：{detail}")

    async def chat_streamed(
        self, messages: list[dict], tools: list[dict] | None = None,
        reasoning: ReasoningMode | None = None, on_delta: Callable[[dict], None] | None = None,
        **kwargs,
    ) -> ChatResult:
        """流式生成并聚合为 ChatResult；每个增量 chunk 通过 on_delta 实时回调。

        与 chat() 返回结构一致（content/reasoning/tool_calls），调用方可以无缝切换；
        tool_calls 的 OpenAI delta 分片在此聚合（name 首片整体到达、arguments 逐片拼接）。
        """
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        calls: dict[int, dict] = {}
        usage: dict[str, Any] | None = None
        async for chunk in self.chat_stream(messages, tools, reasoning, **kwargs):
            if on_delta:
                try:
                    on_delta(chunk)
                except Exception:
                    pass
            if chunk.get("content"):
                content_parts.append(chunk["content"])
            if chunk.get("reasoning"):
                reasoning_parts.append(chunk["reasoning"])
            if chunk.get("tool_calls"):
                for tc in chunk["tool_calls"]:
                    idx = int(tc.get("index") or 0)
                    slot = calls.setdefault(idx, {
                        "id": "", "type": "function",
                        "function": {"name": "", "arguments": ""},
                    })
                    if tc.get("id"):
                        slot["id"] = str(tc["id"])
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += str(fn["arguments"])
            if chunk.get("usage"):
                usage = chunk["usage"]
        tool_calls = [calls[i] for i in sorted(calls)] if calls else None
        return ChatResult(
            content="".join(content_parts).strip(),
            reasoning="".join(reasoning_parts),
            tool_calls=tool_calls,
            usage=usage,
            raw={"streamed": True},
        )

    async def chat_stream(
        self, messages: list[dict], tools: list[dict] | None = None,
        reasoning: ReasoningMode | None = None, **kwargs,
    ) -> AsyncIterator[dict[str, Any]]:
        """SSE 流式输出。每个 chunk 为 {"content":..., "reasoning":..., "tool_calls":...}。"""
        payload = self._build_payload(messages, tools, True, reasoning, **kwargs)
        async with httpx.AsyncClient(timeout=self.http_timeout) as client:
            for attempt in (1, 2):
                async with client.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    headers=self._request_headers(content_type=True),
                    json=payload,
                ) as resp:
                    # 429 自动退避重试一次（与 chat() 一致）
                    if resp.status_code == 429 and attempt == 1:
                        await resp.aread()
                        await asyncio.sleep(3.0)
                        continue
                    if resp.status_code >= 400:
                        await resp.aread()
                        self._raise_with_detail(resp)
                    async for line in resp.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        data_str = line[6:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        delta = chunk.get("choices", [{}])[0].get("delta", {})
                        out: dict[str, Any] = {}
                        if delta.get("content"):
                            out["content"] = delta["content"]
                        for rk in ("reasoning_content", "reasoning", "thinking"):
                            if delta.get(rk):
                                out["reasoning"] = str(delta[rk])
                                break
                        if delta.get("tool_calls"):
                            out["tool_calls"] = delta["tool_calls"]
                        if chunk.get("usage"):
                            out["usage"] = chunk["usage"]
                        if out:
                            yield out
                    break

    def _parse_result(self, data: dict) -> ChatResult:
        choice = data.get("choices", [{}])[0]
        msg = choice.get("message", {})
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(
                p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
            )
        reasoning = ""
        for rk in ("reasoning_content", "reasoning", "thinking"):
            if msg.get(rk):
                reasoning = str(msg[rk])
                break
        return ChatResult(
            content=str(content).strip(),
            reasoning=reasoning,
            tool_calls=msg.get("tool_calls"),
            usage=data.get("usage"),
            raw=data,
        )

    # ---------- 工具函数 ----------
    @staticmethod
    def _find_model(data: dict, model_id: str) -> dict | None:
        for m in data.get("data", []):
            if m.get("id") == model_id or m.get("id", "").startswith(model_id.split(":")[0]):
                return m
        return None

    @staticmethod
    def _meta_has_vision(meta: dict) -> bool:
        caps = meta.get("capabilities", [])
        if isinstance(caps, list) and any("vision" in str(c).lower() for c in caps):
            return True
        meta_text = json.dumps(meta, ensure_ascii=False).lower()
        return "vision" in meta_text or "image" in meta_text

    @staticmethod
    def _meta_context_window(meta: dict) -> int | None:
        limit = meta.get("limit") if isinstance(meta.get("limit"), dict) else {}
        context = limit.get("context")
        if isinstance(context, (int, float)) and not isinstance(context, bool) and context > 0:
            return int(context)
        for key in ("context_window", "context_length", "max_position_embeddings"):
            val = meta.get(key)
            if isinstance(val, (int, float)) and val > 0:
                return int(val)
        return None

    @staticmethod
    def _detect_family(model_id: str) -> str | None:
        mid = model_id.lower()
        if "qwen3" in mid or "qwen-3" in mid:
            return "qwen3"
        if "gemma" in mid and ("4" in mid or "-4" in mid):
            return "gemma4"
        if "deepseek" in mid and "r1" in mid:
            return "deepseek_r1"
        return None

    @staticmethod
    def parse_text_tool_call(text: str) -> dict | None:
        """L3 降级：从 ReAct 文本中解析工具调用。"""
        m = re.search(r"Action\s*:\s*(\w+)\s*[\r\n]+Action\s*Input\s*:\s*(\{.*?\})", text, re.S)
        if not m:
            m = re.search(r"<<tool_call>>\s*(\w+)\s*(.*?)\s*<</tool_call>>", text, re.S)
        if not m:
            return None
        name = m.group(1)
        try:
            args = json.loads(m.group(2))
        except json.JSONDecodeError:
            return None
        return {"name": name, "arguments": args}
