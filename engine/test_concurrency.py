"""S3/S4 并发与断连回归测试。

运行：python -m unittest engine.test_concurrency -v

覆盖：
- S3 计划并发执行锁：只允许 approved → building 的单次转移；第二个执行请求被拒；
  building 只允许同一执行令牌重入；审批后重试（regenerate → approve）流程仍可用。
- S4 断连后的会话锁与事件队列：客户端断开后运行继续，会话锁保留到 producer 结束；
  有界队列在消费者断开/队列满时丢弃事件（事件本身已由 pack 落库 run_events）。
"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import config
from .plan import plan_manager
from .store import db


def _make_plan(plan_id: str = "plan_t", steps: int = 1, status: str = "approved") -> str:
    plan = {
        "goal": "测试目标",
        "steps": [
            {"id": i, "title": f"步骤{i}", "action": f"执行{i}", "tools": ["read"],
             "risk": "low", "status": "pending"}
            for i in range(1, steps + 1)
        ],
        "risks": [],
        "files": [],
        "explore": "",
    }
    db.create_plan(plan_id, "s_test", "task_default", "测试目标", "目标：测试目标", plan)
    db.update_plan(plan_id, status=status)
    return plan_id


async def _drain(gen) -> list[dict]:
    out: list[dict] = []
    async for ev in gen:
        out.append(ev)
    return out


class GatedLoop:
    """第一步产出 token 后挂起，直到 release 被 set，用于制造"执行中"窗口。"""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def run(self, **kwargs):
        from .agent.loop import AgentEvent

        yield AgentEvent("token", {"text": "本步完成"})
        self.entered.set()
        await self.release.wait()
        yield AgentEvent("done", {"content": "本步完成"})


class PlanBuildLockTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.object(db, "DB_PATH", Path(self.temp.name) / "agent.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        db.init_db()
        self.addCleanup(plan_manager._build_locks.clear)
        self.addCleanup(plan_manager._build_tokens.clear)

    async def test_only_approved_plan_can_execute(self) -> None:
        plan_id = _make_plan(status="awaiting_approval")
        with self.assertRaises(ValueError):
            await _drain(plan_manager.execute(plan_id, GatedLoop(), None))
        # 未获批准时状态不能被收尾逻辑改写
        self.assertEqual(db.get_plan(plan_id)["status"], "awaiting_approval")
        # 锁不能泄漏：失败后同一计划仍可被正常审批
        self.assertNotIn(plan_id, plan_manager._build_locks)

    async def test_second_concurrent_execute_is_rejected(self) -> None:
        plan_id = _make_plan(steps=1)
        loop = GatedLoop()
        first = asyncio.create_task(_drain(plan_manager.execute(plan_id, loop, None)))
        await asyncio.wait_for(loop.entered.wait(), timeout=3)
        self.assertEqual(db.get_plan(plan_id)["status"], "building")

        with self.assertRaises(ValueError) as ctx:
            await _drain(plan_manager.execute(plan_id, GatedLoop(), None))
        self.assertIn("正在执行中", str(ctx.exception))

        loop.release.set()
        events = await asyncio.wait_for(first, timeout=3)
        self.assertEqual(events[-1]["event"], "plan_done")
        self.assertEqual(db.get_plan(plan_id)["status"], "done")

    async def test_building_requires_same_token_to_reenter(self) -> None:
        plan_id = _make_plan(status="building")
        with self.assertRaises(ValueError) as ctx:
            await _drain(plan_manager.execute(plan_id, GatedLoop(), None))
        self.assertIn("重新规划", str(ctx.exception))
        self.assertEqual(db.get_plan(plan_id)["status"], "building")

        # 同一执行令牌才允许从 building 重入
        plan_manager._build_tokens[plan_id] = "tok"
        loop = GatedLoop()
        loop.release.set()
        events = await _drain(
            plan_manager.execute(plan_id, loop, None, build_token="tok"))
        self.assertEqual(events[0]["event"], "plan_start")
        self.assertEqual(db.get_plan(plan_id)["status"], "done")
        self.assertNotIn(plan_id, plan_manager._build_tokens)

    async def test_rerun_after_done_is_rejected(self) -> None:
        plan_id = _make_plan(steps=1)
        loop = GatedLoop()
        loop.release.set()
        await _drain(plan_manager.execute(plan_id, loop, None))
        self.assertEqual(db.get_plan(plan_id)["status"], "done")

        with self.assertRaises(ValueError):
            await _drain(plan_manager.execute(plan_id, GatedLoop(), None))

    async def test_approve_retry_flow_still_works(self) -> None:
        """失败后重新规划 → 审批 → 再执行，原流程不受影响。"""
        plan_id = _make_plan(steps=1)
        db.update_plan(plan_id, status="failed")
        with self.assertRaises(ValueError):
            plan_manager.decide(plan_id, "approve")  # failed 不可直接批准

        db.update_plan(plan_id, status="awaiting_approval")
        self.assertEqual(plan_manager.decide(plan_id, "approve")["status"], "approved")
        loop = GatedLoop()
        loop.release.set()
        await _drain(plan_manager.execute(plan_id, loop, None))
        self.assertEqual(db.get_plan(plan_id)["status"], "done")


class _FakeAdapter:
    """替身 ModelAdapter：只提供 _prepare_chat 读取的字段。"""

    mode = None  # 测试中赋值为 ContextMode.SMALL
    reasoning_setting = "off"
    model_id = "fake-model"
    small_budget = 16000
    timeout = 5


class _FakeAgent:
    """替身 AgentLoop：只实现 _prepare_chat 需要的最小面（guard / run）。"""

    def __init__(self, guard, tokens: int = 6, delay: float = 0.03,
                 crash_after: int | None = None) -> None:
        self.guard = guard
        self.tokens = tokens
        self.delay = delay
        self.crash_after = crash_after
        self.finished = asyncio.Event()

    async def run(self, **kwargs):
        from .agent.loop import AgentEvent

        for i in range(self.tokens):
            if self.crash_after is not None and i >= self.crash_after:
                raise RuntimeError("模型连接中断（测试注入）")
            await asyncio.sleep(self.delay)
            yield AgentEvent("token", {"text": f"片段{i}"})
        self.finished.set()
        yield AgentEvent("done", {"content": "".join(f"片段{i}" for i in range(self.tokens)),
                                 "usage": {"prompt_tokens": 12, "completion_tokens": 6}})


class SseEventQueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name) / "data"
        for target, attribute, value in (
            (config, "DATA_DIR", root),
            (config, "DOCS_DIR", root / "docs"),
            (config, "WORKSPACE_DIR", root / "workspace"),
            (config, "SESSIONS_DIR", root / "sessions"),
            (config, "SPILLS_DIR", root / "spills"),
            (config, "CALIBRATION_PATH", root / "budget_calibration.json"),
            (config, "API_TOKEN_PATH", root / "engine_token"),
            (config, "CONFIG_PATH", root / "config.json"),
            (config, "DB_PATH", root / "agent.db"),
            (db, "DB_PATH", root / "agent.db"),
        ):
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # 延迟导入：避免用真实 data 目录初始化引擎
        from . import main as engine_main

        db.init_db()  # 每个用例的临时库都要建表（模块级 init_db 只跑过一次）
        self.main = engine_main
        self.Queue = engine_main.SseEventQueue

    async def test_bounded_queue_drops_when_full(self) -> None:
        q = self.Queue(maxsize=3)
        for i in range(10):
            q.put(f"c{i}")
        self.assertLessEqual(q.qsize(), 3)
        self.assertEqual(q.dropped, 7)
        self.assertEqual(await q.get(), "c0")

    async def test_finish_sentinel_survives_full_queue(self) -> None:
        q = self.Queue(maxsize=2)
        q.put("a")
        q.put("b")
        q.finish()  # 队列满：丢最旧一条后写入哨兵
        self.assertEqual(q.qsize(), 2)
        self.assertEqual(await q.get(), "b")
        self.assertIsNone(await q.get())

    async def test_consumer_gone_stops_enqueue(self) -> None:
        q = self.Queue(maxsize=4)
        q.put("a")
        q.put("b")
        q.close_consumer()
        self.assertEqual(q.qsize(), 0)
        self.assertFalse(q.put("c"))
        self.assertTrue(q.consumer_gone)
        self.assertEqual(q.dropped, 1)
        q.finish()  # 消费者已断开：不再写入哨兵
        self.assertEqual(q.qsize(), 0)

    async def test_disconnect_keeps_lock_until_producer_finishes(self) -> None:
        from .context.manager import ContextGuard, ContextMode, ModelProfile

        self.main._adapter = _FakeAdapter()
        self.main._adapter.mode = ContextMode.SMALL
        guard = ContextGuard(ModelProfile(model_id="fake-model"), ContextMode.SMALL)
        agent = _FakeAgent(guard)
        self.main._agent = agent
        self.addCleanup(setattr, self.main, "_agent", None)
        self.addCleanup(setattr, self.main, "_adapter", None)

        sid = "s_disconnect"
        resp = await self.main.api_chat({"session_id": sid, "message": "你好"})
        it = resp.body_iterator
        first = await it.__anext__()
        self.assertIn("start", first)

        # 模拟客户端断开
        await it.aclose()

        # 运行继续，且会话锁仍被持有（不能被提前释放）
        self.assertIn(sid, self.main._session_locks)
        self.assertFalse(agent.finished.is_set())
        await asyncio.wait_for(agent.finished.wait(), timeout=5)

        # producer 结束后才会释放锁，并把助手消息落库
        for _ in range(100):
            if sid not in self.main._session_locks:
                break
            await asyncio.sleep(0.02)
        self.assertNotIn(sid, self.main._session_locks)
        msgs = db.get_messages(sid)
        self.assertTrue(any(m["role"] == "assistant" and m["content"] for m in msgs))

    async def test_run_error_is_persisted_and_streamed(self) -> None:
        """运行异常时 error 事件必须既下发又落库（producer 异常分支）。"""
        from .context.manager import ContextGuard, ContextMode, ModelProfile

        self.main._adapter = _FakeAdapter()
        self.main._adapter.mode = ContextMode.SMALL
        guard = ContextGuard(ModelProfile(model_id="fake-model"), ContextMode.SMALL)
        agent = _FakeAgent(guard, tokens=3, delay=0.01, crash_after=1)
        self.main._agent = agent
        self.addCleanup(setattr, self.main, "_agent", None)
        self.addCleanup(setattr, self.main, "_adapter", None)

        sid = "s_run_error"
        resp = await self.main.api_chat({"session_id": sid, "message": "你好"})
        chunks = [chunk async for chunk in resp.body_iterator]
        self.assertTrue(chunks)
        self.assertIn("error", chunks[-1])
        self.assertIn("模型连接中断", chunks[-1])

        run_ids = [r["run_id"] for r in db.list_runs(sid)]
        self.assertTrue(run_ids)
        events = db.list_run_events(run_ids[0], limit=200)
        self.assertTrue(any(e["event"] == "error" for e in events))


if __name__ == "__main__":
    unittest.main(verbosity=2)
