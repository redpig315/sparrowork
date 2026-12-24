"""Browser Agent 子系统：会话管理 + 工具注册。"""
from .session import manager, resolve_key
from .tools import register_browser_tools, run_browser_tool

__all__ = ["manager", "resolve_key", "register_browser_tools", "run_browser_tool"]
