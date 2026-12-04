"""推理开关启动自检（§3.2 / §8）：确认「关闭推理」是真的生效，而不是以为关了。

做法：temperature=0 跑同一短 prompt 两次（reasoning=off / on），对比
completion_tokens 与是否返回 reasoning 字段。小模型若 off 仍吐 trace，
completion_tokens 会显著高于 on 或返回 reasoning_content，据此判为未生效。

@author SparrowWork Contributors
"""
from __future__ import annotations

from typing import Any

from .context.manager import ReasoningMode

_PROMPT = "用一句话回答：1+1 等于几？只给出结论，不要解释。"


async def run_selfcheck(adapter: Any, profile: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "effective": False, "message": "", "off": {}, "on": {}}
    for mode, key in ((ReasoningMode.OFF, "off"), (ReasoningMode.ON, "on")):
        try:
            r = await adapter.chat(
                [{"role": "system", "content": "你是简洁的计算助手，只回答结论。"},
                 {"role": "user", "content": _PROMPT}],
                reasoning=mode, max_tokens=64,
            )
            usage = r.usage or {}
            out[key] = {
                "ok": True,
                "content": (r.content or "")[:200],
                "has_reasoning": bool(getattr(r, "reasoning", "")),
                "reasoning_preview": (getattr(r, "reasoning", "") or "")[:120],
                "completion_tokens": int(usage.get("completion_tokens") or 0),
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            }
        except Exception as e:
            out[key] = {"ok": False, "error": str(e)[:300]}
    off, on = out["off"], out["on"]
    out["ok"] = bool(off.get("ok"))
    if not out["ok"]:
        out["message"] = f"自检失败（关闭推理调用报错）：{off.get('error', '')}"
        return out

    has_trace = bool(off.get("has_reasoning"))
    off_tok = int(off.get("completion_tokens") or 0)
    on_tok = int(on.get("completion_tokens") or 0) if on.get("ok") else 0
    # 关闭后不应有 trace；且不应比开启推理消耗更多输出 token
    inflated = bool(on_tok and off_tok > on_tok * 2 + 32)
    out["effective"] = not has_trace and not inflated
    if out["effective"]:
        out["message"] = f"实测已关闭：未返回 reasoning 字段，输出 {off_tok} token" + (
            f"（开启时为 {on_tok} token）" if on_tok else "")
    else:
        why = []
        if has_trace:
            why.append("关闭状态下仍返回 reasoning 内容")
        if inflated:
            why.append(f"关闭后输出 {off_tok} token 明显高于开启时 {on_tok} token")
        out["message"] = "未生效：" + "；".join(why) + "。请检查 llama.cpp 启动参数与 chat template。"
    out["family"] = getattr(profile, "reasoning_family", "") if profile else ""
    return out
