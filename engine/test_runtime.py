"""运行上下文、工具可靠性与运行日志回归测试。

运行：python -m unittest engine.test_runtime -v
"""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from . import config
from .agent.loop import AgentLoop
from .agent.tools import ToolResult, stream_bash, tool_bash, tool_edit, validate_tool_args
from .context.manager import (
    ChatMessage,
    ContextGuard,
    ContextMode,
    ModelProfile,
    atomic_message_groups,
    keep_recent_groups,
)
from .runtime import RunContext, await_cancellable
from .runlog import read_spill, spill_tool_output
from .store import db


def tool_call(name: str, args: dict, call_id: str = "call_1") -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def response(content: str = "", calls: list[dict] | None = None) -> SimpleNamespace:
    return SimpleNamespace(content=content, tool_calls=calls or [], reasoning="", usage={})


class ScriptedAdapter:
    timeout = 5

    def __init__(self, responses: list[SimpleNamespace]):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def chat(self, messages, tools=None, **kwargs):
        self.calls.append({"messages": messages, "tools": tools or [], "kwargs": kwargs})
        if not self.responses:
            raise AssertionError("测试脚本没有足够的模型响应")
        return self.responses.pop(0)

    def parse_text_tool_call(self, content):
        return None


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for target, attribute, new_value in (
            (config, "SPILLS_DIR", self.root / "spills"),
            (config, "CONFIG_PATH", self.root / "config.json"),
            (db, "DB_PATH", self.root / "agent.db"),
        ):
            patcher = patch.object(target, attribute, new_value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.init_db()

    def guard(self) -> ContextGuard:
        return ContextGuard(
            ModelProfile("test-model", context_window=32768),
            ContextMode.LARGE,
            calibration_path=str(self.root / "calibration.json"),
        )

    def loop(self, adapter: ScriptedAdapter, max_steps: int = 6) -> AgentLoop:
        return AgentLoop(adapter, self.guard(), max_steps=max_steps)

    async def collect_shell(self, command: str, timeout: float,
                            cancel_event: asyncio.Event | None = None):
        lines: list[str] = []
        end = None
        async for kind, payload in stream_bash(command, timeout, cancel_event):
            if kind == "line":
                lines.append(str(payload))
            else:
                end = payload
        self.assertIsNotNone(end)
        return lines, end

    async def test_run_context_fork_shares_cancel_and_log_owner(self) -> None:
        root = RunContext.create(self.guard(), session_id="s1")
        root.note_action("read:same", False)
        step = root.fork()
        self.assertNotEqual(root.run_id, step.run_id)
        self.assertEqual(root.log_run_id, step.log_run_id)
        self.assertIs(root.cancelled, step.cancelled)
        self.assertIs(root.permission_ids, step.permission_ids)
        self.assertEqual(step.consecutive_repeats, 0)
        self.assertEqual(step.failed_streak, 0)
        root.cancel()
        self.assertTrue(step.is_cancelled)

    async def test_await_cancellable_stops_pending_task(self) -> None:
        ctx = RunContext.create(self.guard())
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def work():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        task = asyncio.create_task(await_cancellable(work(), ctx))
        await started.wait()
        ctx.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        self.assertTrue(stopped.is_set())

    async def test_model_timeout_returns_stable_error(self) -> None:
        class SlowAdapter(ScriptedAdapter):
            async def chat(self, messages, tools=None, **kwargs):
                await asyncio.sleep(0.2)
                return response("太晚")

        ctx = RunContext(run_id="run_model_timeout", guard=self.guard().fork(),
                         model_timeout=0.05)
        events = [event async for event in self.loop(SlowAdapter([])).run(
            "测试超时", [], run_context=ctx,
        )]
        self.assertEqual(events[-1].type, "error")
        self.assertEqual(events[-1].data["code"], "model_timeout")

    async def test_tool_timeout_returns_stable_error(self) -> None:
        adapter = ScriptedAdapter([
            response(calls=[tool_call("system_info", {})]),
            response("已处理超时"),
        ])
        ctx = RunContext(run_id="run_tool_timeout", guard=self.guard().fork(),
                         tool_timeout=0.05)

        def slow_tool(*args, **kwargs):
            time.sleep(0.2)
            return ToolResult("太晚")

        with patch("engine.agent.loop.execute_tool", side_effect=slow_tool):
            events = [event async for event in self.loop(adapter).run(
                "测试工具超时", [], tools=["system_info"], run_context=ctx,
            )]
        end = next(event for event in events if event.type == "tool_end")
        self.assertEqual(end.data["code"], "tool_timeout")

    async def test_session_lock_serializes_and_isolates_cancelled_waiter(self) -> None:
        with patch.object(db, "DB_PATH", self.root / "main-import.db"):
            main = importlib.import_module("engine.main")
        main._session_locks.clear()
        main._session_lock_users.clear()
        self.addCleanup(main._session_locks.clear)
        self.addCleanup(main._session_lock_users.clear)

        holder = await main._acquire_session_lock("same")
        waiter = asyncio.create_task(main._acquire_session_lock("same"))
        await asyncio.sleep(0.02)
        self.assertFalse(waiter.done())
        other = await main._acquire_session_lock("other")
        self.assertTrue(other.locked())
        main._release_session_lock("other")

        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertTrue(holder.locked(), "等待者取消不能释放持有者的锁")
        main._release_session_lock("same")
        self.assertNotIn("same", main._session_locks)

        first = await main._acquire_session_lock("same")
        second_task = asyncio.create_task(main._acquire_session_lock("same"))
        await asyncio.sleep(0.02)
        self.assertFalse(second_task.done())
        main._release_session_lock("same")
        second = await second_task
        self.assertTrue(second.locked())
        main._release_session_lock("same")
        self.assertIs(first, second, "已有等待者时应复用同一把锁，避免解锁对象错配")

    async def test_run_cancel_clears_permission_requests(self) -> None:
        with patch.object(db, "DB_PATH", self.root / "main-import.db"):
            main = importlib.import_module("engine.main")
        ctx = RunContext.create(self.guard())
        ctx.permission_ids.add("perm_1")
        main._active_runs[ctx.run_id] = ctx
        self.addCleanup(main._active_runs.pop, ctx.run_id, None)
        with patch.object(main.perm_mod.broker, "cancel") as cancel:
            result = await main.api_run_cancel(ctx.run_id)
        self.assertTrue(result["ok"])
        self.assertTrue(result["run"]["cancelled"])
        cancel.assert_called_once_with("perm_1")

    async def test_first_chat_message_creates_title_and_streams_response(self) -> None:
        with patch.object(db, "DB_PATH", self.root / "chat-import.db"):
            main = importlib.import_module("engine.main")
        main._session_locks.clear()
        main._session_lock_users.clear()
        main._active_runs.clear()
        self.addCleanup(main._session_locks.clear)
        self.addCleanup(main._session_lock_users.clear)
        self.addCleanup(main._active_runs.clear)
        guard = self.guard()
        adapter = SimpleNamespace(mode=ContextMode.LARGE, model_id="test-model",
                                  reasoning_setting="auto")

        async def fake_run(**kwargs):
            self.assertEqual(kwargs["user_input"], "你好")
            yield SimpleNamespace(type="done", data={"content": "你好，有什么可以帮你？"},
                                  to_sse=lambda: {"event": "done", "content": "你好，有什么可以帮你？"})

        agent = SimpleNamespace(guard=guard, run=fake_run)
        mcp = SimpleNamespace(tools={}, handlers=lambda: {}, schemas=lambda: {})
        with patch.object(main, "_agent", agent), \
                patch.object(main, "_adapter", adapter), \
                patch.object(main, "_profile", None), \
                patch.object(main.workspace_mod, "task_workspace", return_value=self.root), \
                patch.object(main, "get_mcp_manager", return_value=mcp), \
                patch.object(main.skill_mod, "discover_skills", return_value=[]), \
                patch.object(main.skill_mod, "enabled_skill_ids", return_value=[]):
            streaming = await main.api_chat({"session_id": "s_chat", "message": "你好"})
            chunks = [chunk async for chunk in streaming.body_iterator]

        self.assertIn('"event": "start"', chunks[0])
        self.assertIn("data: [DONE]\n\n", chunks)
        self.assertEqual(db.get_session("s_chat")["title"], "你好")
        self.assertEqual(db.get_messages("s_chat")[-1]["content"], "你好，有什么可以帮你？")
        self.assertNotIn("s_chat", main._session_locks)
        self.assertEqual(main._active_runs, {})

    async def test_plan_value_error_stream_ends_and_releases_lock(self) -> None:
        with patch.object(db, "DB_PATH", self.root / "main-import.db"):
            main = importlib.import_module("engine.main")
        from .plan import plan_manager

        main._session_locks.clear()
        main._session_lock_users.clear()
        main._active_runs.clear()
        self.addCleanup(main._session_locks.clear)
        self.addCleanup(main._session_lock_users.clear)
        self.addCleanup(main._active_runs.clear)
        view = {"status": "draft", "session_id": "s-plan", "task_id": ""}
        with patch.object(main, "_agent", SimpleNamespace(guard=self.guard())), \
                patch.object(main, "_adapter", object()), \
                patch.object(plan_manager, "view", return_value=view):
            streaming = await main.api_plan_execute("plan_missing")
            chunks = [chunk async for chunk in streaming.body_iterator]
        self.assertTrue(any('"event": "error"' in chunk for chunk in chunks))
        self.assertIn("data: [DONE]\n\n", chunks)
        self.assertNotIn("s-plan", main._session_locks)
        self.assertEqual(main._active_runs, {})

    async def test_plan_stream_disconnect_marks_building_plan_cancelled(self) -> None:
        with patch.object(db, "DB_PATH", self.root / "main-import.db"):
            main = importlib.import_module("engine.main")
        from .plan import plan_manager

        main._session_locks.clear()
        main._session_lock_users.clear()
        main._active_runs.clear()
        self.addCleanup(main._session_locks.clear)
        self.addCleanup(main._session_lock_users.clear)
        self.addCleanup(main._active_runs.clear)
        approved = {"status": "approved", "session_id": "s-plan", "task_id": "", "plan": {}}

        async def hanging_execute(*args, **kwargs):
            yield {"event": "plan_start", "plan_id": "plan_hanging"}
            await asyncio.Event().wait()

        with patch.object(main, "_agent", SimpleNamespace(guard=self.guard())), \
                patch.object(main, "_adapter", object()), \
                patch.object(plan_manager, "view", side_effect=[approved, {"status": "building"}]), \
                patch.object(plan_manager, "execute", side_effect=hanging_execute), \
                patch.object(main.db, "update_plan") as update:
            streaming = await main.api_plan_execute("plan_hanging")
            iterator = streaming.body_iterator
            await anext(iterator)
            await iterator.aclose()
        update.assert_any_call("plan_hanging", status="cancelled")
        self.assertNotIn("s-plan", main._session_locks)
        self.assertEqual(main._active_runs, {})

    async def test_plan_tool_whitelist_filters_unknown_and_empty(self) -> None:
        """R10 P0：模型声明的非法工具名必须被过滤；空列表降级为只读工具集，绝不再传 None。"""
        from .plan import _filter_tools, _normalize_plan, PlanningFailedError
        # 非法工具被丢弃
        self.assertEqual(_filter_tools(["read", "evil_tool", "bash"]), ["read", "bash"])
        # 空列表降级为只读工具集
        self.assertEqual(_filter_tools([]), list(("list_dir", "read", "grep", "system_info")))
        # None / 非列表都降级为只读
        self.assertEqual(_filter_tools(None), list(("list_dir", "read", "grep", "system_info")))
        # 严格模式：步骤 < 2 抛 PlanningFailedError
        with self.assertRaises(PlanningFailedError):
            _normalize_plan("目标", {"steps": [{"action": "a"}]}, "", strict=True)
        # 严格模式：action 空抛错
        with self.assertRaises(PlanningFailedError):
            _normalize_plan("目标", {"steps": [{"action": "a"}, {"title": ""}]}, "", strict=True)
        # 正常多步通过
        plan = _normalize_plan("目标", {
            "steps": [
                {"action": "读 main.py", "tools": ["read"]},
                {"action": "改 main.py", "tools": ["edit", "evil"], "risk": "high"},
            ]}, "", strict=True)
        self.assertEqual(plan["steps"][1]["tools"], ["edit"])
        self.assertEqual(plan["steps"][1]["risk"], "high")

    async def test_plan_execute_skips_already_done_steps(self) -> None:
        """R10 P0：断点恢复——上一次崩溃时已 done 的步骤不重复执行。"""
        from .plan import plan_manager
        plan_id = "plan_skip_test"
        # 直接造一个 SQLite 行：第 1 步已 done，第 2 步 pending
        db.create_plan(plan_id, "s-x", "", "目标", "text", {
            "goal": "目标",
            "steps": [
                {"id": 1, "title": "已完成", "action": "a", "tools": ["read"], "risk": "low",
                 "status": "done", "summary": "前一轮已完成"},
                {"id": 2, "title": "待执行", "action": "b", "tools": ["read"], "risk": "low",
                 "status": "pending"},
            ],
        })
        db.update_plan(plan_id, status="approved")

        called_steps: list[str] = []

        class FakeLoop:
            async def run(self, **kwargs):
                called_steps.append(kwargs["user_input"])
                yield SimpleNamespace(
                    type="token", data={"text": "ok"},
                    to_sse=lambda: {"event": "token", "text": "ok"},
                )
                yield SimpleNamespace(
                    type="done", data={"content": "ok"},
                    to_sse=lambda: {"event": "done", "content": "ok"},
                )

        chunks = [c async for c in plan_manager.execute(plan_id, FakeLoop(), adapter=None)]
        step_ends = [e for e in chunks if e.get("event") == "plan_step_end"]
        # 第 1 步应被跳过（skipped=True），第 2 步真的调 loop.run
        self.assertTrue(step_ends[0].get("skipped"))
        self.assertFalse(step_ends[1].get("skipped", False))
        self.assertEqual(len(called_steps), 1)
        self.assertIn("第 2", called_steps[0])

    async def test_plan_regenerate_snapshots_previous_version(self) -> None:
        """P2：regenerate 覆写前先把当前计划快照到 plan_versions。"""
        from .plan import plan_manager
        plan_id = "plan_snap_test"
        db.create_plan(plan_id, "s-x", "", "旧目标", "旧内容", {
            "goal": "旧目标", "steps": [{"id": 1, "title": "旧步骤", "action": "a",
                                          "tools": ["read"], "risk": "low", "status": "pending"}],
        })
        db.update_plan(plan_id, decision="approve", feedback="f1")

        # 直接调 snapshot 模拟 regenerate 前置动作
        v1 = db.snapshot_plan_version(plan_id)
        self.assertEqual(v1, 1)
        versions = db.list_plan_versions(plan_id)
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["goal"], "旧目标")
        self.assertEqual(versions[0]["decision"], "approve")

        # 再快照一次，版本号递增
        db.snapshot_plan_version(plan_id)
        versions = db.list_plan_versions(plan_id)
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[0]["version_no"], 2)  # DESC 排序，最新在前

    async def test_plan_step_events_are_recorded(self) -> None:
        """P2：execute() 每步都会写 plan_step_events 结构化日志。"""
        from .plan import plan_manager
        plan_id = "plan_events_test"
        db.create_plan(plan_id, "s-x", "", "目标", "text", {
            "goal": "目标",
            "steps": [
                {"id": 1, "title": "第一步", "action": "a", "tools": ["read"],
                 "risk": "low", "status": "pending"},
                {"id": 2, "title": "第二步", "action": "b", "tools": ["read"],
                 "risk": "low", "status": "pending"},
            ],
        })
        db.update_plan(plan_id, status="approved")

        class FakeLoop:
            async def run(self, **kwargs):
                yield SimpleNamespace(
                    type="token", data={"text": "ok"},
                    to_sse=lambda: {"event": "token", "text": "ok"},
                )
                yield SimpleNamespace(
                    type="done", data={"content": "ok"},
                    to_sse=lambda: {"event": "done", "content": "ok"},
                )

        chunks = [c async for c in plan_manager.execute(plan_id, FakeLoop(), adapter=None)]
        events = db.list_plan_step_events(plan_id)
        # 每步应有 step_start + step_end 两条，共 4 条
        step_starts = [e for e in events if e["event"] == "step_start"]
        step_ends = [e for e in events if e["event"] == "step_end"]
        self.assertEqual(len(step_starts), 2)
        self.assertEqual(len(step_ends), 2)
        # 两条 step_end 都应 ok=True，summary 非空
        self.assertTrue(all(e["ok"] for e in step_ends))
        self.assertTrue(all(e["summary"] for e in step_ends))

    async def test_tool_result_and_argument_validation(self) -> None:
        self.assertEqual(ToolResult("ok").code, "ok")
        self.assertEqual(ToolResult("bad", ok=False).code, "tool_error")
        self.assertIn("path", validate_tool_args("read", {}) or "")
        self.assertIsNone(validate_tool_args("read", {"path": "a.txt"}))

    async def test_edit_requires_unique_match_and_writes_atomically(self) -> None:
        path = self.root / "edit.txt"
        path.write_text("x x", encoding="utf-8")
        with patch.object(config, "get_workspace_dir", return_value=self.root):
            ambiguous = tool_edit("edit.txt", "x", "y")
            self.assertEqual(ambiguous.code, "ambiguous_match")
            self.assertEqual(path.read_text(encoding="utf-8"), "x x")
            edited = tool_edit("edit.txt", "x ", "y ")
        self.assertTrue(edited.ok)
        self.assertEqual(path.read_text(encoding="utf-8"), "y x")
        self.assertEqual(list(self.root.glob(".edit.txt.*.tmp")), [])

    async def test_atomic_message_groups_are_never_split(self) -> None:
        messages = [
            ChatMessage("user", "q"),
            ChatMessage("assistant", "", tool_calls=[tool_call("read", {"path": "a"})]),
            ChatMessage("tool", "data", tool_call_id="call_1", name="read"),
        ]
        self.assertEqual(atomic_message_groups(messages), [[0], [1, 2]])
        kept = keep_recent_groups(messages, 2)
        self.assertEqual([m.role for m in kept], ["assistant", "tool"])

    async def test_l4_fallback_only_narrows_after_repeated_failures(self) -> None:
        repeated = tool_call("read", {})
        adapter = ScriptedAdapter([response(calls=[repeated]) for _ in range(6)])
        events = [event async for event in self.loop(adapter).run(
            "读取文件", [], tools=["read", "list_dir"], single_tool_fallback=True,
        )]
        schema_counts = [len(call["tools"]) for call in adapter.calls]
        self.assertEqual(schema_counts[:4], [2, 2, 2, 2])
        self.assertEqual(schema_counts[-1], 1)
        self.assertTrue(any(event.data.get("code") == "invalid_arguments" for event in events))

    async def test_hallucinated_tool_is_blocked_before_execution(self) -> None:
        target = self.root / "must-not-exist.txt"
        adapter = ScriptedAdapter([
            response(calls=[tool_call("write", {"path": str(target), "content": "bad"})]),
            response("已停止"),
        ])
        events = [event async for event in self.loop(adapter).run(
            "尝试写入", [], tools=["read"],
        )]
        ends = [event for event in events if event.type == "tool_end"]
        self.assertEqual(len(ends), 1)
        self.assertEqual(ends[0].data["code"], "tool_not_allowed")
        self.assertFalse(target.exists())

    async def test_spill_preserves_full_output_and_run_ownership(self) -> None:
        content = "A" * 5000
        meta = spill_tool_output("run_owner", "read", "call_1", content, preview_chars=2000)
        self.assertIsNotNone(meta)
        spill_id = meta["spill_id"]
        self.assertEqual(meta["spill_chars"], len(content))
        self.assertLess(len(meta["_preview"]), 2300)
        self.assertEqual(read_spill(spill_id, "run_owner"), content)
        self.assertIsNone(read_spill(spill_id, "run_other"))

        short = "B" * 13000
        short_meta = spill_tool_output("run_owner", "read", "call_2", short)
        self.assertNotIn("已省略", short_meta["_preview"])
        self.assertEqual(read_spill(short_meta["spill_id"], "run_owner"), short)

        outside = self.root / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        with db.connect() as conn:
            conn.execute("UPDATE spills SET path=? WHERE id=?", (str(outside), spill_id))
        self.assertIsNone(read_spill(spill_id, "run_owner"))

    async def test_run_events_support_incremental_reads(self) -> None:
        first = db.add_run_event("run_1", "s1", "t1", "start", {"mode": "small"})
        second = db.add_run_event("run_1", "s1", "t1", "done", {"steps": 2})
        db.add_run_event("run_2", "s2", "t2", "start", {})
        events = db.list_run_events("run_1", after_id=first, limit=10)
        self.assertEqual([item["id"] for item in events], [second])
        self.assertEqual(events[0]["payload"], {"steps": 2})

    async def test_plan_step_spill_uses_outer_run_id(self) -> None:
        content = "BEGIN" + "X" * 5000 + "END"
        adapter = ScriptedAdapter([
            response(calls=[tool_call("system_info", {})]),
            response("完成"),
        ])
        root = RunContext.create(self.guard(), tool_output_spill_chars=2000)
        root.spill_writer = spill_tool_output
        step = root.fork()
        with patch("engine.agent.loop.execute_tool", return_value=ToolResult(content)):
            events = [event async for event in self.loop(adapter).run(
                "检查环境", [], tools=["system_info"], run_context=step,
            )]
        end = next(event for event in events if event.type == "tool_end")
        spill_id = end.data["meta"]["spill_id"]
        self.assertIsNotNone(db.get_spill(spill_id, root.run_id))
        self.assertIsNone(db.get_spill(spill_id, step.run_id))
        self.assertEqual(read_spill(spill_id, root.run_id), content)
        self.assertLess(len(end.data["content"]), len(content))

    async def test_subagent_cannot_execute_write_or_shell(self) -> None:
        target = self.root / "subagent-write.txt"
        adapter = ScriptedAdapter([
            response(calls=[tool_call("write", {"path": str(target), "content": "bad"})]),
            response("只读分析完成"),
            response("汇总完成"),
        ])
        from .agents import run_agents

        result = await run_agents("分析项目", ["code"], adapter, loop=self.loop(adapter))
        self.assertTrue(result["ok"])
        self.assertEqual(result["results"][0]["tools_used"], [])
        self.assertFalse(target.exists())
        offered = {item["function"]["name"] for item in adapter.calls[0]["tools"]}
        self.assertNotIn("write", offered)
        self.assertNotIn("bash", offered)

    @unittest.skipUnless(shutil.which("powershell"), "需要 PowerShell")
    async def test_shell_stream_keeps_full_output_and_failure_code(self) -> None:
        _, large = await self.collect_shell("Write-Output ('x' * 40000)", 10)
        self.assertTrue(large.ok)
        self.assertEqual(large.code, "ok")
        self.assertEqual(len(large.content), 40000)

        _, failed = await self.collect_shell("exit 7", 10)
        self.assertFalse(failed.ok)
        self.assertEqual(failed.code, "command_failed")
        self.assertEqual(failed.meta["code"], 7)

    @unittest.skipUnless(shutil.which("powershell"), "需要 PowerShell")
    async def test_shell_stream_timeout_and_cancel_terminate_quickly(self) -> None:
        started = time.monotonic()
        _, timed_out = await self.collect_shell("Start-Sleep -Seconds 10", 0.3)
        self.assertEqual(timed_out.code, "tool_timeout")
        self.assertLess(time.monotonic() - started, 4)

        cancel = asyncio.Event()
        asyncio.get_running_loop().call_later(0.2, cancel.set)
        started = time.monotonic()
        _, cancelled = await self.collect_shell("Start-Sleep -Seconds 10", 5, cancel)
        self.assertEqual(cancelled.code, "run_cancelled")
        self.assertLess(time.monotonic() - started, 4)

    @unittest.skipUnless(shutil.which("powershell"), "需要 PowerShell")
    async def test_sync_shell_fallback_responds_to_thread_cancel_event(self) -> None:
        stop = threading.Event()
        asyncio.get_running_loop().call_later(0.2, stop.set)
        started = time.monotonic()
        result = await asyncio.to_thread(tool_bash, "Start-Sleep -Seconds 10", 5, stop)
        self.assertEqual(result.code, "run_cancelled")
        self.assertLess(time.monotonic() - started, 4)

    async def test_async_subprocess_fallback_uses_requested_timeout_and_cancel(self) -> None:
        seen: dict[str, float] = {}

        def fake_tool_bash(command, timeout, cancel_event):
            seen["timeout"] = timeout
            cancel_event.wait(2)
            return ToolResult("生成已取消，命令已终止", ok=False, code="run_cancelled")

        cancel = asyncio.Event()
        with patch("engine.sandbox.try_spawn_restricted", return_value=(None, "")), \
                patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=NotImplementedError)), \
                patch("engine.agent.tools.tool_bash", side_effect=fake_tool_bash):
            task = asyncio.create_task(self.collect_shell("sleep 10", 2.5, cancel))
            await asyncio.sleep(0.05)
            cancel.set()
            _, result = await asyncio.wait_for(task, 2)
        self.assertEqual(seen["timeout"], 2.5)
        self.assertEqual(result.code, "run_cancelled")


