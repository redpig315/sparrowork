"""Agent Loop：推理 → 工具调用 → 执行 → 回灌 → 再推理。

支持工具调用四级降级：
L1 原生 function calling
L2 JSON mode（模型返回 JSON 工具调用）
L3 ReAct 文本协议（Action:/Action Input:）
L4 单工具模式（一次只暴露一个工具）
"""
from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable

from ..context.manager import (
    ChatMessage,
    ContextGuard,
    atomic_message_groups,
    ReasoningMode,
    count_tokens,
    keep_recent_groups,
    strip_reasoning,
    extract_reasoning,
)
from ..models.adapter import ModelAdapter
from ..runtime import RunContext, await_cancellable
from .tools import (
    ToolResult, execute_tool, get_tool_schemas, tool_risk, system_info, tool_display,
    stream_bash, validate_tool_args,
)

_BASE_SYSTEM_PROMPT = """你是一个本地部署的编码与文档助手。规则：
1. 需要读取文件、搜索、执行命令时，使用提供的工具，不要凭空猜测文件内容。
2. 文档已全文注入时（系统消息注明「无需调用 doc_search 检索」），直接引用全文回答。否则涉及文档内容的问题必须优先调用 doc_search，不要用 glob/read/bash 查找文档文件；keyword 支持多关键词（空格分隔），可先留空浏览大纲再精检索；回答保留工具返回的 [页码#块ID] 引用。
3. 修改文件优先用 edit（精确替换），不要重写整个文件。
4. 回答简洁准确，不要输出无关的思考过程。
5. 浏览目录优先用 list_dir（跨平台、无需 Shell）；需要执行命令时先调用 system_info 确认环境。
"""


def build_system_prompt() -> str:
    """在核心规则前注入运行环境，避免小模型在 Windows 上生成 Linux 命令。"""
    info = system_info()
    if info["os"] == "Windows":
        env = (
            "[运行环境] 操作系统=Windows；默认 Shell=PowerShell；工作区={ws}。\n"
            "命令规范：列目录用 `Get-ChildItem D:\\` 或 list_dir 工具；查看文件用 `Get-Content`；"
            "不要用 `ls`/`cat`/`grep` 等 Linux 命令。bash 工具会自动把常见 Unix 命令翻译成 PowerShell，但请尽量直接写 PowerShell 命令。\n"
        ).format(ws=info["workspace"])
    elif info["os"] == "Darwin":
        env = "[运行环境] 操作系统=macOS；默认 Shell=zsh/bash；工作区={ws}。可使用标准 Unix 命令。\n".format(ws=info["workspace"])
    else:
        env = "[运行环境] 操作系统=Linux；默认 Shell=bash；工作区={ws}。可使用标准 Unix 命令。\n".format(ws=info["workspace"])
    return env + _BASE_SYSTEM_PROMPT


SYSTEM_PROMPT = _BASE_SYSTEM_PROMPT  # 兼容旧引用


@dataclass
class AgentEvent:
    type: str  # token | reasoning | tool_start | tool_end | done | error | notice
    data: dict[str, Any] = field(default_factory=dict)

    def to_sse(self) -> dict[str, Any]:
        return {"event": self.type, **self.data}


