"""Mock 模型后端：无 llama.cpp 时用于端到端联调。

模拟 OpenAI 兼容 /v1/models 与 /v1/chat/completions（含流式、工具调用、推理字段）。
仅用于开发验证，不作为产品能力。
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..config import DOCS_DIR

router = APIRouter()

# 模拟「真实 tokenizer 比 cl100k 估算多算 15%」（中文场景常见偏差），
# 用于让 usage 反馈校准链路在 Mock 模式下也可端到端验证。
MOCK_TOKEN_BIAS = 1.15


def _mock_prompt_tokens(messages: list[dict], tools: list[dict] | None) -> int:
    """按请求消息动态估算 prompt_tokens，模拟真实模型 usage。"""
    from ..context.budget import count_message_tokens, count_tools_tokens

    total = sum(count_message_tokens(m) for m in messages)
    total += count_tools_tokens(tools)
    return int(total * MOCK_TOKEN_BIAS)

MOCK_MODEL = "mock-4b-small"
MOCK_TOOLS: list[str] = []


def _available_doc_id() -> str:
    """从已解析的 IR 文件中挑一个真实 doc_id，供 Mock 工具调用使用。"""
    for p in DOCS_DIR.glob("doc_*.ir.json"):
        return p.name.replace(".ir.json", "")
    return "auto"


def _extract_keyword(text: str) -> str:
    """Mock 简化关键词提取：去掉问句套话，取最长中文词块。"""
    import re
    cleaned = re.sub(r"(总结|分析|说明|介绍|请问|帮我|这个|文档中|关于|的内容|规则|是什么|如何)", "", text)
    words = re.findall(r"[\u4e00-\u9fff]{2,}", cleaned)
    return max(words, key=len) if words else text[:10]


@router.get("/v1/models")
async def models():
    return {
        "object": "list",
        "data": [{
            "id": MOCK_MODEL,
            "object": "model",
            "capabilities": ["tool_call"],
            "context_window": 32768,
            "owned_by": "mock",
        }],
    }


def _decide(messages: list[dict], tools: list[dict] | None) -> dict[str, Any]:
    """根据最后一个用户消息和可用工具，决定回复或工具调用。"""
    global MOCK_TOOLS
    last = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            last = str(m.get("content", ""))
            break

    tool_names = [t["function"]["name"] for t in (tools or [])]
    MOCK_TOOLS = tool_names

    # 模拟推理字段（仅当未关闭时）
    out: dict[str, Any] = {"reasoning_content": "", "content": "", "tool_calls": None}

    # 用户提到文档/文件时触发 doc_search
    if "doc_search" in tool_names and any(k in last for k in ("文档", "PDF", "Word", "PPT", "Excel", "文件", "总结", "分析")):
        doc_ids = [m for m in messages if m.get("role") == "tool" and m.get("name") == "doc_search"]
        if not doc_ids:
            out["content"] = "我来检索相关文档内容。"
            out["tool_calls"] = [{
                "id": "call_" + uuid.uuid4().hex[:8],
                "type": "function",
                "function": {
                    "name": "doc_search",
                    "arguments": json.dumps({"doc_id": _available_doc_id(), "keyword": _extract_keyword(last), "top_k": 3}, ensure_ascii=False),
                },
            }]
            return out
        out["content"] = "根据文档内容，为您总结如下：\n\n" + doc_ids[-1].get("content", "")[:800] + "\n\n[引用块见上方]"
        return out

    # 用户要求读文件/列文件
    if "glob" in tool_names and any(k in last for k in ("列出", "文件列表", "有哪些文件")):
        out["content"] = "我先查看工作区有哪些文件。"
        out["tool_calls"] = [{
            "id": "call_" + uuid.uuid4().hex[:8],
            "type": "function",
            "function": {"name": "glob", "arguments": "{\"pattern\":\"*\"}"},
        }]
        return out

    out["content"] = (
        f"这是本地 Mock 模型的回复（用于 P0 联调）。\n\n"
        f"你的问题是：{last}\n\n"
        "引擎链路已打通：模型适配 → 上下文守护 → Agent Loop → 工具/SSE 流式。"
    )
    # 若请求带了 enable_thinking=false，模拟推理为空；否则给一段推理
    return out


@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    messages = body.get("messages", [])
    tools = body.get("tools")
    stream = body.get("stream", False)
    result = _decide(messages, tools)

    # 模拟：若关闭推理则 reasoning_content 为空
    kwargs = body.get("chat_template_kwargs", {})
    if kwargs.get("enable_thinking") is False or body.get("reasoning_effort") == "none":
        result["reasoning_content"] = ""
    elif not result["reasoning_content"] and not result["tool_calls"]:
        result["reasoning_content"] = "（Mock 推理：判断是否需要调用工具，此处直接回答。）"

    message = {
        "role": "assistant",
        "content": result["content"],
    }
    if result["reasoning_content"]:
        message["reasoning_content"] = result["reasoning_content"]
    if result["tool_calls"]:
        message["tool_calls"] = result["tool_calls"]

    if not stream:
        return {
            "id": "chatcmpl-" + uuid.uuid4().hex[:8],
            "object": "chat.completion",
            "model": body.get("model", MOCK_MODEL),
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": _mock_prompt_tokens(messages, tools),
                "completion_tokens": 80,
                "total_tokens": _mock_prompt_tokens(messages, tools) + 80,
            },
        }

    async def generate():
        def sse(obj):
            return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

        # 先推理片段（若开启）
        if result["reasoning_content"]:
            for i in range(0, len(result["reasoning_content"]), 20):
                yield sse({"choices": [{"delta": {"reasoning_content": result["reasoning_content"][i:i+20]}}]})
                time.sleep(0.01)
        # 再正文片段
        for i in range(0, len(result["content"]), 12):
            yield sse({"choices": [{"delta": {"content": result["content"][i:i+12]}}]})
            time.sleep(0.01)
        if result["tool_calls"]:
            yield sse({"choices": [{"delta": {"tool_calls": result["tool_calls"]}}]})
        yield sse({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        yield "data: [DONE]\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")
