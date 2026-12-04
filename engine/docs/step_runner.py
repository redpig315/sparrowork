"""超限文档：分步自动执行编排。

需求 R7 / P1 收尾①：文档 token 超过小模型可用预算时，不能整篇塞进上下文，
自动生成分步计划（按预算切块）→ 逐块提取要点 → 汇总回答，全程通过 SSE 上报进度。

设计：
- 只处理「单个超限文档」的主场景；多个文档时取第一个超限的，其余仍走常规检索。
- 每一步的输入都按 token 预算裁剪，绝不撑爆上下文。
- 不暴露工具，避免小模型在分步阶段被 glob/bash 带偏。
- 产出与 AgentEvent.to_sse() 同结构的 dict 事件，chat 接口可直接 pack。

@author SparrowWork Contributors
"""
from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator

from ..context.manager import ReasoningMode, count_tokens
from ..docs.ir import DocumentIR
from ..runtime import RunContext, await_cancellable
from ..store import db


def _clip(text: str, max_tokens: int) -> str:
    """按启发式 token 预算裁剪文本，留一点余量给 prompt 模板本身。"""
    if max_tokens <= 0:
        return text[:2000]
    # 中文≈1.5 token/字、英文≈0.28 token/字符，保守按 1.6 计
    limit = max(200, int(max_tokens * 0.62))
    if count_tokens(text) <= limit:
        return text
    # 先按字符粗切，再逐步收敛到 token 预算内
    approx = max(200, int(limit * 1.1))
    out = text[:approx]
    while count_tokens(out) > limit and len(out) > 200:
        out = out[: int(len(out) * 0.8)]
    return out


def _chunk_text(ir: DocumentIR, block_ids: list[str], max_tokens: int) -> str:
    parts = []
    for b in ir.get_blocks(block_ids):
        title = (b.title or "").strip()
        body = (b.content or "").strip()
        if not body:
            continue
        parts.append(f"[{b.id}] {title}\n{body}" if title else f"[{b.id}] {body}")
    return _clip("\n\n".join(parts), max_tokens)


def _fallback_extract(text: str, max_len: int = 220) -> str:
    """模型摘要失败时的降级：抽取有信息量的行，避免把整块原文塞进汇总。"""
    lines = [ln.strip() for ln in text.splitlines() if len(ln.strip()) > 8]
    picked = [ln for ln in lines if any(ch.isdigit() for ch in ln) or any(k in ln for k in ("结论", "总结", "要求", "合计", "总计"))]
    out = "；".join((picked or lines)[:6])
    return out[:max_len]


