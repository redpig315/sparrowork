"""浏览器会话管理（Browser Agent）。

设计要点：
- async_playwright（与 AgentLoop 同一事件循环，不用 sync API 套线程池）。
- 会话按 task_id / session_id 隔离；同 key 复用，避免反复开浏览器。
- 登录态持久化：context.storage_state() 落 data/browser_state/{key}.json，
  下次同任务自动加载，免重复登录。
- 默认 headed 可见窗口（用户能看着 agent 操作），可用参数切 headless。
- 取消联动：RunContext.is_cancelled 时关闭 page，复用现有 await_cancellable 模式。

@author xiuca
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import config

STATE_DIR: Path = config.DATA_DIR / "browser_state"


@dataclass
class BrowserSession:
    key: str
    pw: Any = None            # playwright async 实例
    browser: Any = None        # Browser
    context: Any = None       # BrowserContext
    page: Any = None          # Page
    visible: bool = True
    closed: bool = False

    def state_file(self) -> Path:
        return STATE_DIR / f"{self.key}.json"


class BrowserSessionManager:
    """单例会话池。"""

    def __init__(self) -> None:
        self._sessions: dict[str, BrowserSession] = {}
        self._lock = asyncio.Lock()
        self._available: bool | None = None  # None = 未探测

    # ---------- 可用性探测 ----------
    def is_available(self) -> bool:
        if self._available is not None:
            return self._available
        try:
            from playwright.async_api import async_playwright  # noqa: F401
            self._available = True
        except Exception:
            self._available = False
        return self._available

    # ---------- 会话生命周期 ----------
    async def start(self, key: str, visible: bool = True) -> BrowserSession:
        async with self._lock:
            existing = self._sessions.get(key)
            if existing and not existing.closed and existing.page and not existing.page.is_closed():
                return existing
            if existing:
                await self._cleanup(existing)

            from playwright.async_api import async_playwright
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            pw = await async_playwright().start()
            # 内网离线装不了 Chromium：优先驱动系统 Edge / Chrome，都没有才试内置
            # Chromium（此时多半未下载，报错信息明确引导用户装浏览器）。
            browser = None
            last_err: Exception | None = None
            for channel in ("msedge", "chrome", None):
                try:
                    if channel:
                        browser = await pw.chromium.launch(channel=channel,
                                                           headless=not visible)
                    else:
                        browser = await pw.chromium.launch(headless=not visible)
                    break
                except Exception as e:  # noqa: PERF203 逐通道降级
                    last_err = e
            if browser is None:
                try:
                    await pw.stop()
                except Exception:
                    pass
                raise RuntimeError(
                    "未能启动浏览器：未找到可用的 Edge/Chrome，内置 Chromium 也未安装。"
                    f"请安装 Microsoft Edge 或 Google Chrome 后重试。（{last_err}）"
                )

            state_file = STATE_DIR / f"{key}.json"
            context_kwargs: dict[str, Any] = {}
            if state_file.exists():
                try:
                    context_kwargs["storage_state"] = str(state_file)
                except Exception:
                    pass
            context = await browser.new_context(**context_kwargs)
            page = await context.new_page()

            sess = BrowserSession(key=key, pw=pw, browser=browser, context=context,
                                  page=page, visible=visible)
            self._sessions[key] = sess
            return sess

    async def stop(self, key: str) -> bool:
        async with self._lock:
            sess = self._sessions.pop(key, None)
            if sess is None:
                return False
            await self._cleanup(sess)
            return True

    async def stop_all(self) -> None:
        async with self._lock:
            for sess in list(self._sessions.values()):
                await self._cleanup(sess)
            self._sessions.clear()

    async def _cleanup(self, sess: BrowserSession) -> None:
        sess.closed = True
        # 落登录态
        try:
            if sess.context:
                await sess.context.storage_state(path=str(sess.state_file()))
        except Exception:
            pass
        for obj in (sess.page, sess.context, sess.browser):
            try:
                if obj and not obj.is_closed():
                    await obj.close()
            except Exception:
                pass
        try:
            if sess.pw:
                await sess.pw.stop()
        except Exception:
            pass

    def get(self, key: str) -> BrowserSession | None:
        sess = self._sessions.get(key)
        if sess and not sess.closed and sess.page and not sess.page.is_closed():
            return sess
        return None

    def active_keys(self) -> list[str]:
        return [k for k, s in self._sessions.items() if not s.closed]


# 全局单例
manager = BrowserSessionManager()


def resolve_key(task_id: str = "", session_id: str = "") -> str:
    """会话归属：优先 task，否则 session。"""
    return task_id or session_id or "default"
