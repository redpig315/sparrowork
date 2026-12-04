"""Plan 模式（R9 / §3.6）：只读探索 → 计划/TODO/风险 → 三态审批 → Build 执行。

设计要点：
- 计划状态持久化在 SQLite，跨重启可恢复，并挂到任务（task_id）。
- 审批三态：approve（进入 Build）/ keep_planning（带反馈重新规划）/ refuse（终止）。
- Build 阶段按步骤逐步调用 AgentLoop，每步只暴露该步声明的工具集，
  实时透传工具/输出事件，步骤结束上报摘要；状态流转 awaiting_approval →
  approved → building → done / failed。
- 探索阶段只用只读工具（system_info / list_dir），不产生任何写操作。

@author SparrowWork Contributors
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, AsyncIterator

from . import config
from .context.manager import ChatMessage, ReasoningMode
from .runtime import RunContext
from .store import db

PLAN_SYSTEM = (
    "你在执行一份已经通过人工审查的计划。用户已批准该计划，请严格按当前步骤行动，"
    "不要擅自扩大范围；需要文件信息时调用工具，不要凭空编造路径或内容。"
)

GENERATE_SYSTEM = (
    "你是编码 Agent 的规划器。基于用户目标、任务需求与只读探索结果，"
    "为这个具体任务量身设计可执行的分步计划——步骤必须落到该任务的真实文件、模块与产出上，"
    "禁止「分析需求」「编写代码」这类放到任何任务都成立的空泛步骤。"
    "只输出一个 JSON 对象，不要输出解释文字，不要包裹 Markdown 代码块以外的内容。"
    "JSON 结构："
    '{"goal":"...","steps":[{"id":1,"title":"简短标题","action":"具体要做什么（一句话指令，写明对象文件/函数/产出）",'
    '"tools":["read|glob|grep|list_dir|bash|write|edit|doc_search"],"risk":"low|medium|high"}],'
    '"risks":["风险点"],"files":["可能涉及的文件或目录"]}'
    "要求：步骤 2~6 步；action 是可直接交给执行 Agent 的指令；"
    "只读探索类步骤只用低风险工具；写操作单独成步并标 high；"
    "不要包含无法执行或与工作区无关的步骤。"
)


def _extract_json(text: str) -> dict:
    """从模型输出中容错提取 JSON（容忍 ```json 围栏、前后解释文字）。"""
    if not text:
        return {}
    s = text.strip()
    if "```" in s:
        parts = s.split("```")
        for p in parts:
            p = p.strip()
            if p.startswith("json"):
                p = p[4:].strip()
            if p.startswith("{"):
                s = p
                break
    start, end = s.find("{"), s.rfind("}")
    if start >= 0 and end > start:
        s = s[start:end + 1]
    try:
        d = json.loads(s)
        return d if isinstance(d, dict) else {}
    except json.JSONDecodeError:
        return {}


def _normalize_plan(goal: str, raw: dict, explore: str) -> dict:
    steps = []
    for i, st in enumerate(raw.get("steps") or [], 1):
        if not isinstance(st, dict):
            continue
        tools = [t for t in (st.get("tools") or []) if isinstance(t, str)]
        steps.append({
            "id": i,
            "title": str(st.get("title") or f"步骤 {i}")[:60],
            "action": str(st.get("action") or st.get("title") or "")[:400],
            "tools": tools[:8],
            "risk": str(st.get("risk") or "low"),
            "status": "pending",
        })
    if not steps:
        steps = [{
            "id": 1, "title": "探索与分析", "action": goal,
            "tools": ["list_dir", "read", "grep"], "risk": "low", "status": "pending",
        }]
    return {
        "goal": str(raw.get("goal") or goal),
        "steps": steps,
        "risks": [str(x)[:160] for x in (raw.get("risks") or [])][:8],
        "files": [str(x)[:160] for x in (raw.get("files") or [])][:12],
        "explore": explore[:2000],
    }