class AgentLoop:
    """主循环。"""

    def __init__(
        self,
        adapter: ModelAdapter,
        guard: ContextGuard,
        doc_registry: dict | None = None,
        max_steps: int = 0,  # 0 = 不限制步数（默认）；>0 为上限，到达后停止
        permission_check: Callable[[str, str, dict, dict], dict] | None = None,
        permission_wait: Callable[[str, float, str], Awaitable[str]] | None = None,
        permission_register: Callable[[str, str, dict], None] | None = None,
        confirm_timeout: float = 180,
        interaction_wait: Callable[[str, dict], Awaitable[dict]] | None = None,
        interaction_register: Callable[[str, dict], None] | None = None,
    ):
        self.adapter = adapter
        self.guard = guard
        self.doc_registry = doc_registry or {}
        self.max_steps = max_steps
        # 返回 {"decision": allow|deny|ask, "signature": str, "reason": str}
        self.permission_check = permission_check
        # 交互式确认：await 用户在前端的决定（allow/deny/always/timeout/cancelled）
        self.permission_wait = permission_wait
        self.permission_register = permission_register
        self.confirm_timeout = confirm_timeout
        # R17 交互卡：ask_user 的挂起-回传通道（不设超时）
        self.interaction_wait = interaction_wait
        self.interaction_register = interaction_register
        self._repeat_counter: dict[str, int] = {}
        self._skill_prompt: str = ""
        self._mcp_tools: dict[str, Callable] = {}  # MCP 工具名 -> 调用实现
        self._mcp_tool_schemas: dict[str, dict] = {}  # MCP 工具名 -> OpenAI schema

    async def run(
        self,
        user_input: str,
        history: list[ChatMessage],
        tools: list[str] | None = None,
        reasoning: ReasoningMode | None = None,
        single_tool_fallback: bool = True,
        doc_ids: list[str] | None = None,
        user_content: Any = None,
        run_context: RunContext | None = None,
        skill_prompt: str | None = None,
        mcp_tools: dict[str, Callable] | None = None,
        mcp_schemas: dict[str, dict] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """运行一个完整任务；所有可变状态限定在本次 RunContext 内。"""
        ctx = run_context or RunContext.create(
            self.guard, model_timeout=float(getattr(self.adapter, "timeout", 120)) + 5,
        )
        if run_context is None:
            ctx.skill_prompt = skill_prompt if skill_prompt is not None else self._skill_prompt
            ctx.mcp_tools = dict(mcp_tools if mcp_tools is not None else self._mcp_tools)
            ctx.mcp_schemas = dict(mcp_schemas if mcp_schemas is not None else self._mcp_tool_schemas)
        guard = ctx.guard or self.guard
        active_mcp_tools = ctx.mcp_tools
        active_mcp_schemas = ctx.mcp_schemas
        # Qwen3 等模型的 chat template 要求 system 消息在开头且只有一条，
        # 多条会直接 500。把核心提示与文档注入等 system 消息合并成一条。
        system_msgs = [m for m in history if m.role == "system"]
        rest = [m for m in history if m.role != "system"]
        extra = "\n\n".join(m.content for m in system_msgs if m.content)
        base = build_system_prompt()
        # 技能命中时注入的全文通过运行时设置传入（见 set_active_skills）
        if ctx.skill_prompt:
            base += "\n\n" + ctx.skill_prompt
        sys_content = base + ("\n\n" + extra if extra else "")
        messages = [ChatMessage(role="system", content=sys_content), *rest]
        # 多模态：user_content 为 OpenAI 兼容的 content 段列表（text + image_url），
        # 未提供时退化为普通字符串消息。
        messages.append(ChatMessage(role="user", content=user_content if user_content is not None else user_input))

        tool_names = tools or self._all_tool_names(active_mcp_tools)
        tool_schemas = get_tool_schemas(tool_names)
        # MCP 工具的 schema 由注册时提供（见 _mcp_tool_schemas）
        tool_schemas += [
            s for n, s in active_mcp_schemas.items()
            if n in tool_names
        ]

        compacted = False
        tool_success_count = 0
        # max_steps=0 表示不限制；>0 时走 range 上限循环
        step_iter = range(self.max_steps) if self.max_steps > 0 else itertools.count()
        for step in step_iter:
            # 上下文守护：超限时压缩历史并生成真实摘要（每轮最多一次，避免反复压缩）
            if ctx.is_cancelled:
                yield AgentEvent("error", {"text": "生成已取消", "code": "run_cancelled"})
                return
            if not compacted and guard.should_compact(messages):
                yield AgentEvent("notice", {"text": "上下文接近上限，正在压缩历史并生成摘要…"})
                messages = await self._compact(messages, ctx)
                compacted = True

            # 传工具 schema 计入预算（精算必需）；prepare 内部据此反推可用输入额度。
            api_messages = guard.prepare(messages, tools=tool_schemas)
            # 记录本步真实 breakdown，供 API/SSE 读取（口径与实际 sending 完全一致）。
            guard.token_budget.measure(messages, tool_schemas)

            chat_kwargs = {"max_tokens": ctx.max_tokens} if ctx.max_tokens else {}
            # 真流式：逐 chunk 聚合并实时推送 token / reasoning 事件，聚合结果与
            # 非流式 chat() 结构一致（ChatResult）。取消/超时由队列消费循环处理。
            queue: asyncio.Queue = asyncio.Queue()

            async def _produce() -> None:
                try:
                    if hasattr(self.adapter, "chat_streamed"):
                        res = await self.adapter.chat_streamed(
                            api_messages, tools=tool_schemas, reasoning=reasoning,
                            on_delta=lambda c: queue.put_nowait(("delta", c)), **chat_kwargs,
                        )
                    else:
                        # 兼容测试桩/自定义适配器：只实现非流式 chat 时按原语义
                        # 补发整段 reasoning/token 事件
                        res = await self.adapter.chat(
                            api_messages, tools=tool_schemas, reasoning=reasoning, **chat_kwargs,
                        )
                        if res.reasoning:
                            queue.put_nowait(("delta", {"reasoning": res.reasoning}))
                        if res.content:
                            queue.put_nowait(("delta", {"content": res.content}))
                    await queue.put(("result", res))
                except Exception as e:  # 生成失败：把异常送回主循环统一处理
                    await queue.put(("error", e))
                finally:
                    await queue.put(("end", None))

            producer = asyncio.ensure_future(_produce())
            deadline = time.monotonic() + ctx.model_timeout
            result: Any = None
            stream_error: Exception | None = None
            while True:
                if ctx.is_cancelled:
                    producer.cancel()
                    yield AgentEvent("error", {"text": "生成已取消", "code": "run_cancelled"})
                    return
                if time.monotonic() > deadline:
                    producer.cancel()
                    yield AgentEvent("error", {"text": f"模型调用超时（{int(ctx.model_timeout)}s）",
                                               "code": "model_timeout"})
                    return
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), timeout=0.15)
                except asyncio.TimeoutError:
                    continue
                if kind == "delta":
                    if payload.get("reasoning"):
                        yield AgentEvent("reasoning", {"text": payload["reasoning"]})
                    if payload.get("content"):
                        yield AgentEvent("token", {"text": payload["content"]})
                elif kind == "result":
                    result = payload
                elif kind == "error":
                    stream_error = payload
                elif kind == "end":
                    break
            if result is None or stream_error is not None:
                yield AgentEvent("error", {"text": f"模型调用失败：{stream_error}",
                                           "code": "model_error"})
                return

            # 用模型返回的真实 prompt_tokens 反馈校准本地估算（仅小模型模式生效）。
            guard.record_usage(result.usage)

            # 工具调用判定（四级降级）
            calls = result.tool_calls or []
            if not calls and result.content:
                parsed = self.adapter.parse_text_tool_call(result.content)
                if parsed:
                    calls = [{
                        "id": f"text_{step}",
                        "function": {
                            "name": parsed["name"],
                            "arguments": json.dumps(parsed["arguments"], ensure_ascii=False),
                        },
                    }]

            if not calls:
                # 无工具调用：可能是 L2 JSON mode 或最终答案
                json_call = self._try_json_tool_call(result.content, tool_names)
                if json_call:
                    calls = [json_call]

            if not calls:
                yield AgentEvent("done", {
                    "content": result.content,
                    "usage": result.usage,
                    "steps": step + 1,
                    "budget": guard.token_budget.last_breakdown.to_dict()
                              if guard.token_budget.last_breakdown else None,
                })
                return

            # 规范化 tool_calls：部分模型/代理不返回 id 或 type，L2/L3 降级生成的
            # 结构也缺 type。补齐后再回灌，否则下一轮 assistant.tool_calls 与
            # tool.tool_call_id 不匹配，严格校验的端点（DeepSeek 等）会 422。
            calls = [self._normalize_tool_call(c, step, i) for i, c in enumerate(calls)]

            # 记录 assistant 消息（只含最终内容，剥离 reasoning）
            messages.append(ChatMessage(
                role="assistant",
                content=result.content,
                tool_calls=calls,
            ))

            # 执行工具
            env_info = system_info()
            for call in calls:
                fn = call.get("function", {})
                name = fn.get("name", "")
                call_id = str(call.get("id") or f"call_{step}_{uuid.uuid4().hex[:6]}")
                raw_args = fn.get("arguments", "{}")
                argument_error = ""
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    args = {}
                    argument_error = "工具参数不是合法 JSON"
                if not isinstance(args, dict):
                    args = {}
                    argument_error = "工具参数必须是 JSON 对象"

                # 小模型容错：doc_id 常填成 0/1/空串/截断 ID。
                # 本次请求注入的文档优先；否则在 registry 中模糊匹配唯一项。
                if name == "doc_search":
                    bad = args.get("doc_id")
                    loaded = [d for d in (doc_ids or []) if d in self.doc_registry]
                    if bad not in self.doc_registry:
                        fixed = None
                        if len(loaded) == 1:
                            fixed = loaded[0]
                        elif len(self.doc_registry) == 1:
                            fixed = next(iter(self.doc_registry))
                        else:
                            cand = [k for k in (loaded or self.doc_registry)
                                    if bad and (str(bad) in k or k in str(bad))]
                            if len(cand) == 1:
                                fixed = cand[0]
                        if fixed:
                            yield AgentEvent("notice", {"text": f"已自动修正文档 ID：{bad} → {fixed}"})
                            args["doc_id"] = fixed

                key = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
                # schema 收窄不是安全边界：模型幻觉出的工具名也必须硬拦截。
                if name not in tool_names:
                    out_obj = ToolResult(
                        f"工具 {name or '(空)'} 不在本次运行允许的工具集中",
                        ok=False, code="tool_not_allowed",
                    )
                    messages.append(ChatMessage(
                        role="tool", content=out_obj.content, tool_call_id=call_id, name=name,
                    ))
                    yield AgentEvent("tool_end", {
                        "name": name, "call_id": call_id, "status": "failed",
                        "content": out_obj.content, "ok": False, "code": out_obj.code,
                        "meta": {}, "duration_ms": 0,
                    })
                    ctx.note_action(key, False)
                    continue

                display = tool_display(name, args)
                risk = tool_risk(name)
                if name in active_mcp_tools and risk == "unknown":
                    risk = "medium"

                # ---- R17 交互卡：ask_user 需要 await 用户答复，不走 execute_tool ----
                if name == "ask_user":
                    question = str(args.get("question") or "").strip()
                    raw_opts = args.get("options")
                    options = [str(o)[:200] for o in raw_opts][:8] if isinstance(raw_opts, list) else []
                    allow_input = bool(args.get("allow_input", True))
                    context_txt = str(args.get("context") or "")

                    def _ask_end(content: str, ok: bool, code: str = "") -> AgentEvent:
                        return AgentEvent("tool_end", {
                            "name": name, "call_id": call_id,
                            "status": "done" if ok else "cancelled",
                            "content": content, "ok": ok, "code": code, "meta": {},
                            "duration_ms": 0, "command": display["command"],
                            "title": display["title"], "risk": "low",
                        })

                    if not question:
                        out_obj = ToolResult("ask_user 缺少 question 参数", ok=False,
                                             code="invalid_arguments")
                        messages.append(ChatMessage(role="tool", content=out_obj.content,
                                                    tool_call_id=call_id, name=name))
                        yield _ask_end(out_obj.content, False, out_obj.code)
                        continue
                    if not self.interaction_wait:
                        out_obj = ToolResult(
                            "当前运行环境没有交互通道，无法向用户提问；请直接给出方案或按最合理的默认值继续。",
                            ok=False, code="interaction_unavailable")
                        messages.append(ChatMessage(role="tool", content=out_obj.content,
                                                    tool_call_id=call_id, name=name))
                        yield _ask_end(out_obj.content, False, out_obj.code)
                        continue

                    rid = uuid.uuid4().hex[:12]
                    payload = {
                        "request_id": rid, "call_id": call_id, "tool": "ask_user",
                        "question": question, "options": options,
                        "allow_input": allow_input, "context": context_txt[:2000],
                    }
                    if self.interaction_register:
                        self.interaction_register(rid, payload)
                    ctx.permission_ids.add(rid)
                    yield AgentEvent("tool_start", {
                        "name": name, "call_id": call_id, "args": args, "risk": "low",
                        "command": display["command"], "title": display["title"],
                        "detail": display["detail"], "danger": False,
                        "cwd": env_info["workspace"], "shell": env_info["shell"],
                        "status": "running",
                    })
                    yield AgentEvent("interaction_request", payload)
                    try:
                        reply = await await_cancellable(self.interaction_wait(rid, payload), ctx)
                    except asyncio.CancelledError:
                        if ctx.is_cancelled:
                            yield AgentEvent("error", {"text": "生成已取消", "code": "run_cancelled"})
                            return
                        raise
                    finally:
                        ctx.permission_ids.discard(rid)
                    reply = reply if isinstance(reply, dict) else {"cancelled": True}
                    content = json.dumps(reply, ensure_ascii=False)
                    ok = not reply.get("cancelled", False)
                    messages.append(ChatMessage(role="tool", content=content,
                                                tool_call_id=call_id, name=name))
                    yield _ask_end(content, ok, "" if ok else "user_cancelled")
                    ctx.note_action(key, ok)
                    continue

                if not argument_error:
                    mcp_schema = active_mcp_schemas.get(name) or {}
                    parameters = mcp_schema.get("function", {}).get("parameters") if mcp_schema else None
                    argument_error = validate_tool_args(name, args, parameters) or ""
                if argument_error:
                    out_obj = ToolResult(f"参数错误：{argument_error}", ok=False,
                                         code="invalid_arguments")
                    out = out_obj.content
                    yield AgentEvent("tool_start", {
                        "name": name, "call_id": call_id, "args": args, "risk": risk,
                        "command": display["command"], "title": display["title"],
                        "detail": display["detail"], "danger": display["danger"],
                        "cwd": env_info["workspace"], "shell": env_info["shell"],
                        "status": "running",
                    })
                    yield AgentEvent("tool_end", {
                        "name": name, "call_id": call_id, "status": "failed",
                        "content": out, "ok": False, "code": out_obj.code, "meta": {},
                        "duration_ms": 0, "command": display["command"],
                        "title": display["title"], "risk": risk,
                    })
                    messages.append(ChatMessage(role="tool", content=out,
                                                tool_call_id=call_id, name=name))
                    ctx.note_action(key, False)
                    continue

                # ---- 交互式权限决策：高风险命令先询问，批准后真正执行 ----
                gate = (
                    self.permission_check(name, risk, args, display)
                    if self.permission_check
                    else {"decision": "allow", "signature": name, "reason": ""}
                )
                decision = str(gate.get("decision") or "allow")
                if decision == "ask":
                    if not self.permission_wait:
                        decision = "deny"  # 没有交互通道时保守降级
                    else:
                        rid = uuid.uuid4().hex[:12]
                        signature = str(gate.get("signature") or name)
                        request_payload = {
                            "request_id": rid, "call_id": call_id,
                            "name": name, "args": args,
                            "command": display["command"], "title": display["title"],
                            "detail": display["detail"], "danger": display["danger"],
                            "risk": risk, "reason": gate.get("reason", ""),
                            "cwd": env_info["workspace"], "shell": env_info["shell"],
                            "timeout": int(self.confirm_timeout),
                        }
                        # 注册时带上完整 payload：页面刷新后前端据此重建确认卡
                        if self.permission_register:
                            self.permission_register(rid, signature, detail=request_payload)
                        ctx.permission_ids.add(rid)
                        yield AgentEvent("permission_request", request_payload)
                        try:
                            verdict = await await_cancellable(
                                self.permission_wait(rid, float(self.confirm_timeout), signature), ctx,
                            )
                        except asyncio.CancelledError:
                            if ctx.is_cancelled:
                                yield AgentEvent("error", {"text": "生成已取消", "code": "run_cancelled"})
                                return
                            raise
                        finally:
                            ctx.permission_ids.discard(rid)
                        if verdict in ("allow", "always"):
                            decision = "allow"
                            yield AgentEvent("notice", {"text":
                                "已批准执行" + ("，后续同类命令将自动放行" if verdict == "always" else f"：{display['command'][:60]}")})
                        else:
                            decision = "deny"
                            deny_text = {
                                "timeout": "等待确认超时，已取消执行",
                                "cancelled": "生成已中止，命令未执行",
                            }.get(verdict, "你已拒绝执行该命令")
                            yield AgentEvent("notice", {"text": f"{deny_text}：{display['command'][:80]}"})

                if decision == "deny":
                    out = ("用户拒绝执行该命令（命令未执行）。请不要重复尝试同一操作，"
                           "改为向用户说明原因，或提供不需要执行该命令的替代方案。")
                    yield AgentEvent("tool_end", {
                        "name": name, "call_id": call_id, "status": "denied",
                        "content": out, "ok": False, "code": "permission_denied",
                        "meta": {}, "duration_ms": 0,
                        "command": display["command"], "title": display["title"], "risk": risk,
                    })
                    messages.append(ChatMessage(role="tool", content=out, tool_call_id=call_id, name=name))
                    continue

                # ---- 开始执行：先把实际命令/操作展示到执行窗口 ----
                yield AgentEvent("tool_start", {
                    "name": name, "call_id": call_id, "args": args, "risk": risk,
                    "command": display["command"], "title": display["title"],
                    "detail": display["detail"], "danger": display["danger"],
                    "cwd": env_info["workspace"], "shell": env_info["shell"],
                    "status": "running",
                })

                t0 = time.monotonic()
                out_obj = None
                try:
                    if name == "bash" and name not in active_mcp_tools:
                        # 真流式：命令运行期间逐行把 stdout/stderr 推到前端执行窗口。
                        stream = stream_bash(str(args.get("command") or ""),
                                             timeout=ctx.tool_timeout, cancel_event=ctx.cancelled)
                        streamed_chars = 0
                        try:
                            async for kind, payload in stream:
                                if kind == "line":
                                    # 单行上限与总量上限防止超大输出撑爆 SSE/前端；完整内容在 end 后归档。
                                    line = str(payload)
                                    if streamed_chars < ctx.tool_output_spill_chars:
                                        shown = line[:max(0, ctx.tool_output_spill_chars - streamed_chars)]
                                        shown = shown[:4000]
                                        streamed_chars += len(shown)
                                        yield AgentEvent("tool_output", {
                                            "name": name, "call_id": call_id, "text": shown,
                                        })
                                else:
                                    out_obj = payload
                        finally:
                            await stream.aclose()
                    elif name in active_mcp_tools:
                        candidate = await asyncio.wait_for(
                            await_cancellable(
                                asyncio.to_thread(active_mcp_tools[name], args), ctx,
                            ),
                            timeout=ctx.tool_timeout,
                        )
                        if inspect.isawaitable(candidate):
                            candidate = await asyncio.wait_for(
                                await_cancellable(candidate, ctx), timeout=ctx.tool_timeout,
                            )
                        out_obj = candidate
                    elif name.startswith("browser_"):
                        # Browser Agent：playwright 全程 async，走同一权限闸门之后在此执行
                        from ..browser.tools import run_browser_tool
                        out_obj = await asyncio.wait_for(
                            await_cancellable(run_browser_tool(name, args, ctx), ctx),
                            timeout=ctx.tool_timeout,
                        )
                    else:
                        out_obj = await asyncio.wait_for(
                            await_cancellable(
                                asyncio.to_thread(execute_tool, name, args, self.doc_registry), ctx,
                            ),
                            timeout=ctx.tool_timeout,
                        )
                except asyncio.CancelledError:
                    if ctx.is_cancelled:
                        out_obj = ToolResult("生成已取消，工具执行已终止", ok=False,
                                             code="run_cancelled")
                    else:
                        raise
                except asyncio.TimeoutError:
                    out_obj = ToolResult(f"工具执行超时（{int(ctx.tool_timeout)}s）", ok=False,
                                         code="tool_timeout")
                except Exception as e:
                    out_obj = ToolResult(f"工具执行异常：{e}", ok=False, code="tool_error")

                if out_obj is None:
                    out_obj = ToolResult("工具无返回", ok=False, code="empty_result")
                if not isinstance(out_obj, ToolResult):
                    out_obj = ToolResult(str(out_obj))

                # 大输出不进入模型上下文和 SSE；完整文本落盘，消息只带头尾预览与索引。
                if len(out_obj.content) > ctx.tool_output_spill_chars and ctx.spill_writer:
                    try:
                        spill = ctx.spill_writer(
                            ctx.log_run_id, name, call_id, out_obj.content,
                            ctx.tool_output_spill_chars,
                        )
                    except Exception as exc:
                        # 归档故障不能中断工具执行；明确截断并记录原因，避免静默丢输出。
                        spill = None
                        out_obj.meta = {**out_obj.meta, "spill_error": str(exc)[:300]}
                        out_obj.content = (
                            out_obj.content[:12000]
                            + f"\n\n... [输出归档失败：{str(exc)[:200]}；已截断] ..."
                        )
                    if spill:
                        # spill_writer 只负责归档；预览由统一函数生成，避免两套截断口径。
                        preview = spill.pop("_preview", "")
                        out_obj.meta = {**out_obj.meta, **spill}
                        if preview:
                            out_obj.content = preview

                out = out_obj.content
                # 非流式工具把结果按行回放，保证「执行了什么、返回了什么」始终可见
                if name != "bash" or name in active_mcp_tools:
                    for line in (out or "").splitlines()[:80]:
                        yield AgentEvent("tool_output", {"name": name, "call_id": call_id, "text": line})

                duration_ms = int((time.monotonic() - t0) * 1000)
                yield AgentEvent("tool_end", {
                    "name": name, "call_id": call_id, "status": "done" if out_obj.ok else "failed",
                    "content": out, "ok": out_obj.ok, "code": out_obj.code, "meta": out_obj.meta,
                    "command": display["command"], "title": display["title"], "risk": risk,
                    "duration_ms": duration_ms, "output_lines": len((out or "").splitlines()),
                })
                messages.append(ChatMessage(
                    role="tool", content=out, tool_call_id=call_id, name=name,
                ))
                repeats = ctx.note_action(key, out_obj.ok)
                if out_obj.ok:
                    tool_success_count += 1
                if repeats >= 3:
                    yield AgentEvent("notice", {"text": f"检测到工具 {name} 连续失败 3 次，已中断循环"})
                    yield AgentEvent("done", {"content": "任务因重复无效动作中断，请调整指令。",
                                               "steps": step + 1})
                    return
                if out_obj.code == "run_cancelled":
                    yield AgentEvent("error", {"text": "生成已取消", "code": "run_cancelled"})
                    return

            # L4 单工具降级：本轮从未成功且连续失败达到阈值时，收窄工具集；
            # 一旦后续 step 出现成功调用，立即恢复完整工具集（避免永久残缺）。
            if single_tool_fallback and step >= 3 and tool_success_count == 0 and ctx.failed_streak >= 3:
                if len(tool_schemas) > 1:
                    self._full_tool_schemas = list(tool_schemas)
                    tool_schemas = tool_schemas[:1]
                    yield AgentEvent("notice", {"text": "连续失败，已临时收窄为单工具模式（出现成功调用后自动恢复）"})
            elif (tool_success_count > 0 and len(tool_schemas) == 1
                  and getattr(self, "_full_tool_schemas", None)):
                tool_schemas = self._full_tool_schemas
                self._full_tool_schemas = None
                yield AgentEvent("notice", {"text": "工具调用恢复成功，已还原完整工具集"})

        if self.max_steps > 0:  # 0=不限制时循环只会经 return 退出，不会走到这里
            yield AgentEvent("done", {
                "content": "已达到最大推理步数，任务停止。请拆分为更小的任务重试。",
                "steps": self.max_steps,
            })

    def set_skill_prompt(self, text: str) -> None:
        """设置本轮要注入的技能全文（命中技能的 SKILL.md 内容）。"""
        self._skill_prompt = text or ""

    def set_mcp_tools(self, tools: dict[str, Callable], schemas: dict[str, dict] | None = None) -> None:
        """注册 MCP 工具：{name: callable(args)->ToolResult} 与对应 schema。"""
        self._mcp_tools = tools or {}
        self._mcp_tool_schemas = schemas or {}

    def _all_tool_names(self, mcp_tools: dict[str, Callable] | None = None) -> list[str]:
        from .tools import TOOL_DEFS
        return list(TOOL_DEFS.keys()) + list((mcp_tools or {}).keys())

    @staticmethod
    def _normalize_tool_call(call: dict, step: int, index: int) -> dict:
        """把任意来源的 tool_call 规范成 OpenAI 合法结构（id/type/function）。"""
        c = dict(call or {})
        fn = dict(c.get("function") or {})
        name = str(fn.get("name") or c.get("name") or "")
        args = fn.get("arguments", "{}")
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False)
        return {
            "id": str(c.get("id") or f"call_{step}_{index}"),
            "type": "function",
            "function": {"name": name, "arguments": args},
        }

    def _try_json_tool_call(self, content: str, allowed: list[str]) -> dict | None:
        """L2 降级：从 JSON 响应中解析工具调用。"""
        if not content:
            return None
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            return None
        if isinstance(data, dict) and data.get("tool") in allowed:
            args = data.get("arguments", data.get("args", {}))
            return {
                "id": "json_0",
                "function": {
                    "name": data["tool"],
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
        return None

    async def _compact(self, messages: list[ChatMessage], ctx: RunContext) -> list[ChatMessage]:
        """历史摘要压缩（P1 收尾②）：旧消息交给模型生成摘要，失败降级为结构化抽取。

        关键点：Qwen3 等 chat template 只允许一条 system 消息，摘要必须并入原有
        system 文本，不能追加成第二条，否则下一次请求会直接 500。
        """
        system = [m for m in messages if m.role == "system"]
        rest = [m for m in messages if m.role != "system"]
        # 最近 12 条按原子组保留，压缩时也不能拆开 tool_calls 与 tool 结果。
        keep_indices: list[int] = []
        for group in reversed(atomic_message_groups(rest)):
            if keep_indices and len(keep_indices) + len(group) > 12:
                break
            keep_indices = group + keep_indices
            if len(keep_indices) >= 12:
                break
        kept = set(keep_indices)
        keep = [m for i, m in enumerate(rest) if i in kept]
        dropped = [m for i, m in enumerate(rest) if i not in kept]
        base = "\n\n".join(m.content for m in system if m.content)
        if not dropped:
            return ([ChatMessage(role="system", content=base)] if base else []) + keep

        parts: list[str] = []
        for m in dropped:
            tag = {"user": "用户", "assistant": "助手", "tool": "工具结果"}.get(m.role, m.role)
            text = (m.content or "").strip()
            if not text:
                continue
            if len(text) > 400:
                text = text[:400] + "…"
            parts.append(f"[{tag}] {text}")
        src = "\n".join(parts)[-6000:]

        summary = ""
        if src:
            try:
                r = await asyncio.wait_for(
                    await_cancellable(self.adapter.chat(
                        [
                            {"role": "system", "content":
                                "你是上下文压缩器。把以下对话历史压缩成一段中文摘要，保留："
                                "用户目标、已完成的操作、关键文件路径/数值/结论、未解决的问题。"
                                "不要编造，不要回答问题，不超过 200 字。"},
                            {"role": "user", "content": src},
                        ],
                        reasoning=ReasoningMode.OFF,
                        max_tokens=320,
                    ), ctx),
                    timeout=ctx.model_timeout,
                )
                summary = (r.content or "").strip()
            except asyncio.CancelledError:
                if ctx.is_cancelled:
                    raise
                summary = ""
            except Exception:
                summary = ""
        if not summary:
            # 降级：抽取有信息量的行，不把整段原文塞进后续上下文
            lines = [ln.strip() for ln in src.splitlines() if len(ln.strip()) > 8]
            summary = "；".join(lines[:8])[:400] or f"已省略 {len(dropped)} 条历史消息"

        note = f"[历史摘要] 已压缩 {len(dropped)} 条旧消息：{summary}"
        merged = base + "\n\n" + note if base else note
        return [ChatMessage(role="system", content=merged)] + keep