class UpgradeTests(unittest.IsolatedAsyncioTestCase):
    """R17 交互卡 / R18 工作流模板 / R19 用户画像回归。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for target, attribute, new_value in (
            (config, "SPILLS_DIR", self.root / "spills"),
            (config, "CONFIG_PATH", self.root / "config.json"),
            (db, "DB_PATH", self.root / "agent.db"),
        ):
            patcher = patch.object(target, attribute, new_value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.init_db()

    def guard(self) -> ContextGuard:
        return ContextGuard(
            ModelProfile("test-model", context_window=32768),
            ContextMode.LARGE,
            calibration_path=str(self.root / "calibration.json"),
        )

    # ---------- R17 交互卡 ----------
    async def _drive_ask_user(self, decision: str, cancelled: bool = False):
        from . import permission as perm_mod
        perm_mod.interaction_broker._pending.clear()
        adapter = ScriptedAdapter([
            response(calls=[tool_call("ask_user", {
                "question": "采用知识库内容 A 还是自定义 B？",
                "options": ["A", "B"], "allow_input": True, "context": "原文片段…",
            })]),
            response(content="收到，继续。"),
        ])
        loop = AgentLoop(
            adapter, self.guard(), max_steps=4,
            interaction_wait=perm_mod.interaction_broker.wait,
            interaction_register=perm_mod.interaction_broker.create,
        )
        events = []

        async def run():
            async for ev in loop.run("帮我填表", []):
                events.append(ev)

        task = asyncio.create_task(run())
        for _ in range(200):
            if perm_mod.interaction_broker._pending:
                break
            await asyncio.sleep(0.01)
        pending = list(perm_mod.interaction_broker._pending)
        self.assertTrue(pending, "ask_user 应当挂起等待答复")
        perm_mod.interaction_broker.decide(pending[0], decision, None, cancelled)
        await asyncio.wait_for(task, 5)
        return events

    async def test_ask_user_returns_user_choice(self) -> None:
        events = await self._drive_ask_user("A")
        types = [e.type for e in events]
        self.assertIn("interaction_request", types)
        ends = [e for e in events if e.type == "tool_end" and e.data.get("name") == "ask_user"]
        self.assertTrue(ends)
        self.assertTrue(ends[-1].data.get("ok"))
        self.assertIn('"choice": "A"', ends[-1].data.get("content", ""))
        # 交互卡事件必须带完整问题与选项
        req = next(e for e in events if e.type == "interaction_request")
        self.assertEqual(req.data.get("options"), ["A", "B"])
        self.assertEqual(req.data.get("context"), "原文片段…")

    async def test_ask_user_cancel_returns_cancelled(self) -> None:
        events = await self._drive_ask_user("", cancelled=True)
        ends = [e for e in events if e.type == "tool_end" and e.data.get("name") == "ask_user"]
        self.assertTrue(ends)
        self.assertFalse(ends[-1].data.get("ok"))
        self.assertIn("cancelled", ends[-1].data.get("content", ""))
        # 取消后模型仍能继续（不抛错）
        self.assertEqual([e.type for e in events].count("interaction_request"), 1)

    # ---------- R18 工作流模板 ----------
    async def test_workflow_discover_and_plan_whitelist(self) -> None:
        from . import workflows as wf_mod
        from .plan import _filter_tools, _normalize_plan
        wdir = self.root / "wf"
        wdir.mkdir()
        (wdir / "demo.yaml").write_text(
            "name: 演示\n"
            "trigger_keywords: ['演示']\n"
            "steps_hint:\n"
            "  - title: 读文件\n    action: 读取目标\n    tools: [read]\n"
            "  - title: 写文件\n    action: 写入目标\n    tools: [edit, bash]\n"
            "tools_whitelist: [read, edit]\n",
            encoding="utf-8",
        )
        patcher = patch.object(wf_mod, "BUILTIN_DIR", wdir)
        patcher.start()
        self.addCleanup(patcher.stop)
        items = wf_mod.discover()
        self.assertEqual(items[0]["name"], "演示")
        self.assertIsNotNone(wf_mod.match("帮我做个演示"))
        # 模板白名单作为强约束：bash 被剔除
        self.assertEqual(_filter_tools(["read", "edit", "bash"], {"read", "edit"}), ["read", "edit"])
        plan = _normalize_plan("目标", {"steps": [
            {"title": "a", "action": "读", "tools": ["read", "bash"]},
            {"title": "b", "action": "写", "tools": ["edit"]},
        ]}, "", strict=True, tool_whitelist={"read", "edit"}, workflow_id="demo")
        self.assertEqual(plan["workflow_id"], "demo")
        self.assertEqual(plan["steps"][0]["tools"], ["read"])

    # ---------- R19 用户画像 ----------
    async def test_user_persona_manual_lock_and_conflict_threshold(self) -> None:
        from . import user_persona as up
        patcher = patch.object(up, "PROFILE_PATH", self.root / "profile" / "user_profile.json")
        patcher.start()
        self.addCleanup(patcher.stop)

        # 手工锁定后自动提炼不覆盖
        up.manual_update({"identity": {"称呼我为": "张工"}})
        up.merge_distilled({"identity": {"称呼我为": "老王"}})
        self.assertEqual(up.load()["identity"]["称呼我为"], "张工")
        self.assertIn("identity.称呼我为", up.load()["manual_fields"])

        # 偏好冲突：累计到阈值才替换
        up.merge_distilled({"preferences": [{"key": "代码风格", "value": "简洁"}]})
        self.assertEqual(up.load()["preferences"][0]["count"], 1)
        for _ in range(2):
            up.merge_distilled({"preferences": [{"key": "代码风格", "value": "详细"}]})
        self.assertEqual(up.load()["preferences"][0]["value"], "简洁")  # 未达阈值
        up.merge_distilled({"preferences": [{"key": "代码风格", "value": "详细"}]})
        item = up.load()["preferences"][0]
        self.assertEqual(item["value"], "详细")
        self.assertEqual(item["count"], 1)

        # 关闭自动提炼后不再写入
        up.manual_update({"auto_distill": False})
        up.merge_distilled({"roles": [{"role": "银行开发者"}]})
        self.assertFalse(up.load()["roles"])

        # 注入提示随画像变化
        up.manual_update({"auto_distill": True})
        self.assertIn("张工", up.to_prompt())

    async def test_user_persona_empty_not_injected(self) -> None:
        from . import user_persona as up
        patcher = patch.object(up, "PROFILE_PATH", self.root / "profile" / "user_profile.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(up.to_prompt(), "")


if __name__ == "__main__":
    unittest.main()