async def run_document_steps(
    *,
    question: str,
    doc_id: str,
    ir: DocumentIR,
    adapter: Any,
    budget: int,
    max_steps: int = 8,
    resume: bool = True,
    run_context: RunContext | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """执行分步编排，产出 SSE 事件 dict。

    budget 为「单步可用的输入 token 预算」（通常取 small_model_budget 的一部分）。
    """
    preflight = ir.preflight(budget)
    plan = ir.chunk_plan(budget)
    if not plan:
        return
    total = len(plan)
    if total > max_steps:
        # 步数过多时合并相邻块，避免请求次数失控
        merged: list[dict[str, Any]] = []
        group_size = (total + max_steps - 1) // max_steps
        for i in range(0, total, group_size):
            group = plan[i: i + group_size]
            ids: list[str] = []
            for g in group:
                ids.extend(g["block_ids"])
            merged.append({
                "index": len(merged) + 1,
                "block_ids": ids,
                "tokens": sum(g["tokens"] for g in group),
                "preview": group[0]["preview"],
            })
        plan = merged
        total = len(plan)

    yield {
        "event": "notice",
        "text": f"文档约 {preflight['total_tokens']} token，超过可用 {budget}，自动分 {total} 步处理并汇总",
    }

    # 断点续处理（§8）：每步结果落 SQLite，中断后重入时跳过已完成步骤
    done: dict[str, str] = {}
    if resume:
        saved = db.get_step_state(doc_id, question)
        if saved and isinstance(saved.get("summaries"), dict):
            done = {str(k): str(v) for k, v in saved["summaries"].items()}
            if done:
                yield {"event": "notice",
                       "text": f"检测到上次未完成的分步任务，已恢复 {len(done)} 步结果，继续执行剩余步骤"}

    # 每步可用预算再留一半给系统提示与输出，防止单次请求超限
    per_step_budget = max(1200, int(budget * 0.55))
    summaries: list[str] = []

    for chunk in plan:
        if run_context and run_context.is_cancelled:
            yield {"event": "error", "text": "生成已取消", "code": "run_cancelled"}
            return
        idx, n = chunk["index"], total
        yield {
            "event": "step_start",
            "index": idx, "total": n,
            "tokens": chunk["tokens"],
            "preview": str(chunk["preview"])[:80],
        }
        if str(idx) in done:
            summary = done[str(idx)]
            summaries.append(f"[步骤{idx}] {summary}")
            yield {"event": "step_end", "index": idx, "summary": summary[:400], "resumed": True}
            continue
        body = _chunk_text(ir, chunk["block_ids"], per_step_budget)
        prompt = (
            f"用户问题：{question}\n\n"
            f"以下是大文档第 {idx}/{n} 部分（非全文）。请只提取与用户问题相关的要点：\n"
            f"---\n{body}\n---\n"
            "要求：中文要点列表；保留关键数字、文件名、结论与 [块ID] 引用；"
            "不要编造文档里没有的内容；不要回答用户问题；不超过 180 字。"
        )
        summary = ""
        try:
            call = adapter.chat(
                [
                    {"role": "system", "content": "你是长文档分步阅读器，负责把文档片段压缩成与问题相关的要点。"},
                    {"role": "user", "content": prompt},
                ],
                reasoning=ReasoningMode.OFF,
                max_tokens=320,
            )
            if run_context:
                r = await asyncio.wait_for(
                    await_cancellable(call, run_context), timeout=run_context.model_timeout,
                )
            else:
                r = await call
            summary = (r.content or "").strip()
        except asyncio.CancelledError:
            if run_context and run_context.is_cancelled:
                yield {"event": "error", "text": "生成已取消", "code": "run_cancelled"}
                return
            raise
        except Exception as e:
            yield {"event": "notice", "text": f"第 {idx}/{n} 步摘要失败（{e.__class__.__name__}），改用本地抽取"}
        if not summary:
            summary = _fallback_extract(body)
        summaries.append(f"[步骤{idx}] {summary}")
        done[str(idx)] = summary
        if resume:
            db.save_step_state(doc_id, question, {"summaries": done, "total": total})
        yield {"event": "step_end", "index": idx, "summary": summary[:400]}

    joined = _clip("\n\n".join(summaries), per_step_budget)
    final_prompt = (
        f"用户问题：{question}\n\n"
        f"以下是按 {total} 步从长文档提取的要点（每步带 [步骤N] 标记）：\n"
        f"---\n{joined}\n---\n"
        "要求：基于这些要点给出完整、结构化的中文回答；保留 [步骤N] 引用标注来源；"
        "若要点不足以回答，明确说明缺什么，不要编造。"
    )
    answer = ""
    try:
        call = adapter.chat(
            [
                {"role": "system", "content": "你是文档问答助手，基于分步要点汇总回答，回答需可追溯到 [步骤N]。"},
                {"role": "user", "content": final_prompt},
            ],
            reasoning=ReasoningMode.OFF,
            max_tokens=1200,
        )
        if run_context:
            r = await asyncio.wait_for(
                await_cancellable(call, run_context), timeout=run_context.model_timeout,
            )
        else:
            r = await call
        answer = (r.content or "").strip()
    except asyncio.CancelledError:
        if run_context and run_context.is_cancelled:
            yield {"event": "error", "text": "生成已取消", "code": "run_cancelled"}
            return
        raise
    except Exception as e:
        answer = f"分步处理完成，但最终汇总调用失败：{e}\n\n已提取要点：\n{joined}"

    # 分片 yield，让前端保持流式观感
    for i in range(0, len(answer), 80):
        yield {"event": "token", "text": answer[i: i + 80]}
    if resume:
        db.clear_step_state(doc_id, question)  # 全部完成后清除断点
    yield {"event": "done", "content": answer, "steps": total, "doc_id": doc_id}