def _plan_text(plan: dict) -> str:
    lines = [f"目标：{plan.get('goal', '')}", "", "步骤："]
    for s in plan["steps"]:
        lines.append(f"  {s['id']}. [{s['risk']}] {s['title']} — {s['action']}")
    if plan.get("risks"):
        lines += ["", "风险点："] + [f"  - {r}" for r in plan["risks"]]
    if plan.get("files"):
        lines += ["", "涉及文件："] + [f"  - {f}" for f in plan["files"]]
    return "\n".join(lines)


def _readonly_explore() -> str:
    """只读探索：系统环境 + 工作区顶层目录，绝不写文件。"""
    from .agent.tools import execute_tool
    parts = []
    for name, args in (("system_info", {}), ("list_dir", {"path": "."})):
        try:
            r = execute_tool(name, args, {})
            parts.append(f"[{name}]\n{(r.content or '')[:1200]}")
        except Exception as e:
            parts.append(f"[{name}] 探索失败：{e}")
    return "\n\n".join(parts)


class PlanManager:
    """计划状态机。所有状态读写都经 db，保证跨重启可恢复。"""

    VALID_DECISIONS = ("approve", "keep_planning", "refuse")

    async def create(self, goal: str, session_id: str, task_id: str, adapter: Any,
                     feedback: str = "", existing_id: str = "") -> dict:
        if not goal.strip():
            raise ValueError("计划目标不能为空")
        # 只读探索含同步子进程调用，放线程池执行，避免阻塞事件循环
        explore = await asyncio.to_thread(_readonly_explore)
        prompt = (
            f"用户目标：{goal}\n\n只读探索结果：\n---\n{explore}\n---\n"
            + (f"\n上一轮计划的审查反馈（务必据此修改）：{feedback}\n" if feedback else "")
            + "\n请输出计划 JSON。"
        )
        raw_text = ""
        try:
            r = await adapter.chat(
                [{"role": "system", "content": GENERATE_SYSTEM},
                 {"role": "user", "content": prompt}],
                reasoning=ReasoningMode.OFF,
                max_tokens=900,
            )
            raw_text = r.content or ""
        except Exception as e:
            raw_text = ""
            explore += f"\n\n[规划模型调用失败：{e}，已降级为结构化模板]"
        plan = _normalize_plan(goal, _extract_json(raw_text), explore)
        plan_id = existing_id or ("plan_" + uuid.uuid4().hex[:10])
        db.create_plan(plan_id, session_id, task_id or "", goal,
                       _plan_text(plan), plan)
        return self.view(plan_id)

    def view(self, plan_id: str) -> dict:
        d = db.get_plan(plan_id)
        if not d:
            raise KeyError(f"计划不存在：{plan_id}")
        return {
            "id": d["id"], "session_id": d["session_id"], "task_id": d["task_id"],
            "goal": d["goal"], "content": d["content"], "plan": d["plan"],
            "status": d["status"], "decision": d["decision"], "feedback": d["feedback"],
            "created_at": d["created_at"], "updated_at": d["updated_at"],
        }

    def decide(self, plan_id: str, decision: str, feedback: str = "") -> dict:
        if decision not in self.VALID_DECISIONS:
            raise ValueError(f"无效审批：{decision}，可选 {self.VALID_DECISIONS}")
        view = self.view(plan_id)
        if view["status"] not in ("awaiting_approval", "approved", "cancelled"):
            raise ValueError(f"当前状态 {view['status']} 不可审批")
        if decision == "approve":
            db.update_plan(plan_id, status="approved", decision="approve", feedback=feedback)
        elif decision == "refuse":
            db.update_plan(plan_id, status="refused", decision="refuse", feedback=feedback)
        else:
            # keep_planning：仍待审查，反馈留给 regenerate 使用
            db.update_plan(plan_id, status="awaiting_approval",
                           decision="keep_planning", feedback=feedback)
        return self.view(plan_id)

    async def regenerate(self, plan_id: str, adapter: Any, feedback: str = "") -> dict:
        v = self.view(plan_id)
        fb = feedback or v["feedback"]
        if not fb:
            raise ValueError("重新规划需要提供审查反馈")
        db.update_plan(plan_id, status="awaiting_approval", decision="")
        created = await self.create(v["goal"], v["session_id"], v["task_id"], adapter,
                                    feedback=fb, existing_id=plan_id)
        db.update_plan(plan_id, feedback=fb)
        return created

    async def execute(self, plan_id: str, loop: Any, adapter: Any,
                      run_context: RunContext | None = None) -> AsyncIterator[dict]:
        """Build 阶段：逐步执行已批准计划，产出 SSE 事件 dict。"""
        v = self.view(plan_id)
        if v["status"] not in ("approved", "building"):
            raise ValueError(f"计划状态为 {v['status']}，需先批准再执行")
        plan = v["plan"]
        steps = plan.get("steps") or []
        db.update_plan(plan_id, status="building")
        yield {"event": "plan_start", "plan_id": plan_id, "total": len(steps),
               "text": f"开始执行已批准计划（{len(steps)} 步）"}

        all_summaries: list[str] = []
        final_status = "done"
        for idx, step in enumerate(steps, 1):
            yield {"event": "plan_step_start", "plan_id": plan_id,
                   "index": idx, "total": len(steps), "title": step["title"],
                   "risk": step.get("risk", "low")}
            plan_ctx = _plan_text(plan) + f"\n\n当前正在执行第 {idx}/{len(steps)} 步：{step['title']}"
            history = [ChatMessage(role="system", content=PLAN_SYSTEM + "\n\n" + plan_ctx)]
            step_tokens: list[str] = []
            step_ok = True
            try:
                async for ev in loop.run(
                    user_input=f"执行计划第 {idx}/{len(steps)} 步：{step['action']}",
                    history=history,
                    tools=step.get("tools") or None,
                    reasoning=ReasoningMode.OFF,
                    doc_ids=None,
                    run_context=run_context.fork() if run_context else None,
                ):
                    sse = ev.to_sse()
                    t = sse.get("event")
                    if t == "token":
                        step_tokens.append(sse.get("text", ""))
                        yield sse
                    elif t in ("tool_start", "tool_output", "tool_end", "notice",
                               "permission_request", "error", "reasoning"):
                        if t == "error":
                            step_ok = False
                            if run_context and run_context.is_cancelled:
                                final_status = "cancelled"
                        yield sse
                    # 单步的 done 不透传，避免前端把整轮回复覆盖成步骤摘要
            except asyncio.CancelledError:
                if not run_context or not run_context.is_cancelled:
                    raise
                step_ok = False
                final_status = "cancelled"
                yield {"event": "error", "text": "计划执行已取消", "code": "run_cancelled"}
            except Exception as e:
                step_ok = False
                yield {"event": "notice", "text": f"第 {idx} 步执行异常：{e}"}

            summary = "".join(step_tokens).strip()[:600] or ("已完成" if step_ok else "未产出内容")
            step["status"] = "done" if step_ok else "failed"
            all_summaries.append(f"[步骤{idx} {step['title']}] {summary}")
            yield {"event": "plan_step_end", "plan_id": plan_id,
                   "index": idx, "ok": step_ok, "summary": summary}
            if not step_ok:
                if final_status != "cancelled":
                    final_status = "failed"
                    yield {"event": "notice", "text": "某一步执行失败，计划已中止，可重新审批后重试"}
                break

        db.update_plan(plan_id, status=final_status, plan_json=plan)
        yield {"event": "plan_done", "plan_id": plan_id, "status": final_status,
               "text": {"done": "计划执行完成", "cancelled": "计划执行已取消"}.get(final_status, "计划执行失败"),
               "summary": "\n\n".join(all_summaries)[:4000]}


plan_manager = PlanManager()
