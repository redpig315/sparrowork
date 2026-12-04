"""角色化子代理并行（R10 / P3）：文档解析 / 代码分析 / 规划 / 审查。

每个子代理限定角色提示与工具集建议，通过 asyncio.gather 并发调用同一个模型端点，
再由一次汇总调用合并结论。用小信号标（Semaphore）限制并发，避免打爆本地 llama.cpp。

@author SparrowWork Contributors
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from .context.manager import ChatMessage, ReasoningMode
from .runtime import RunContext

ROLES: dict[str, dict[str, str]] = {
    "doc": {
        "name": "文档解析",
        "prompt": "你是文档解析子代理。只关注：涉及哪些文件/文档、需要抽取哪些信息、有哪些术语与数据口径。输出 3~5 条要点。",
        "tools": "read / doc_search / glob",
    },
    "code": {
        "name": "代码分析",
        "prompt": "你是代码分析子代理。只关注：实现路径、需要改动的函数/类、潜在技术风险与依赖。输出 3~5 条要点。",
        "tools": "read / grep / glob",
    },
    "plan": {
        "name": "规划",
        "prompt": "你是规划子代理。把目标拆成 2~5 个有序步骤，标注每步风险（low/medium/high）。只输出步骤列表。",
        "tools": "list_dir / read",
    },
    "review": {
        "name": "审查",
        "prompt": "你是审查子代理。只关注：边界情况、数据一致性、安全与权限风险、验收标准。输出 3~5 条要点。",
        "tools": "read / grep",
    },
}

_SUMMARY_SYSTEM = "你是主代理，负责把多个子代理的结论合并成一份简洁的中文结论，保留分歧与风险，不要编造。"
_READONLY_TOOLS = ["system_info", "list_dir", "read", "glob", "grep", "doc_search"]


async def run_agents(goal: str, roles: list[str], adapter: Any,
                     max_concurrency: int = 3, loop: Any = None) -> dict[str, Any]:
    selected = [r for r in roles if r in ROLES] or ["doc", "code", "review"]
    sem = asyncio.Semaphore(max(1, min(8, max_concurrency)))

    async def one(role: str) -> dict[str, Any]:
        spec = ROLES[role]
        t0 = time.monotonic()
        async with sem:
            tool_calls: list[Any] = []
            started_tools: set[str] = set()
            try:
                if loop is None:
                    r = await adapter.chat(
                        [{"role": "system", "content": spec["prompt"]},
                         {"role": "user", "content": f"总目标：{goal}\n\n请从「{spec['name']}」视角给出结论。"}],
                        reasoning=ReasoningMode.OFF, max_tokens=420,
                    )
                    content, usage = (r.content or "").strip(), r.usage or {}
                else:
                    # 真正通过 AgentLoop 探索：工具名白名单是硬边界，写工具与 Shell 不暴露。
                    ctx = RunContext.create(
                        loop.guard, model_timeout=float(getattr(adapter, "timeout", 120)) + 5,
                    )
                    content, usage = "", {}
                    async for ev in loop.run(
                        user_input=f"总目标：{goal}\n\n请从「{spec['name']}」视角分析，必要时使用只读工具核对事实。",
                        history=[ChatMessage(role="system", content=spec["prompt"])],
                        tools=_READONLY_TOOLS,
                        reasoning=ReasoningMode.OFF,
                        run_context=ctx,
                        single_tool_fallback=False,
                    ):
                        if ev.type == "done":
                            content = str(ev.data.get("content") or content)
                            usage = ev.data.get("usage") or usage
                        elif ev.type == "error":
                            raise RuntimeError(str(ev.data.get("text") or "子代理执行失败"))
                        elif ev.type == "tool_start":
                            started_tools.add(str(ev.data.get("name") or ""))
                        elif ev.type == "tool_end":
                            name = str(ev.data.get("name") or "")
                            if name in started_tools:
                                tool_calls.append(name)
                                started_tools.discard(name)
                return {
                    "role": role, "name": spec["name"], "ok": True,
                    "content": content, "usage": usage, "tools_used": tool_calls,
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                }
            except Exception as e:
                return {"role": role, "name": spec["name"], "ok": False,
                        "error": str(e)[:300],
                        "duration_ms": int((time.monotonic() - t0) * 1000)}

    raw = await asyncio.gather(*(one(r) for r in selected))
    results = [x for x in raw if isinstance(x, dict)]
    ok_count = sum(1 for x in results if x.get("ok"))

    summary = ""
    if ok_count:
        joined = "\n\n".join(f"【{x['name']}】\n{x.get('content', '')}" for x in results if x.get("ok"))
        try:
            r = await adapter.chat(
                [{"role": "system", "content": _SUMMARY_SYSTEM},
                 {"role": "user", "content": f"总目标：{goal}\n\n子代理结论：\n{joined[:6000]}"}],
                reasoning=ReasoningMode.OFF, max_tokens=600,
            )
            summary = (r.content or "").strip()
        except Exception as e:
            summary = f"汇总调用失败（{e}），以下为各子代理原始结论：\n\n{joined}"
    return {
        "ok": ok_count > 0,
        "goal": goal,
        "roles": selected,
        "concurrency": max(1, min(8, max_concurrency)),
        "ok_count": ok_count,
        "results": results,
        "summary": summary,
    }
