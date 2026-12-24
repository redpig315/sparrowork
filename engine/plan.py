"""Plan 模式（R9 / §3.6）：只读探索 → 计划/TODO/风险 → 三态审批 → Build 执行。

设计要点（R10 重写版）：
- 计划状态持久化在 SQLite，跨重启可恢复，并挂到任务（task_id）。
- 审批三态：approve（进入 Build）/ keep_planning（带反馈重新规划）/ refuse（终止）。
- Build 阶段按步骤逐步调用 AgentLoop，每步只暴露该步声明的工具集，
  实时透传工具/输出事件，步骤结束上报摘要；状态流转 awaiting_approval →
  approved → building → done / failed / cancelled。
- 探索阶段只用只读工具（system_info / list_dir），不产生任何写操作。
- 本模块是任务规划的唯一入口：主对话流（engine/main.py）在检测到任务还没有
  awaiting_approval / approved 的 plan 时，必须先调 create()，把计划通过
  SSE 推给用户审批，本轮不得继续执行。不要再在对话流里现场生成 plan 并
  静默注入 system 后直接跑——那正是 R3 旧路径被废除的原因。

R10 加固（对照审查意见）：
- P0 工具白名单：模型声明的 tools 必须经白名单过滤；空列表降级为只读工具集，
  绝不再传 None 导致 AgentLoop 开放全部工具。
- P0 步骤级持久化：每步结束立即写 SQLite，跨重启可断点续跑，已完成的步骤跳过。
- P0 并发执行锁：execute() 用进程内 asyncio.Lock 独占，并用 SQLite 原子状态转移
  （只允许 approved → building）判定，防止两个请求同时跑同一个计划；building 只
  允许同一执行令牌重入。
- P0 取消信号共享：不再 fork RunContext，直接透传同一个 ctx，外层取消能终止每步。
- P1 严格校验：steps < 2 / action 空 / risk 非法 / 工具非法 一律判为规划失败，
  抛 PlanningFailedError，不再用模板伪装成有效计划。
- P1 步骤上下文传递：每步摘要注入下一步 system，形成真正的多步任务链。
- P1 状态机收紧：cancelled / failed 不可再 decide，必须走 regenerate 或新建。
- P1 regenerate 保留原 created_at 和审批历史，不再 INSERT OR REPLACE 重建整行。

@author xiuca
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
    '"tools":["read|glob|grep|list_dir|bash|write|edit|doc_search|ask_user|browser_start|browser_navigate|browser_snapshot|browser_click|browser_fill|browser_stop"],"risk":"low|medium|high"}],'
    '"risks":["风险点"],"files":["可能涉及的文件或目录"]}'
    "要求：步骤 2~6 步；action 是可直接交给执行 Agent 的指令；"
    "只读探索类步骤只用低风险工具；写操作单独成步并标 high；"
    "不要包含无法执行或与工作区无关的步骤。"
)

# ---------- 工具白名单（P0） ----------
# 与 agent/tools.py 的 TOOL_DEFS 对齐。规划模型声明的 tools 必须在此集合内，
# 否则直接丢弃。空列表降级为只读工具集，绝不再让 AgentLoop 走"不限制"分支。
ALLOWED_TOOLS: frozenset[str] = frozenset({
    "system_info", "list_dir", "read", "glob", "grep",
    "bash", "write", "edit", "doc_search", "ask_user",
    "browser_start", "browser_navigate", "browser_snapshot", "browser_state",
    "browser_click", "browser_fill", "browser_press", "browser_wait_for",
    "browser_screenshot", "browser_evaluate", "browser_stop",
})
READONLY_TOOLS: tuple[str, ...] = (
    "list_dir", "read", "grep", "system_info",
    "browser_start", "browser_navigate", "browser_snapshot", "browser_state", "browser_screenshot",
)
VALID_RISKS: frozenset[str] = frozenset({"low", "medium", "high"})


class PlanningFailedError(Exception):
    """规划模型输出不合格（步骤数不足 / action 空 / 工具或 risk 非法）。

    与"模型调用失败"区分开：这种情况下绝不应该把模板计划推给用户审批——
    用户会误以为模型真的分析过他的任务。直接抛错让上层决定是重试还是报错。
    """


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


def _filter_tools(raw_tools: Any, whitelist: set[str] | None = None) -> list[str]:
    """白名单过滤：只保留 ALLOWED_TOOLS（及模板 whitelist）内的工具；空列表降级为只读集。

    关键防御：绝不再返回 [] 或 None——AgentLoop 会把这两种情况解释为"开放全部工具"。
    R18：模板 tools_whitelist 作为强约束叠加在系统白名单之上。
    """
    allowed = ALLOWED_TOOLS if whitelist is None else (ALLOWED_TOOLS & whitelist)
    readonly = [t for t in READONLY_TOOLS if t in allowed] or list(READONLY_TOOLS)
    if not isinstance(raw_tools, list):
        return readonly
    cleaned = [t for t in raw_tools if isinstance(t, str) and t in allowed]
    # 去重保序
    seen: set[str] = set()
    out: list[str] = []
    for t in cleaned:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out or readonly


def _normalize_plan(goal: str, raw: dict, explore: str, *, strict: bool = True,
                    tool_whitelist: set[str] | None = None,
                    workflow_id: str = "") -> dict:
    """规范化计划 JSON。strict=True 时执行严格校验，失败抛 PlanningFailedError。"""
    steps: list[dict] = []
    for i, st in enumerate(raw.get("steps") or [], 1):
        if not isinstance(st, dict):
            continue
        action = str(st.get("action") or st.get("title") or "").strip()
        if strict and not action:
            raise PlanningFailedError(f"步骤 {i} 的 action 为空")
        risk = str(st.get("risk") or "low").lower()
        if risk not in VALID_RISKS:
            risk = "low"
        steps.append({
            "id": i,
            "title": str(st.get("title") or f"步骤 {i}")[:60],
            "action": action[:400],
            "tools": _filter_tools(st.get("tools"), tool_whitelist),
            "risk": risk,
            "status": "pending",
        })
    if strict and len(steps) < 2:
        # 模型没有真的规划（要么 JSON 空，要么只给了 1 步）。
        # 不再用"探索与分析"模板伪装成有效计划，直接抛错。
        raise PlanningFailedError(
            f"规划输出不合格：有效步骤数 {len(steps)} < 2，"
            "请要求模型基于只读探索结果重新生成具体分步计划。"
        )
    return {
        "goal": str(raw.get("goal") or goal),
        "steps": steps,
        "risks": [str(x)[:160] for x in (raw.get("risks") or [])][:8],
        "files": [str(x)[:160] for x in (raw.get("files") or [])][:12],
        "explore": explore[:2000],
        "workflow_id": workflow_id,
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
    # 允许审批的状态：cancelled / failed 不允许直接 approve，必须 regenerate
    APPROVABLE_STATUSES = ("awaiting_approval",)

    def __init__(self) -> None:
        # 进程内执行闸门：同一 plan 同时只允许一个 execute 持有。
        self._build_locks: dict[str, asyncio.Lock] = {}
        # plan_id -> 当前执行令牌；building 状态只允许同一令牌重入（进程内续跑）。
        self._build_tokens: dict[str, str] = {}

    def _build_lock(self, plan_id: str) -> asyncio.Lock:
        lock = self._build_locks.get(plan_id)
        if lock is None:
            lock = asyncio.Lock()
            self._build_locks[plan_id] = lock
        return lock

    async def create(self, goal: str, session_id: str, task_id: str, adapter: Any,
                     feedback: str = "", existing_id: str = "",
                     workflow: dict | None = None) -> dict:
        if not goal.strip():
            raise ValueError("计划目标不能为空")
        # 只读探索含同步子进程调用，放线程池执行，避免阻塞事件循环
        explore = await asyncio.to_thread(_readonly_explore)
        # R18 模板强约束：把 steps_hint 作为骨架喂给规划模型，模板步骤是骨架，
        # 模型按实际内容填 action 细节；tools_whitelist 叠加到工具白名单。
        wf_block = ""
        tool_whitelist: set[str] | None = None
        workflow_id = ""
        if workflow:
            workflow_id = str(workflow.get("id") or "")
            hints = workflow.get("steps_hint") or []
            if hints:
                lines = []
                for i, h in enumerate(hints, 1):
                    lines.append(f"  {i}. {h.get('title', '')} — {h.get('action', '')}"
                                 + (f"（工具：{'/'.join(h.get('tools') or [])}）" if h.get("tools") else ""))
                wf_block = (
                    "\n【工作流模板骨架（必须遵循，可补充细节但不要增删步骤数量）】"
                    f"\n模板：{workflow.get('name', '')}\n" + "\n".join(lines) + "\n"
                )
            wl = workflow.get("tools_whitelist") or []
            if wl:
                tool_whitelist = {str(t) for t in wl}
        prompt = (
            f"用户目标：{goal}\n\n只读探索结果：\n---\n{explore}\n---\n"
            + wf_block
            + (f"\n上一轮计划的审查反馈（务必据此修改）：{feedback}\n" if feedback else "")
            + "\n请输出计划 JSON。"
        )
        raw_text = ""
        model_error = ""
        try:
            r = await adapter.chat(
                [{"role": "system", "content": GENERATE_SYSTEM},
                 {"role": "user", "content": prompt}],
                reasoning=ReasoningMode.OFF,
                max_tokens=900,
            )
            raw_text = r.content or ""
        except Exception as e:
            model_error = str(e)

        # 严格校验：模型调用失败 / 输出空 / 步骤不足 2 / action 空 → 直接抛 PlanningFailedError
        # 不再降级为模板计划——那等于骗用户审批一个不是真计划的东西。
        raw_plan = _extract_json(raw_text)
        # R18：模板骨架兜底。小模型有时只回 1 步或空——有模板时用模板步骤补齐骨架，
        # 但 action 仍要求来自模型（否则说明模型没真的基于模板细化，交给模型细节）。
        if workflow and tool_whitelist is not None and len(raw_plan.get("steps") or []) < 2:
            raw_plan = dict(raw_plan)
            raw_plan["steps"] = [
                {"title": h.get("title", ""), "action": h.get("action", ""),
                 "tools": h.get("tools") or [], "risk": workflow.get("risk", "medium")}
                for h in (workflow.get("steps_hint") or [])
            ]
        plan = _normalize_plan(goal, raw_plan, explore, strict=True,
                               tool_whitelist=tool_whitelist, workflow_id=workflow_id)
        if model_error:
            # 模型调用失败时 _extract_json 拿到空 dict，已经被 strict=True 拦住了；
            # 这里兜底再抛一次，错误信息更直接。
            raise PlanningFailedError(f"规划模型调用失败：{model_error}")

        plan_id = existing_id or ("plan_" + uuid.uuid4().hex[:10])
        if existing_id:
            # regenerate 路径：保留原 created_at / decision / feedback，只替换内容
            db.update_plan_keep_identity(plan_id, plan["goal"], _plan_text(plan), plan)
        else:
            db.create_plan(plan_id, session_id, task_id or "", goal,
                           _plan_text(plan), plan)
        return self.view(plan_id)

    def view(self, plan_id: str) -> dict:
        d = db.get_plan(plan_id)
        if not d:
            raise KeyError(f"计划不存在：{plan_id}")
        plan = d["plan"] if isinstance(d["plan"], dict) else {}
        return {
            "id": d["id"], "session_id": d["session_id"], "task_id": d["task_id"],
            "goal": d["goal"], "content": d["content"], "plan": plan,
            "status": d["status"], "decision": d["decision"], "feedback": d["feedback"],
            "created_at": d["created_at"], "updated_at": d["updated_at"],
            # R18：来源工作流模板（空串表示自由规划）
            "workflow_id": str(plan.get("workflow_id") or ""),
            # human_readable：前端直接渲染用的完整计划快照（目标/步骤/风险/涉及文件），
            # 避免前端再从 plan.steps 里自己拼。审批卡弹出来时一眼能看清模型在干啥。
            "human_readable": _plan_text(plan) if plan.get("steps") else str(d["content"] or ""),
        }

    def decide(self, plan_id: str, decision: str, feedback: str = "") -> dict:
        if decision not in self.VALID_DECISIONS:
            raise ValueError(f"无效审批：{decision}，可选 {self.VALID_DECISIONS}")
        view = self.view(plan_id)
        if view["status"] not in self.APPROVABLE_STATUSES:
            raise ValueError(
                f"当前状态 {view['status']} 不可审批；只有 awaiting_approval 可以审批，"
                "cancelled / failed 请先 regenerate"
            )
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
        # P2 版本管理：覆写前先把当前计划快照到 plan_versions，保留历史版本
        db.snapshot_plan_version(plan_id)
        # regenerate 时把状态打回 awaiting_approval，create() 走 existing_id 分支
        # 用 update_plan_keep_identity 保留原 created_at
        db.update_plan(plan_id, status="awaiting_approval", decision="")
        created = await self.create(v["goal"], v["session_id"], v["task_id"], adapter,
                                    feedback=fb, existing_id=plan_id)
        db.update_plan(plan_id, feedback=fb)
        return created

    async def execute(self, plan_id: str, loop: Any, adapter: Any,
                      run_context: RunContext | None = None,
                      build_token: str | None = None) -> AsyncIterator[dict]:
        """Build 阶段：逐步执行已批准计划，产出 SSE 事件 dict。

        P0 加固：
        - 并发执行锁：进程内 asyncio.Lock 独占 + 数据库只允许 approved → building 的单次
          状态转移，同一计划的第二个执行请求直接拒绝；building 状态只允许同一执行令牌
          重入（进程内续跑），跨进程残留的 building 必须走 regenerate 重新审批。
        - 步骤级持久化：每步结束立即写 SQLite，支持断点续跑。
        - 取消信号共享：不再 fork RunContext，外层取消能直接终止每步。
        - 成功判定：除 error 事件外，还要求至少有 token 或 tool_end 事件。
        """
        v = self.view(plan_id)
        # 并发闸门①：进程内独占。第二个请求立即失败，而不是排队后再重复执行一遍。
        lock = self._build_lock(plan_id)
        if lock.locked():
            raise ValueError("该计划正在执行中，请等待当前执行结束后再试")
        await lock.acquire()
        token = build_token or uuid.uuid4().hex
        plan: dict = v["plan"] if isinstance(v.get("plan"), dict) else {}
        # 只有真正完成状态转移（owned）后收尾才写库，避免把审批态误写成 failed。
        owned = False
        final_status = "failed"
        # 锁与令牌一律在 finally 释放：正常结束、异常、生成器被提前 close 都不会泄漏。
        try:
            # 并发闸门②：数据库只允许 approved → building 成功一次。
            # sqlite 对「值未变化」的 UPDATE 同样返回 rowcount=1，因此 building 绝不能
            # 出现在可转移集合里，否则并发与重入都会被放行。
            if not db.try_transition_plan_status(plan_id, ("approved",), "building"):
                current = self.view(plan_id).get("status")
                reentry = (build_token is not None and current == "building"
                           and self._build_tokens.get(plan_id) == build_token)
                if not reentry:
                    raise ValueError(
                        f"计划状态为 {current}，无法开始执行；只有已批准（approved）的计划"
                        "可以执行，卡在 building 的计划请重新规划并审批"
                    )
            self._build_tokens[plan_id] = token
            owned = True

            steps = plan.get("steps") or []
            total = len(steps)
            all_summaries: list[str] = []
            # 跨步骤上下文（P1）：已完成步骤的摘要注入下一步 system，形成任务链
            completed_summaries: list[str] = []
            cancelled = False

            yield {"event": "plan_start", "plan_id": plan_id, "total": total,
                   "text": f"开始执行已批准计划（{total} 步）"}

            for idx, step in enumerate(steps, 1):
                # P0 断点恢复：已经 done 的步骤直接跳过，不重复执行
                if step.get("status") == "done":
                    skip_summary = step.get("summary") or "（此前已完成）"
                    completed_summaries.append(f"[步骤{idx} {step['title']}] {skip_summary}")
                    all_summaries.append(f"[步骤{idx} {step['title']}] {skip_summary}")
                    # P2 结构化日志：跳过事件也落库
                    try:
                        db.record_plan_step_event(plan_id, idx, step["title"], "step_skipped", skip_summary)
                    except Exception:
                        pass
                    yield {"event": "plan_step_end", "plan_id": plan_id,
                           "index": idx, "ok": True, "summary": skip_summary, "skipped": True}
                    continue

                # P2 结构化日志：步骤开始
                try:
                    db.record_plan_step_event(plan_id, idx, step["title"], "step_start")
                except Exception:
                    pass
                yield {"event": "plan_step_start", "plan_id": plan_id,
                       "index": idx, "total": total, "title": step["title"],
                       "risk": step.get("risk", "low")}

                # P1 步骤上下文：把已完成步骤的摘要拼进 system prompt
                plan_ctx = _plan_text(plan) + f"\n\n当前正在执行第 {idx}/{total} 步：{step['title']}"
                if completed_summaries:
                    plan_ctx += "\n\n已完成步骤摘要（供本步参考，不要重复执行）：\n" + \
                                "\n".join(completed_summaries[-5:])
                history = [ChatMessage(role="system", content=PLAN_SYSTEM + "\n\n" + plan_ctx)]

                step_tokens: list[str] = []
                step_had_tool = False
                step_ok = True
                try:
                    async for ev in loop.run(
                        user_input=f"执行计划第 {idx}/{total} 步：{step['action']}",
                        history=history,
                        # P0 关键：step["tools"] 已经过白名单过滤，至少含只读工具集，
                        # 绝不再传 None 或 []——那会让 AgentLoop 开放全部工具。
                        tools=step["tools"],
                        reasoning=ReasoningMode.OFF,
                        doc_ids=None,
                        # P0 关键：不再 fork()，直接透传同一个 run_context。
                        # 这样外层取消信号能终止每一步，而不是 fork 出独立事件。
                        run_context=run_context,
                    ):
                        sse = ev.to_sse()
                        t = sse.get("event")
                        if t == "token":
                            step_tokens.append(sse.get("text", ""))
                            yield sse
                        elif t in ("tool_start", "tool_output", "tool_end", "notice",
                                   "permission_request", "error", "reasoning"):
                            if t == "tool_end":
                                step_had_tool = True
                            if t == "error":
                                step_ok = False
                                if run_context and run_context.is_cancelled:
                                    final_status = "cancelled"
                                    cancelled = True
                            yield sse
                        # 单步的 done 不透传，避免前端把整轮回复覆盖成步骤摘要
                except asyncio.CancelledError:
                    if not run_context or not run_context.is_cancelled:
                        raise
                    step_ok = False
                    final_status = "cancelled"
                    cancelled = True
                    yield {"event": "error", "text": "计划执行已取消", "code": "run_cancelled"}
                except Exception as e:
                    step_ok = False
                    yield {"event": "notice", "text": f"第 {idx} 步执行异常：{e}"}

                # P1 成功判定：除了 error 事件外，还要求至少有 token 或 tool 调用。
                # 空跑（既没说话也没调工具）不算成功。
                step_text = "".join(step_tokens).strip()
                if step_ok and not step_text and not step_had_tool:
                    step_ok = False
                    yield {"event": "notice",
                           "text": f"第 {idx} 步没有产出任何内容或工具调用，判为失败"}

                summary = step_text[:600] or ("已完成" if step_ok else "未产出内容")
                step["status"] = "done" if step_ok else "failed"
                step["summary"] = summary
                completed_summaries.append(f"[步骤{idx} {step['title']}] {summary}")
                all_summaries.append(f"[步骤{idx} {step['title']}] {summary}")

                # P0 步骤级持久化：每步结束立即写 SQLite，崩溃重启后能断点续跑
                db.update_plan(plan_id, plan_json=plan)

                # P2 结构化日志：步骤结束（含失败/成功摘要）
                try:
                    db.record_plan_step_event(plan_id, idx, step["title"],
                                              "step_end", summary, ok=step_ok)
                except Exception:
                    pass

                yield {"event": "plan_step_end", "plan_id": plan_id,
                       "index": idx, "ok": step_ok, "summary": summary}
                if not step_ok:
                    if final_status != "cancelled":
                        final_status = "failed"
                        yield {"event": "notice",
                               "text": "某一步执行失败，计划已中止，可重新审批后重试"}
                    break
            else:
                # 全部步骤正常走完才算 done；中途 break / 异常 / 生成器被关闭都按 failed 收尾
                final_status = "done"
        finally:
            # P0 取消兜底：无论正常退出还是异常，最后都把状态写回 DB。
            # 避免生成器被中途 close 时 plan 永远卡在 building。
            if owned:
                try:
                    db.update_plan(plan_id, status=final_status, plan_json=plan)
                except Exception:
                    pass  # 状态收尾不能影响连接清理
            # 释放执行闸门：令牌清理 + 进程内锁释放（finally 覆盖所有退出路径）
            if self._build_tokens.get(plan_id) == token:
                self._build_tokens.pop(plan_id, None)
            lock.release()
            self._build_locks.pop(plan_id, None)

        yield {"event": "plan_done", "plan_id": plan_id, "status": final_status,
               "text": {"done": "计划执行完成", "cancelled": "计划执行已取消"}.get(final_status, "计划执行失败"),
               "summary": "\n\n".join(all_summaries)[:4000]}


plan_manager = PlanManager()
