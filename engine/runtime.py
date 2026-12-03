"""运行级状态：隔离并发会话，并承载取消、超时与工具注册快照。"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable

from .context.manager import ContextGuard


@dataclass
class RunContext:
    run_id: str
    log_run_id: str = ""
    session_id: str = ""
    task_id: str = ""
    guard: ContextGuard | None = None
    repeat_counter: dict[str, int] = field(default_factory=dict)
    last_action: str = ""
    consecutive_repeats: int = 0
    failed_streak: int = 0
    successful_streak: int = 0
    skill_prompt: str = ""
    mcp_tools: dict[str, Callable] = field(default_factory=dict)
    mcp_schemas: dict[str, dict] = field(default_factory=dict)
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    permission_ids: set[str] = field(default_factory=set)
    started_at: float = field(default_factory=time.monotonic)
    model_timeout: float = 125.0
    tool_timeout: float = 60.0
    max_tokens: int | None = None
    tool_output_spill_chars: int = 24000
    spill_writer: Callable[[str, str, str, str, int], dict[str, Any] | None] | None = None

    def __post_init__(self) -> None:
        # 直接构造上下文时也保证归档归属；fork 会显式保留外层运行 ID。
        if not self.log_run_id:
            self.log_run_id = self.run_id

    @classmethod
    def create(
        cls, guard: ContextGuard, *, session_id: str = "", task_id: str = "",
        model_timeout: float = 125.0, tool_timeout: float = 60.0,
        max_tokens: int | None = None, tool_output_spill_chars: int = 24000,
    ) -> "RunContext":
        run_id = "run_" + uuid.uuid4().hex[:12]
        return cls(
            run_id=run_id,
            log_run_id=run_id,
            session_id=session_id,
            task_id=task_id,
            guard=guard.fork(),
            model_timeout=max(1.0, float(model_timeout)),
            tool_timeout=max(1.0, float(tool_timeout)),
            max_tokens=max_tokens,
            tool_output_spill_chars=max(2000, int(tool_output_spill_chars)),
        )

    def fork(self) -> "RunContext":
        """为同一计划下的新步骤复制状态，共享外层取消信号与审批集合。"""
        return replace(
            self,
            run_id=f"{self.run_id}_step_{uuid.uuid4().hex[:6]}",
            guard=self.guard.fork() if self.guard else None,
            repeat_counter={}, last_action="", consecutive_repeats=0,
            failed_streak=0, successful_streak=0,
            started_at=time.monotonic(),
        )

    def cancel(self) -> None:
        self.cancelled.set()

    @property
    def is_cancelled(self) -> bool:
        return self.cancelled.is_set()

    def note_action(self, key: str, ok: bool) -> int:
        """只统计连续相同且失败/无进展的动作，成功读取不会累计。"""
        if key == self.last_action and not ok:
            self.consecutive_repeats += 1
        else:
            self.last_action = key
            self.consecutive_repeats = 1 if not ok else 0
        self.failed_streak = self.failed_streak + 1 if not ok else 0
        self.successful_streak = self.successful_streak + 1 if ok else 0
        return self.consecutive_repeats

    def status(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "log_run_id": self.log_run_id,
            "session_id": self.session_id,
            "task_id": self.task_id,
            "cancelled": self.is_cancelled,
            "pending_permissions": sorted(self.permission_ids),
            "elapsed_ms": int((time.monotonic() - self.started_at) * 1000),
        }


async def await_cancellable(awaitable: Awaitable[Any], ctx: RunContext) -> Any:
    """等待模型/MCP/工具调用，同时允许服务端显式取消。"""
    task = asyncio.ensure_future(awaitable)
    cancel_wait = asyncio.create_task(ctx.cancelled.wait())
    try:
        done, _ = await asyncio.wait({task, cancel_wait}, return_when=asyncio.FIRST_COMPLETED)
        if cancel_wait in done and ctx.is_cancelled:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            raise asyncio.CancelledError
        return await task
    finally:
        cancel_wait.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, cancel_wait, return_exceptions=True)
