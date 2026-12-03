"""MCP 服务接入（最小可用闭环）。

支持两种传输：
- stdio：本地进程，command + args，通过 JSON-RPC 2.0 换行协议通信
- http：OpenAI 兼容之外的标准 MCP Streamable HTTP（POST JSON-RPC）

流程：initialize → tools/list → 把工具转成 OpenAI function schema 注入模型 →
模型调用时 tools/call 执行并把结果回灌。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from . import config
from .agent.tools import ToolResult

PROTOCOL_VERSION = "2024-11-05"


@dataclass
class MCPTool:
    server: str
    name: str
    description: str
    input_schema: dict
    full_name: str = ""

    def __post_init__(self):
        self.full_name = f"{self.server}__{self.name}"

    def to_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.full_name,
                "description": f"[{self.server}] {self.description}",
                "parameters": self.input_schema,
            },
        }


class StdioClient:
    def __init__(self, server_id: str, cmd: list[str], env: dict | None = None):
        self.server_id = server_id
        self.cmd = cmd
        self.env = {**os.environ, **(env or {})}
        self.proc: asyncio.subprocess.Process | None = None
        self._id = 0
        self._lock = asyncio.Lock()

    async def start(self):
        if self.proc and self.proc.returncode is None:
            return
        self.proc = await asyncio.create_subprocess_exec(
            *self.cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(config.ROOT),
            env=self.env,
            **({"creationflags": 0x08000000} if os.name == "nt" else {}),  # CREATE_NO_WINDOW
        )

    async def stop(self):
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), timeout=3)
            except Exception:
                self.proc.kill()

    async def request(self, method: str, params: dict | None = None, timeout: float = 20) -> dict:
        await self.start()
        assert self.proc and self.proc.stdin and self.proc.stdout
        async with self._lock:
            self._id += 1
            rid = self._id
            payload = {"jsonrpc": "2.0", "id": rid, "method": method}
            if params is not None:
                payload["params"] = params
            self.proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            await self.proc.stdin.drain()
            try:
                while True:
                    line = await asyncio.wait_for(self.proc.stdout.readline(), timeout=timeout)
                    if not line:
                        raise RuntimeError("MCP 进程已退出：\n" + (await self.proc.stderr.read()).decode("utf-8", "ignore")[:500])
                    msg = json.loads(line.decode("utf-8", "ignore"))
                    if msg.get("id") == rid:
                        if "error" in msg:
                            raise RuntimeError(f"MCP 错误：{msg['error']}")
                        return msg.get("result", {})
            except asyncio.TimeoutError:
                raise RuntimeError(f"MCP 请求超时：{method}")

    async def notify(self, method: str, params: dict | None = None) -> None:
        """发送 JSON-RPC 通知（无 id、不等待响应）。"""
        await self.start()
        if not (self.proc and self.proc.stdin):
            return
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        async with self._lock:
            self.proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            await self.proc.stdin.drain()


class HttpClient:
    """MCP Streamable HTTP：POST JSON-RPC，兼容只返回 JSON 或 SSE 流的服务。"""

    def __init__(self, server_id: str, url: str, headers: dict | None = None):
        self.server_id = server_id
        self.url = url
        self.headers = headers or {}
        self._id = 0
        self._client = httpx.AsyncClient(timeout=30, headers=self.headers)

    async def stop(self):
        await self._client.aclose()

    async def request(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        self._id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            payload["params"] = params
        resp = await self._client.post(
            self.url, json=payload,
            headers={**self.headers, "Accept": "application/json, text/event-stream"},
        )
        resp.raise_for_status()
        text = resp.text.strip()
        # SSE：逐行找 data: 的 JSON-RPC 响应
        if "data:" in text or text.startswith("event:"):
            for line in text.splitlines():
                if line.startswith("data:"):
                    try:
                        msg = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    if msg.get("id") == self._id:
                        if "error" in msg:
                            raise RuntimeError(f"MCP 错误：{msg['error']}")
                        return msg.get("result", {})
            raise RuntimeError("MCP SSE 响应中未找到对应请求 id")
        msg = json.loads(text)
        if "error" in msg:
            raise RuntimeError(f"MCP 错误：{msg['error']}")
        return msg.get("result", {})

    async def notify(self, method: str, params: dict | None = None) -> None:
        """发送 JSON-RPC 通知（无 id）。Streamable HTTP 服务器通常返回 202/空体。"""
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        try:
            resp = await self._client.post(
                self.url, json=payload,
                headers={**self.headers, "Accept": "application/json, text/event-stream"},
            )
            resp.raise_for_status()
        except Exception:
            pass  # 通知失败不应阻断连接流程


class MCPManager:
    """管理所有已配置 MCP 服务的连接与工具。"""

    def __init__(self):
        self.clients: dict[str, StdioClient | HttpClient] = {}
        self.tools: dict[str, MCPTool] = {}
        self.errors: dict[str, str] = {}

    async def close_all(self):
        for c in self.clients.values():
            try:
                await c.stop()
            except Exception:
                pass
        self.clients.clear()
        self.tools.clear()

    async def connect_all(self) -> dict[str, list[MCPTool]]:
        """按配置连接所有启用的服务并拉取工具列表。"""
        await self.close_all()
        cfg = (config.load_config().get("extensions") or {}).get("mcp") or {}
        servers = cfg.get("servers") or {}
        result: dict[str, list[MCPTool]] = {}
        for sid, scfg in servers.items():
            if scfg.get("enabled") is False:
                continue
            try:
                transport = scfg.get("transport") or ("http" if scfg.get("url") else "stdio")
                if transport == "http":
                    client: StdioClient | HttpClient = HttpClient(sid, scfg["url"], scfg.get("headers"))
                else:
                    cmd = scfg.get("command") or ""
                    if not cmd:
                        raise RuntimeError("stdio 服务缺少 command")
                    client = StdioClient(sid, [cmd] + list(scfg.get("args") or []), scfg.get("env"))
                await client.request("initialize", {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "sparrowwork", "version": "0.1"},
                })
                # initialize 后按规范发送 initialized 通知（无 id、不等待响应）
                try:
                    await client.notify("notifications/initialized")
                except Exception:
                    pass
                listing = await client.request("tools/list", {})
                tools = []
                for t in listing.get("tools", []):
                    mt = MCPTool(
                        server=sid,
                        name=t.get("name", ""),
                        description=t.get("description", ""),
                        input_schema=t.get("inputSchema") or {"type": "object", "properties": {}},
                    )
                    self.tools[mt.full_name] = mt
                    tools.append(mt)
                self.clients[sid] = client
                result[sid] = tools
                self.errors.pop(sid, None)
            except Exception as e:
                self.errors[sid] = str(e)
                result[sid] = []
        return result

    async def call(self, full_name: str, args: dict) -> ToolResult:
        tool = self.tools.get(full_name)
        if not tool:
            return ToolResult(f"未知 MCP 工具：{full_name}", ok=False)
        client = self.clients.get(tool.server)
        if not client:
            return ToolResult(f"MCP 服务未连接：{tool.server}", ok=False)
        try:
            res = await client.request("tools/call", {"name": tool.name, "arguments": args}, timeout=60)
            parts = []
            for c in res.get("content", []):
                if isinstance(c, dict) and c.get("type") == "text":
                    parts.append(c.get("text", ""))
                else:
                    parts.append(str(c))
            ok = not res.get("isError", False)
            return ToolResult("\n".join(parts)[:30000], ok=ok, meta={"server": tool.server, "tool": tool.name})
        except Exception as e:
            return ToolResult(f"MCP 调用失败：{e}", ok=False)

    def schemas(self) -> dict[str, dict]:
        return {t.full_name: t.to_schema() for t in self.tools.values()}

    def handlers(self) -> dict[str, Any]:
        """返回供 AgentLoop 注册的可调用 dict（async 调用桥接为同步 ToolResult）。"""
        # AgentLoop 期望同步可调用；这里用 asyncio.run 在事件循环中会冲突，
        # 因此直接返回 async 函数，AgentLoop 的调用点需 await —— 见 loop.py 的 MCP 分支。
        return {name: (lambda args, n=name: self.call(n, args)) for name in self.tools}


_mcp_manager: MCPManager | None = None


def get_mcp_manager() -> MCPManager:
    global _mcp_manager
    if _mcp_manager is None:
        _mcp_manager = MCPManager()
    return _mcp_manager
