"""本地小模型 Code Agent — P0 主服务。

启动：python -m uvicorn engine.main:app --host 127.0.0.1 --port 8765
或：  python engine/main.py
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import httpx

# 支持 python engine/main.py 直接启动
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "engine"

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from . import config
from . import permission as perm_mod
from . import workspace as workspace_mod
from .agent.loop import AgentLoop, AgentEvent
from .context.manager import (
    ChatMessage, ContextGuard, ContextMode, ModelProfile, ReasoningMode,
)
from .docs.ir import DocumentIR, OutlineNode
from .docs.parser import parse_document
from .models.adapter import ModelAdapter
from .runtime import RunContext
from .runlog import read_spill, spill_tool_output
from .store import db
from .userprofile import build_profile
from . import user_persona as persona_mod
from . import workflows as workflow_mod
from . import skills as skill_mod
from . import experts as expert_mod
from .mcp import get_mcp_manager

config.ensure_dirs()
config.get_api_token()
db.init_db()

# Mock 路由必须在 import 时挂载（uvicorn 直接导入 app 场景）
# 是否生效由 mock.py 内部开关控制；正常使用时 /v1/* 不会被调用
from .models import mock as _mock_module

app = FastAPI(title="SparrowWork Engine", version="0.1.0")
ALLOWED_ORIGINS = {
    "tauri://localhost", "http://tauri.localhost",
    "http://localhost:5173", "http://127.0.0.1:5173",
}
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ALLOWED_ORIGINS),
    allow_methods=["*"],
    allow_headers=["*"],
)


class LocalAccessMiddleware(BaseHTTPMiddleware):
    """Chrome/Edge(WebView2) 的 Private Network Access 策略要求：

    从 http://tauri.localhost 向 127.0.0.1 发起的跨源请求，预检响应必须带
    `Access-Control-Allow-Private-Network: true`，否则浏览器直接抛
    "Failed to fetch"（即使引擎健康、普通 CORS 全通过）。
    本中间件在 CORS 之外再补这个头；后 add 的中间件在最外层，
    可覆盖 CORSMiddleware 短路返回的预检响应。
    """

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        host = request.headers.get("host", "").split(":", 1)[0].lower()
        origin = request.headers.get("origin")
        if host not in ("127.0.0.1", "localhost", "tauri.localhost"):
            return JSONResponse({"detail": "仅允许本机访问"}, status_code=403)
        if origin and origin not in ALLOWED_ORIGINS:
            return JSONResponse({"detail": "不允许的跨源来源"}, status_code=403)
        # 桌面端额外使用随机令牌，防止本机其他进程冒充页面操作 Agent。
        # 自定义请求头会触发 CORS 预检，浏览器不会在 OPTIONS 上携带真实令牌。
        if request.method != "OPTIONS" and origin in ("tauri://localhost", "http://tauri.localhost"):
            supplied = request.headers.get("x-engine-token", "")
            if not secrets.compare_digest(supplied, config.get_api_token()):
                return JSONResponse({"detail": "桌面访问令牌无效"}, status_code=401)
        response = await call_next(request)
        response.headers.setdefault("Access-Control-Allow-Private-Network", "true")
        return response


app.add_middleware(LocalAccessMiddleware)
app.include_router(_mock_module.router)

# Mock 模型开关：由启动参数 / 环境变量控制
USE_MOCK = False
# 引擎版本号：随版本发布手动维护，前端「关于」与 /api/config 用于核对升级是否生效
# 引擎版本号由打包脚本从 tauri.conf.json 自动写入 engine/_version.py（单一来源），
# 开发模式无该文件时回退 dev。
try:
    from . import _version
    ENGINE_VERSION = _version.ENGINE_VERSION
except ImportError:
    ENGINE_VERSION = "dev"

# 运行时状态
_adapter: ModelAdapter | None = None
_profile: ModelProfile | None = None
_doc_registry: dict[str, DocumentIR] = {}
_agent: AgentLoop | None = None
# 同会话串行、跨会话并行；引用计数确保等待中的请求不会释放别人的锁。
_session_locks: dict[str, asyncio.Lock] = {}
_session_lock_users: dict[str, int] = {}
_active_runs: dict[str, RunContext] = {}

# SSE 事件队列上限：客户端断开后没有人消费，事件不能在内存里无限堆积。
# 每条事件入队前已由 pack() 写入 run_events，丢弃只影响「没人在看」的那部分。
SSE_QUEUE_MAX = 1000


class SseEventQueue:
    """有界 SSE 事件队列：满了或消费者已断开就丢弃，保证运行不被内存拖死。"""

    def __init__(self, maxsize: int = SSE_QUEUE_MAX) -> None:
        self.maxsize = max(1, int(maxsize))
        self.dropped = 0
        self.consumer_gone = False
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=self.maxsize)

    def put(self, chunk: str) -> bool:
        """入队；消费者已断开或队列已满时丢弃并计数（事件仍已落库）。"""
        if self.consumer_gone:
            self.dropped += 1
            return False
        try:
            self._queue.put_nowait(chunk)
            return True
        except asyncio.QueueFull:
            self.dropped += 1
            return False

    def finish(self) -> None:
        """写入结束哨兵：队列满时先丢最旧的一条，保证消费者不会永久挂住。"""
        if self.consumer_gone:
            return
        while True:
            try:
                self._queue.put_nowait(None)
                return
            except asyncio.QueueFull:
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    return

    async def get(self) -> str | None:
        return await self._queue.get()

    def close_consumer(self) -> None:
        """客户端断开：丢弃积压并停止入队，运行本身继续（结果照常入库）。"""
        self.consumer_gone = True
        while True:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def qsize(self) -> int:
        return self._queue.qsize()


async def _acquire_session_lock(session_id: str) -> asyncio.Lock:
    lock = _session_locks.setdefault(session_id, asyncio.Lock())
    _session_lock_users[session_id] = _session_lock_users.get(session_id, 0) + 1
    try:
        await lock.acquire()
    except BaseException:
        _drop_session_lock_user(session_id)
        raise
    return lock


def _drop_session_lock_user(session_id: str) -> None:
    left = _session_lock_users.get(session_id, 1) - 1
    if left <= 0:
        _session_lock_users.pop(session_id, None)
        _session_locks.pop(session_id, None)
    else:
        _session_lock_users[session_id] = left


def _release_session_lock(session_id: str) -> None:
    lock = _session_locks.get(session_id)
    if lock is not None and lock.locked():
        lock.release()
    _drop_session_lock_user(session_id)


def _cancel_run_context(ctx: RunContext) -> None:
    ctx.cancel()
    for request_id in tuple(ctx.permission_ids):
        perm_mod.broker.cancel(request_id)


def _new_run_context(guard: ContextGuard, session_id: str, task_id: str) -> RunContext:
    cfg = config.load_config()
    runtime = cfg.get("runtime") or {}
    model_cfg = cfg.get("model") or {}
    try:
        configured_timeout = float(runtime.get("model_timeout") or 0)
    except (TypeError, ValueError):
        configured_timeout = 0
    try:
        request_timeout = float(model_cfg.get("request_timeout") or 600)
    except (TypeError, ValueError):
        request_timeout = 600
    model_timeout = configured_timeout or request_timeout + 5
    try:
        tool_timeout = float(runtime.get("tool_timeout") or 60)
        max_tokens = runtime.get("max_tokens")
        max_tokens = int(max_tokens) if max_tokens else None
        spill_chars = int(runtime.get("tool_output_spill_chars") or 24000)
    except (TypeError, ValueError):
        tool_timeout, max_tokens, spill_chars = 60, None, 24000
    ctx = RunContext.create(
        guard, session_id=session_id, task_id=task_id,
        model_timeout=model_timeout, tool_timeout=tool_timeout, max_tokens=max_tokens,
        tool_output_spill_chars=spill_chars,
    )
    ctx.spill_writer = spill_tool_output
    _active_runs[ctx.run_id] = ctx
    return ctx


def get_adapter() -> ModelAdapter:
    global _adapter
    full_cfg = config.load_config()
    cfg = full_cfg["model"]
    if USE_MOCK:
        cfg = dict(cfg)
        port = full_cfg["server"]["port"]
        cfg["base_url"] = f"http://127.0.0.1:{port}/v1"
        cfg["model_id"] = "mock-4b-small"
        cfg["provider"] = "llamacpp"
    # 签名覆盖所有影响模型行为的配置，任一变化即重建（修复只改 ctx/timeout 不生效的问题）
    signature = json.dumps({
        k: cfg.get(k) for k in (
            "base_url", "api_key", "model_id", "context_window", "provider",
            "request_timeout", "reasoning", "context_mode",
            "large_model_threshold", "small_model_budget",
        )
    }, sort_keys=True, ensure_ascii=False)
    if _adapter is None or getattr(_adapter, "_signature", None) != signature:
        _adapter = ModelAdapter(cfg)
        _adapter._signature = signature  # type: ignore[attr-defined]
    return _adapter


def permission_check(name: str, risk: str, args: dict, display: dict) -> dict:
    """三态权限决策：allow / deny / ask。

    ask 表示需要弹交互式确认，由 AgentLoop 发出 permission_request 并等待用户决定，
    不再像旧版那样把高风险命令直接拒之门外。
    """
    return perm_mod.decide_permission(name, risk, args, config.load_config(), perm_mod.broker)


async def permission_wait(request_id: str, timeout: float, signature: str) -> str:
    """等待已提前注册的确认请求，避免 SSE 恢复前提交决定时出现 404。"""
    perm_mod.broker.ensure(request_id, signature)
    return await perm_mod.broker.wait(request_id, timeout)


async def interaction_wait(request_id: str, detail: dict) -> dict:
    """R17 交互卡：无限期等待用户答复（取消时返回 cancelled）。"""
    perm_mod.interaction_broker.create(request_id, detail)
    return await perm_mod.interaction_broker.wait(request_id)


# ---------- 启动探测 ----------
# _reconnect 串行锁：配置保存、档案切换、chat 兜底可能并发触发，
# 不加锁会交错重建 _adapter/_profile/_agent，正在跑的 agent 会拿到被置换的旧对象。
_reconnect_lock = asyncio.Lock()


async def _reconnect() -> dict[str, Any]:
    """强制重建 adapter / 画像 / AgentLoop，返回真实连接状态（不吞错误）。

    配置保存、档案切换、服务启动都走这里，保证运行时状态与磁盘配置一致。
    """
    async with _reconnect_lock:
        return await _reconnect_locked()


async def _reconnect_locked() -> dict[str, Any]:
    global _profile, _agent, _adapter
    _adapter = None  # 清签名缓存，强制按最新配置重建
    adapter = get_adapter()
    try:
        _profile = await asyncio.wait_for(adapter.probe(), timeout=20)
    except Exception as e:
        adapter.connected = False
        adapter.last_error = f"能力探测异常：{e.__class__.__name__}: {e}"
        _profile = ModelProfile(
            model_id=adapter.model_id,
            context_window=adapter.context_window,
            provider=adapter.provider,
            tool_call_support="unknown",
        )
    guard = ContextGuard(
        profile=_profile,
        mode=adapter.mode,
        budget=adapter.small_budget,
    )
    perm = config.load_config().get("permission") or {}
    runtime = config.load_config().get("runtime") or {}
    try:
        max_steps = int(runtime.get("max_steps") or 0)  # 0 = 不限制
    except (TypeError, ValueError):
        max_steps = 0
    _agent = AgentLoop(
        adapter=adapter,
        guard=guard,
        doc_registry=_doc_registry,
        permission_check=permission_check,
        permission_wait=permission_wait,
        permission_register=perm_mod.broker.create,
        confirm_timeout=float(perm.get("confirm_timeout") or 180),
        interaction_wait=interaction_wait,
        interaction_register=perm_mod.interaction_broker.create,
        max_steps=max_steps,
    )
    return adapter.connection_status()


def _connection_view() -> dict[str, Any]:
    """当前生效连接的对外视图。"""
    if _adapter is None:
        return {"ok": False, "error": "模型未初始化", "base_url": "", "model_id": ""}
    return _adapter.connection_status()


@app.on_event("startup")
async def startup():
    global _profile, _agent
    # 从磁盘 IR 恢复文档 registry（重启后仍可用）
    _doc_registry.clear()
    for ir_file in config.DOCS_DIR.glob("doc_*.ir.json"):
        try:
            ir = DocumentIR.load(ir_file)
            _doc_registry[ir_file.name.replace(".ir.json", "")] = ir
        except Exception:
            continue
    await _reconnect()
    # 连接已配置的 MCP 服务（失败只记录错误，不影响启动）
    try:
        await get_mcp_manager().connect_all()
    except Exception:
        pass


@app.on_event("shutdown")
async def shutdown():
    """引擎退出时回收浏览器会话，避免残留孤儿浏览器进程。"""
    try:
        from .browser.session import manager as bm
        await bm.stop_all()
    except Exception:
        pass


# ---------- 配置与模型 ----------
def _public_config(cfg: dict) -> dict:
    """配置只读视图：所有模型 Key 均脱敏，真实值只留在服务端。"""
    out = json.loads(json.dumps(cfg))
    model = out.get("model")
    if isinstance(model, dict):
        model["api_key"] = _mask_key(str(model.get("api_key") or ""))
    for profile in (out.get("model_profiles") or {}).values():
        if isinstance(profile, dict) and isinstance(profile.get("model"), dict):
            profile["model"]["api_key"] = _mask_key(str(profile["model"].get("api_key") or ""))
    return out


@app.get("/api/config")
async def api_get_config():
    cfg = config.load_config()
    return {
        **_public_config(cfg),
        "mock": USE_MOCK,
        "engine_version": ENGINE_VERSION,
        "engine_data_dir": str(config.DATA_DIR),
        # 当前适配器实际在用的端点：Mock 模式下指向 mock server，供前端探测框默认填充
        "active_base_url": _adapter.base_url if _adapter else cfg["model"]["base_url"],
        "profile": _profile.to_dict(_adapter.mode) if _profile and _adapter else None,
        "connection": _connection_view(),
    }


@app.post("/api/config")
async def api_set_config(patch: dict):
    # 脱敏 Key（***）绝不能落盘，否则之后所有请求都会带着占位符鉴权失败。
    model_patch = patch.get("model") if isinstance(patch, dict) else None
    if isinstance(model_patch, dict):
        key = str(model_patch.get("api_key", ""))
        if not key or ModelAdapter.is_masked_key(key):
            # Key 是只写字段：留空或沿用脱敏占位符表示不修改。
            patch = {**patch, "model": {k: v for k, v in model_patch.items() if k != "api_key"}}
            model_patch = patch["model"]
    cfg = config.save_config(patch)
    # 切换模型时重置上下文策略为 auto：旧模型的固定策略（如 large）会压制
    # 新模型的自动判定，表现为「切到小模型也不会变成小模型精算」。
    if isinstance(model_patch, dict):
        prev = config.load_config()
        old_model = prev.get("model") or {}
        if "context_mode" not in model_patch and (
            str(model_patch.get("model_id") or "") != str(old_model.get("model_id") or "")
            or str(model_patch.get("base_url") or "") != str(old_model.get("base_url") or "")
        ):
            config.save_config({"model": {"context_mode": "auto"}})
            cfg = config.load_config()
    # 保存当前配置时同步到激活档案：否则档案里残留旧 Key，用户一切换就被旧值覆盖，
    if isinstance(model_patch, dict):
        profiles = dict(cfg.get("model_profiles") or {})
        active = str(cfg.get("active_profile") or "local")
        if active in profiles:
            profiles[active] = {
                "name": profiles[active].get("name", active),
                "model": dict(cfg["model"]),
            }
            config.save_config({"model_profiles": profiles}, replace={"model_profiles"})
    await _reconnect()
    conn = _connection_view()
    if USE_MOCK:
        note = "当前为 Mock 联调模式，模型连接配置已保存但不生效；请用非 --mock 启动。"
    elif conn["ok"]:
        note = "配置已保存，模型连接正常"
    else:
        note = f"配置已保存，但模型连接失败：{conn['error']}"
    return {
        "ok": conn["ok"],
        "config": _public_config(cfg),
        "mock": USE_MOCK,
        "profile": _profile.to_dict(_adapter.mode) if _profile and _adapter else None,
        "connection": conn,
        "note": note,
    }


def _mask_key(key: str) -> str:
    """API Key 脱敏回显：保留前 4 后 4，中间以 *** 代替。空值原样返回。"""
    if not key:
        return ""
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}***{key[-4:]}"


def _profiles_view(cfg: dict) -> dict:
    """把配置里的档案转成前端安全视图（api_key 掩码）。"""
    profiles = cfg.get("model_profiles") or {}
    # 兜底：若还没有档案，用当前 model 段生成一个 local 默认档案
    if not profiles:
        profiles = {"local": {"name": "本地模型", "model": dict(cfg["model"])}}
    view = {}
    for pid, p in profiles.items():
        model = dict(p.get("model") or {})
        model["api_key"] = _mask_key(str(model.get("api_key", "")))
        view[pid] = {"name": p.get("name", pid), "model": model}
    return {
        "profiles": view,
        "active": cfg.get("active_profile", "local"),
        "current_model": cfg["model"]["model_id"],
    }


@app.get("/api/model/profiles")
async def api_list_profiles():
    """列出模型配置档案（API Key 脱敏）。"""
    return _profiles_view(config.load_config())


@app.post("/api/model/profiles")
async def api_save_profile(body: dict):
    """新增或更新一个模型档案。body: {id, name, model:{...}}。
    若 model.api_key 为掩码（前端未改动）则沿用已保存的真实 key。"""
    pid = str(body.get("id", "")).strip()
    name = str(body.get("name", "")).strip()
    model = body.get("model")
    if not pid or not isinstance(model, dict):
        raise HTTPException(400, "需要 id 与 model 对象")
    cfg = config.load_config()
    profiles = dict(cfg.get("model_profiles") or {})
    # 兜底：首次保存时把当前配置固化成 local 档案
    if not profiles:
        profiles["local"] = {"name": "本地模型", "model": dict(cfg["model"])}
    old = dict(profiles.get(pid, {}).get("model") or {})
    merged = {**old, **model}
    # 掩码或未改动时保留已保存的真实密钥；新档案没有旧密钥则明确拒绝，
    # 否则会把脱敏占位符写进档案，切换后必然鉴权失败且难以排查。
    incoming = str(model.get("api_key", ""))
    old_key = str(old.get("api_key", ""))
    if not incoming or ModelAdapter.is_masked_key(incoming):
        if old_key and not ModelAdapter.is_masked_key(old_key):
            merged["api_key"] = old_key
        else:
            raise HTTPException(400, "API Key 是脱敏占位符，新档案必须填入真实密钥")
    profiles[pid] = {"name": name or pid, "model": merged}
    config.save_config({"model_profiles": profiles})
    return _profiles_view(config.load_config())


@app.delete("/api/model/profiles/{pid}")
async def api_delete_profile(pid: str):
    """删除档案（不允许删除当前激活档案，且至少保留一个）。"""
    cfg = config.load_config()
    profiles = dict(cfg.get("model_profiles") or {})
    if pid not in profiles:
        raise HTTPException(404, "档案不存在")
    if pid == cfg.get("active_profile", "local"):
        raise HTTPException(400, "不能删除当前启用的档案，请先切换")
    if len(profiles) <= 1:
        raise HTTPException(400, "至少保留一个档案")
    profiles.pop(pid)
    # 整体替换：深度合并会把已删除的档案从旧配置合并回来
    config.save_config({"model_profiles": profiles}, replace={"model_profiles"})
    return _profiles_view(config.load_config())


@app.post("/api/model/profiles/{pid}/activate")
async def api_activate_profile(pid: str):
    """切换到指定档案：把档案的 model 段写入当前配置并重新画像。"""
    cfg = config.load_config()
    profiles = dict(cfg.get("model_profiles") or {})
    if not profiles:
        profiles = {"local": {"name": "本地模型", "model": dict(cfg["model"])}}
    if pid not in profiles:
        raise HTTPException(404, "档案不存在")
    target = dict(profiles[pid]["model"])
    if ModelAdapter.is_masked_key(str(target.get("api_key", ""))):
        raise HTTPException(400, f"档案「{pid}」保存的是脱敏 Key，请重新填写真实密钥")
    # 整体替换 model 段，避免旧档案的 api_key / base_url 残留造成串档；
    # 上下文策略重置为 auto，由新模型的窗口大小自动决定精算/原生（用户可保存后再改）。
    target.pop("context_mode", None)
    target["context_mode"] = "auto"
    config.save_config({"model": target, "active_profile": pid}, replace={"model"})
    await _reconnect()  # 强制按新档案重建并重新画像
    conn = _connection_view()
    return {
        "ok": conn["ok"],
        "active": pid,
        "connection": conn,
        "config": {k: v for k, v in _public_config(config.load_config()).items() if k != "model_profiles"},
        "profile": _profile.to_dict(_adapter.mode) if _profile and _adapter else None,
        "note": f"已切换到「{pid}」" if conn["ok"] else f"已切换到「{pid}」，但连接失败：{conn['error']}",
    }


@app.get("/api/preferences")
async def api_get_preferences():
    """个人设置中心：样式偏好 + 手动画像 + 从本地记录统计的习惯。"""
    return build_profile()


@app.post("/api/preferences")
async def api_set_preferences(patch: dict):
    """保存样式偏好 / 手动画像字段，返回更新后的完整画像。"""
    allowed: dict[str, Any] = {}
    for key in ("ui", "persona"):
        if isinstance(patch.get(key), dict):
            allowed[key] = patch[key]
    if not allowed:
        raise HTTPException(400, "仅支持 ui / persona 两类设置")
    config.save_config(allowed)
    return build_profile()


# ---------- R19 用户画像（数字人文字层） ----------
@app.get("/api/user-profile")
async def api_get_user_profile():
    """读取本地用户画像 + 当前注入对话的压缩提示。"""
    data = persona_mod.load()
    return {"profile": data, "prompt": persona_mod.to_prompt()}


@app.post("/api/user-profile")
async def api_set_user_profile(patch: dict):
    """手工编辑画像：写入并锁定对应字段（自动提炼永不覆盖）。"""
    if not isinstance(patch, dict) or not patch:
        raise HTTPException(400, "请求体不能为空")
    data = persona_mod.manual_update(patch)
    return {"profile": data, "prompt": persona_mod.to_prompt()}


@app.delete("/api/user-profile")
async def api_reset_user_profile():
    """清空画像（恢复默认），用于重置数字人设定。"""
    data = persona_mod.save(persona_mod._default())
    return {"profile": data, "prompt": ""}


# ---------- R18 工作流模板 ----------
@app.get("/api/workflows")
async def api_list_workflows():
    """列出内置 + 用户工作流模板（含启用状态与骨架步骤）。"""
    return {"workflows": workflow_mod.discover()}


@app.post("/api/workflows/{wid}/enabled")
async def api_toggle_workflow(wid: str, body: dict):
    """启用 / 禁用某个工作流模板。"""
    if workflow_mod.get(wid) is None:
        raise HTTPException(404, "工作流不存在")
    enabled = bool(body.get("enabled", True))
    return {"workflows": workflow_mod.set_enabled(wid, enabled)}


@app.post("/api/workflows/import")
async def api_import_workflow(body: dict):
    """导入工作流模板 YAML 文本（前端 chooseFile + fsRead 后整段传入）。"""
    text = str(body.get("text") or "")
    if not text.strip():
        raise HTTPException(400, "缺少模板内容")
    try:
        wf = workflow_mod.import_yaml(text, name_hint=str(body.get("name_hint") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"workflow": wf, "workflows": workflow_mod.discover()}


# ---------- 运行环境 / 工作区 / 权限 ----------
@app.get("/api/environment")
async def api_environment():
    """返回当前 OS / Shell / 工作区 / 权限策略，供前端扩展中心显示。"""
    from .agent.tools import system_info
    from .sandbox import sandbox_status
    info = system_info()
    cfg = config.load_config()
    perm = cfg.get("permission") or {}
    return {
        **info,
        "os_label": {"Windows": "Windows", "Linux": "Linux", "Darwin": "macOS"}.get(info["os"], info["os"]),
        "workspace_configured": str((cfg.get("workspace") or {}).get("dir") or ""),
        "shell_choices": ["auto", "powershell", "cmd", "bash", "sh"],
        "permission_preset": perm.get("preset"),
        "confirm_high_risk": bool(perm.get("confirm_high_risk", True)),
        "confirm_medium_risk": bool(perm.get("confirm_medium_risk", False)),
        "confirm_timeout": int(perm.get("confirm_timeout") or 180),
        "always_allow": perm_mod.broker.always_signatures(),
        "permission_rules": perm.get("rules") or [],
        "sandbox": sandbox_status(),
    }


@app.post("/api/environment/workspace")
async def api_set_workspace(body: dict):
    """设置工作区文件夹。path 为空则恢复默认 data/workspace。"""
    path = str(body.get("path") or "").strip()
    try:
        normalized = str(workspace_mod.validate_directory(path, allow_relative=True)) if path else ""
    except workspace_mod.WorkspaceError as exc:
        raise HTTPException(400, str(exc))
    shell = str(body.get("shell") or "auto")
    if shell not in ("auto", "powershell", "cmd", "bash", "sh"):
        raise HTTPException(400, "无效的 Shell")
    config.save_config({"workspace": {"dir": normalized, "shell": shell}})
    return await api_environment()


@app.post("/api/environment/permission")
async def api_set_permission(body: dict):
    """切换权限预设与交互式确认开关。"""
    patch: dict[str, Any] = {}
    if "preset" in body:
        preset = str(body.get("preset") or "workspace_write")
        if preset not in ("readonly", "workspace_write", "full_access"):
            raise HTTPException(400, "无效的权限预设")
        patch["preset"] = preset
    if "confirm_high_risk" in body:
        patch["confirm_high_risk"] = bool(body["confirm_high_risk"])
    if "confirm_medium_risk" in body:
        patch["confirm_medium_risk"] = bool(body["confirm_medium_risk"])
    if "confirm_timeout" in body:
        try:
            patch["confirm_timeout"] = max(30, min(900, int(body["confirm_timeout"])))
        except (TypeError, ValueError):
            raise HTTPException(400, "确认超时必须是数字")
    if "rules" in body:
        rules = body["rules"]
        if not isinstance(rules, list):
            raise HTTPException(400, "权限规则必须是数组")
        for r in rules:
            if (not isinstance(r, dict) or not str(r.get("tool") or "").strip()
                    or str(r.get("decision")) not in ("allow", "ask", "deny")):
                raise HTTPException(400, "规则需含 tool 与 decision(allow/ask/deny)")
        patch["rules"] = rules
    full_patch: dict[str, Any] = {"permission": patch} if patch else {}
    if "sandbox" in body:
        sb = body["sandbox"]
        if not isinstance(sb, dict):
            raise HTTPException(400, "sandbox 必须是对象")
        sb_patch: dict[str, Any] = {}
        if "enabled" in sb:
            sb_patch["enabled"] = bool(sb["enabled"])
        for k in ("memory_mb", "max_processes"):
            if k in sb:
                try:
                    sb_patch[k] = max(1, int(sb[k]))
                except (TypeError, ValueError):
                    raise HTTPException(400, f"{k} 必须是数字")
        full_patch["sandbox"] = sb_patch
    if full_patch:
        config.save_config(full_patch)
    return await api_environment()


# ---------- 运行状态与取消 ----------
@app.get("/api/runs/{run_id}")
async def api_run_status(run_id: str):
    ctx = _active_runs.get(run_id)
    if ctx is None:
        raise HTTPException(404, "运行不存在或已结束")
    return {"ok": True, "run": ctx.status()}


@app.get("/api/runs/{run_id}/events")
async def api_run_events(run_id: str, after_id: int = 0, limit: int = 200):
    return {"ok": True, "run_id": run_id, "events": db.list_run_events(run_id, after_id, limit)}


@app.get("/api/runs/{run_id}/spills/{spill_id}")
async def api_run_spill(run_id: str, spill_id: str):
    content = read_spill(spill_id, run_id)
    if content is None:
        raise HTTPException(404, "归档不存在或不属于该运行")
    return PlainTextResponse(content, media_type="text/plain; charset=utf-8")


@app.post("/api/runs/{run_id}/cancel")
async def api_run_cancel(run_id: str):
    ctx = _active_runs.get(run_id)
    if ctx is None:
        raise HTTPException(404, "运行不存在或已结束")
    _cancel_run_context(ctx)
    return {"ok": True, "run": ctx.status()}


# ---------- 轨迹视图 / 文件浏览 / 历史压缩 ----------
@app.get("/api/sessions/{sid}/runs")
async def api_session_runs(sid: str, call_id: str = ""):
    """会话全部 run 列表（轨迹视图数据源）。

    带 call_id 时标记 has_call=true 的 run——工具卡「反查轨迹」用它一步定位。
    """
    return {"ok": True, "runs": db.list_runs(sid, call_id)}


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_TEXT_EXTS = {
    ".txt", ".md", ".py", ".java", ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml",
    ".yml", ".xml", ".html", ".css", ".sql", ".csv", ".log", ".ini", ".toml",
    ".cfg", ".bat", ".ps1", ".sh", ".c", ".h", ".cpp", ".go", ".rs", ".rb",
}


def _resolve_fs_dir(path: str, task_id: str) -> str:
    """文件浏览目录解析：显式 path 优先 → 任务工作路径 → 全局工作区。"""
    p = (path or "").strip()
    if p:
        return p
    if task_id:
        task = db.get_task(task_id)
        if task:
            try:
                wp = workspace_mod.task_workspace(task)
                if wp and os.path.isdir(wp):
                    return wp
            except workspace_mod.WorkspaceError:
                pass
    try:
        gw = str((config.load_config().get("workspace") or {}).get("dir") or "").strip()
    except Exception:
        gw = ""
    if gw and os.path.isdir(gw):
        return gw
    return str(config.WORKSPACE_DIR)


def _resolve_fs_file(path: str) -> Path:
    p = (path or "").strip()
    if not p:
        raise HTTPException(400, "缺少 path 参数")
    fp = Path(p)
    if not fp.is_file():
        raise HTTPException(404, f"文件不存在：{p}")
    return fp


@app.get("/api/fs/list")
async def api_fs_list(path: str = "", task_id: str = ""):
    """目录一层列表（右侧栏「文件」标签）：只读，不涉及写入权限。"""
    target = _resolve_fs_dir(path, task_id)
    if not os.path.isdir(target):
        raise HTTPException(400, f"目录不存在：{target}")
    entries: list[dict] = []
    try:
        for it in sorted(os.scandir(target), key=lambda x: (not x.is_dir(), x.name.lower())):
            if it.name.startswith(".") or it.name == "node_modules":
                continue
            try:
                st = it.stat()
                entries.append({
                    "name": it.name,
                    "path": it.path,
                    "dir": it.is_dir(),
                    "size": 0 if it.is_dir() else st.st_size,
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                })
            except OSError:
                continue  # 无权限/已失效的条目跳过
            if len(entries) >= 500:
                break
    except OSError as e:
        raise HTTPException(400, f"目录读取失败：{e}")
    return {"ok": True, "path": target, "entries": entries}


@app.get("/api/fs/read")
async def api_fs_read(path: str, max_chars: int = 200000):
    """文件读取（右侧栏预览/改动用）：文本直接返回；图片返回 data URL。

    只读操作，与 read 工具一致放行任意本机路径；写入仍走 write/edit 工具与权限管控。
    """
    fp = _resolve_fs_file(path)
    suffix = fp.suffix.lower()
    try:
        size = fp.stat().st_size
    except OSError as e:
        raise HTTPException(400, f"读取失败：{e}")
    if suffix in _IMAGE_EXTS:
        if size > 4 * 1024 * 1024:
            raise HTTPException(400, "图片过大（>4MB），请用系统程序打开")
        import base64
        mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp"}.get(suffix[1:], "image/png")
        data = base64.b64encode(fp.read_bytes()).decode("ascii")
        return {"ok": True, "path": str(fp), "kind": "image",
                "data_url": f"data:{mime};base64,{data}", "size": size}
    if size > 5 * 1024 * 1024:
        raise HTTPException(400, "文件过大（>5MB），请用 agent read 工具或本地程序打开")
    raw = fp.read_bytes()
    if b"\x00" in raw[:4096]:
        raise HTTPException(400, "二进制文件不支持文本预览，请用系统程序打开")
    text = raw.decode("utf-8", errors="replace")
    truncated = len(text) > max_chars
    return {"ok": True, "path": str(fp), "kind": "text",
            "content": text[:max_chars], "truncated": truncated, "size": size}


@app.post("/api/sessions/{sid}/compact")
async def api_session_compact(sid: str):
    """手动压缩会话历史（/compact 命令）：旧消息交给模型生成摘要，保留最近若干条。

    与 AgentLoop 自动压缩同一套降级策略：模型不可用时退化为结构化抽取摘要。
    """
    if not _adapter:
        raise HTTPException(503, "引擎模型未连接，无法生成摘要")
    msgs = db.get_messages(sid, limit=200)
    if len(msgs) < 8:
        return {"ok": True, "compacted": False, "kept": len(msgs), "note": "历史不足 8 条，无需压缩"}
    keep_n = 6
    keep = msgs[-keep_n:]
    dropped = msgs[:-keep_n]
    parts: list[str] = []
    for m in dropped:
        tag = {"user": "用户", "assistant": "助手", "tool": "工具结果"}.get(m.get("role", ""), m.get("role", ""))
        text = (m.get("content") or "").strip()
        if not text or text.startswith("[历史摘要]"):
            continue
        if len(text) > 400:
            text = text[:400] + "…"
        parts.append(f"[{tag}] {text}")
    src = "\n".join(parts)[-6000:]
    summary = ""
    if src:
        try:
            r = await asyncio.wait_for(
                _adapter.chat(
                    [
                        {"role": "system", "content":
                            "你是上下文压缩器。把以下对话历史压缩成一段中文摘要，保留："
                            "用户目标、已完成的操作、关键文件路径/数值/结论、未解决的问题。"
                            "不要编造，不要回答问题，不超过 200 字。"},
                        {"role": "user", "content": src},
                    ],
                    reasoning=ReasoningMode.OFF, max_tokens=320,
                ),
                timeout=60,
            )
            summary = (getattr(r, "content", "") or "").strip() or _fallback_summary(dropped)
        except Exception:
            summary = _fallback_summary(dropped)
    else:
        summary = _fallback_summary(dropped)
    kept = db.compact_messages(sid, summary, [int(m["id"]) for m in keep])
    return {"ok": True, "compacted": True, "kept": kept, "dropped": len(dropped)}


def _fallback_summary(dropped: list[dict]) -> str:
    """结构化抽取降级摘要：抽每条首行，不调用模型。"""
    lines = ["（模型摘要失败，以下为结构化抽取）"]
    for m in dropped[-20:]:
        text = (m.get("content") or "").strip().split("\n")[0][:120]
        if text:
            lines.append(f"- {m.get('role', '')}: {text}")
    return "\n".join(lines)


# ---------- 交互式权限确认 ----------
@app.get("/api/permission/pending")
async def api_permission_pending():
    """列出当前挂起的确认请求（页面刷新后恢复用）。"""
    return {
        "pending": perm_mod.broker.pending_details(),
        "always": perm_mod.broker.always_signatures(),
    }


@app.post("/api/permission/decide")
async def api_permission_decide(body: dict):
    """前端提交决定：allow 允许本次 / always 始终允许同类 / deny 拒绝 / cancel 取消。"""
    rid = str(body.get("request_id") or "")
    decision = str(body.get("decision") or "deny")
    if decision not in ("allow", "deny", "always", "cancel"):
        raise HTTPException(400, "无效的决定")
    r = perm_mod.broker.decide(rid, decision)
    if r is None:
        raise HTTPException(404, "确认请求不存在或已超时")
    return {"ok": True, "request_id": rid, **r}


@app.post("/api/permission/cancel")
async def api_permission_cancel(body: dict):
    """中止生成 / 关闭页面时批量取消挂起请求，避免 SSE 流一直等到超时。"""
    ids = body.get("request_ids") or []
    if isinstance(ids, str):
        ids = [ids]
    cancelled = sum(1 for i in ids if perm_mod.broker.cancel(str(i)))
    # R17：交互卡与权限确认共用同一套清场路径
    cancelled += sum(1 for i in ids if perm_mod.interaction_broker.cancel(str(i)))
    return {"ok": True, "cancelled": cancelled}


# ---------- R17 通用交互卡 ----------
@app.get("/api/interaction/pending")
async def api_interaction_pending():
    """列出当前挂起的交互卡（页面刷新后恢复用）。"""
    return {"pending": perm_mod.interaction_broker.pending_details()}


@app.post("/api/interaction/decide")
async def api_interaction_decide(body: dict):
    """提交交互卡答复：choice 选项文本 / free_text 自由输入 / cancelled 取消。"""
    rid = str(body.get("request_id") or "")
    if not rid:
        raise HTTPException(400, "缺少 request_id")
    cancelled = bool(body.get("cancelled", False))
    r = perm_mod.interaction_broker.decide(
        rid, str(body.get("choice") or ""), body.get("free_text"), cancelled,
    )
    if r is None:
        raise HTTPException(404, "交互请求不存在或已结束")
    return {"ok": True, **r}


@app.post("/api/permission/always/clear")
async def api_permission_always_clear():
    """清空「始终允许」名单，恢复逐条确认。"""
    perm_mod.broker.clear_always()
    return {"ok": True, "always": []}


# ---------- Browser Agent ----------
@app.get("/api/browser/sessions")
async def api_browser_sessions():
    """列出当前活动的浏览器会话。"""
    from .browser.session import manager as bm
    return {"active": bm.active_keys(), "available": bm.is_available()}


@app.post("/api/browser/stop")
async def api_browser_stop(body: dict):
    """手动关闭某个会话（task_id 或 session_id 定位）。"""
    from .browser.session import manager as bm, resolve_key
    key = resolve_key(str(body.get("task_id") or ""), str(body.get("session_id") or ""))
    ok = await bm.stop(key)
    return {"ok": ok}


@app.post("/api/browser/screenshot")
async def api_browser_screenshot(body: dict):
    """前端看实时画面用：返回 base64 PNG。"""
    from .browser.session import manager as bm, resolve_key
    import base64
    key = resolve_key(str(body.get("task_id") or ""), str(body.get("session_id") or ""))
    sess = bm.get(key)
    if sess is None:
        raise HTTPException(404, "浏览器未启动")
    buf = await sess.page.screenshot(type="png")
    return {"image": "data:image/png;base64," + base64.b64encode(buf).decode()}


# ---------- 技能 ----------
@app.get("/api/skills")
async def api_list_skills():
    """技能列表（含简介与启用状态，正文默认不返回以省上下文）。"""
    skills = skill_mod.discover_skills()
    enabled = skill_mod.enabled_skill_ids()
    return [
        {**s.to_dict(), "enabled": s.id in enabled}
        for s in skills
    ]


@app.post("/api/skills/import")
async def api_import_skill_zip(file: UploadFile = File(...)):
    """导入 zip 技能包：zip 根或子目录含 SKILL.md 即可；无 SKILL.md 自动生成。"""
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "请上传 .zip 技能包")
    content = await file.read()
    name_hint = Path(file.filename or "").stem
    try:
        imported = skill_mod.import_skill_zip(content, name_hint=name_hint)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "imported": [s.to_dict(include_body=True) for s in imported],
            "count": len(imported)}


@app.post("/api/skills/import-folder")
async def api_import_skill_folder(body: dict):
    """导入本地文件夹为技能（整体复制，含脚本等任意文件）。"""
    raw = str(body.get("path") or "").strip().strip('"')
    if not raw:
        raise HTTPException(400, "缺少 path 参数")
    try:
        imported = skill_mod.import_skill_folder(Path(raw))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "imported": [s.to_dict(include_body=True) for s in imported],
            "count": len(imported)}


@app.get("/api/skills/{skill_id}")
async def api_get_skill(skill_id: str):
    """读取单个技能全文。"""
    for s in skill_mod.discover_skills():
        if s.id == skill_id:
            return s.to_dict(include_body=True)
    raise HTTPException(404, "技能不存在")


@app.post("/api/skills/enabled")
async def api_set_enabled_skills(body: dict):
    """设置启用的技能 ID 列表。"""
    ids = body.get("enabled")
    if not isinstance(ids, list):
        raise HTTPException(400, "需要 enabled 列表")
    return skill_mod.set_enabled_skills(ids)


@app.post("/api/skills")
async def api_create_skill(body: dict):
    """创建技能（存 data/skills，可编辑可删除）。"""
    try:
        s = skill_mod.create_skill(
            name=str(body.get("name") or ""),
            description=str(body.get("description") or ""),
            body=str(body.get("body") or ""),
            tags=body.get("tags") if isinstance(body.get("tags"), list) else None,
            allowed_tools=body.get("allowed_tools") if isinstance(body.get("allowed_tools"), list) else None,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return s.to_dict(include_body=True)


@app.put("/api/skills/{skill_id}")
async def api_update_skill(skill_id: str, body: dict):
    try:
        s = skill_mod.update_skill(
            skill_id,
            name=str(body["name"]) if body.get("name") else None,
            description=str(body["description"]) if "description" in body else None,
            body=str(body["body"]) if "body" in body else None,
            tags=body.get("tags") if isinstance(body.get("tags"), list) else None,
            allowed_tools=body.get("allowed_tools") if isinstance(body.get("allowed_tools"), list) else None,
        )
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return s.to_dict(include_body=True)


@app.delete("/api/skills/{skill_id}")
async def api_delete_skill(skill_id: str):
    try:
        skill_mod.delete_skill(skill_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/skills/{skill_id}/invoke")
async def api_invoke_skill(skill_id: str, body: dict):
    """单独调用技能：创建新会话，本轮对话强制注入该技能全文。"""
    s = skill_mod.get_skill(skill_id)
    if s is None:
        raise HTTPException(404, f"技能 {skill_id} 不存在")
    task_id = str(body.get("task_id") or "")
    new_sid = "s_" + uuid.uuid4().hex[:10]
    db.create_session(new_sid, title=f"技能调用：{s.name}", task_id=task_id)
    return {"ok": True, "session_id": new_sid, "skill": s.to_dict(),
            "skill_id": s.id}


# ---------- 专家 ----------
@app.get("/api/experts")
async def api_list_experts():
    """专家列表（激活状态与提示词一并返回，便于编辑）。"""
    active = expert_mod.active_expert_id()
    return [
        {**e.to_dict(include_prompt=True), "active": e.id == active}
        for e in expert_mod.list_experts()
    ]


@app.post("/api/experts")
async def api_create_expert(body: dict):
    try:
        e = expert_mod.create_expert(
            name=str(body.get("name") or ""),
            description=str(body.get("description") or ""),
            prompt=str(body.get("prompt") or ""),
            skills=body.get("skills") if isinstance(body.get("skills"), list) else None,
            tags=body.get("tags") if isinstance(body.get("tags"), list) else None,
        )
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return e.to_dict(include_prompt=True)


@app.put("/api/experts/{expert_id}")
async def api_update_expert(expert_id: str, body: dict):
    try:
        e = expert_mod.update_expert(
            expert_id,
            name=str(body["name"]) if body.get("name") else None,
            description=str(body["description"]) if "description" in body else None,
            prompt=str(body["prompt"]) if "prompt" in body else None,
            skills=body.get("skills") if isinstance(body.get("skills"), list) else None,
            tags=body.get("tags") if isinstance(body.get("tags"), list) else None,
        )
    except FileNotFoundError as ex:
        raise HTTPException(404, str(ex))
    except PermissionError as ex:
        raise HTTPException(403, str(ex))
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return e.to_dict(include_prompt=True)


@app.delete("/api/experts/{expert_id}")
async def api_delete_expert(expert_id: str):
    try:
        expert_mod.delete_expert(expert_id)
    except FileNotFoundError as ex:
        raise HTTPException(404, str(ex))
    except PermissionError as ex:
        raise HTTPException(403, str(ex))
    return {"ok": True}


@app.post("/api/experts/{expert_id}/activate")
async def api_activate_expert(expert_id: str):
    """激活专家（null/空 表示取消激活）。"""
    if expert_id in ("null", "", "none", "deactivate"):
        return expert_mod.set_active_expert(None)
    if expert_mod.get_expert(expert_id) is None:
        raise HTTPException(404, f"专家 {expert_id} 不存在")
    return expert_mod.set_active_expert(expert_id)


# ---------- MCP ----------
def _mcp_view() -> dict:
    cfg = (config.load_config().get("extensions") or {}).get("mcp") or {}
    servers = cfg.get("servers") or {}
    mgr = get_mcp_manager()
    view = {}
    for sid, sc in servers.items():
        safe = {k: v for k, v in sc.items() if k != "headers"}
        view[sid] = {
            **safe,
            "connected": sid in mgr.clients,
            "tools": [t.name for t in mgr.tools.values() if t.server == sid],
            "error": mgr.errors.get(sid),
        }
    return {"servers": view, "total_tools": len(mgr.tools)}


@app.get("/api/mcp/servers")
async def api_list_mcp():
    return _mcp_view()


def _normalize_mcp_entry(scfg: dict) -> dict[str, Any]:
    """把通用 mcpServers JSON 条目（Claude/Cherry/WorkBuddy 风格）转成引擎内部格式。

    兼容：transport 由 url 推断；disabled 字段取反为 enabled。
    """
    transport = str(scfg.get("transport") or ("http" if scfg.get("url") else "stdio"))
    entry: dict[str, Any] = {
        "transport": transport,
        "enabled": not scfg.get("disabled", False),
    }
    if transport == "http":
        if not scfg.get("url"):
            raise HTTPException(400, "HTTP 服务需要 url")
        entry["url"] = scfg["url"]
        if isinstance(scfg.get("headers"), dict):
            entry["headers"] = scfg["headers"]
    else:
        if not scfg.get("command"):
            raise HTTPException(400, "stdio 服务缺少 command")
        entry["command"] = scfg["command"]
        entry["args"] = list(scfg.get("args") or [])
        if isinstance(scfg.get("env"), dict):
            entry["env"] = scfg["env"]
    return entry


@app.post("/api/mcp/servers")
async def api_save_mcp(body: dict):
    """新增或更新 MCP 服务配置，并立即重连拉取工具。

    支持两种入参：扁平格式 {id, transport, command/args/env 或 url/headers}；
    以及标准包装格式 {"mcpServers": {id: {command, args, env} 或 {url}}}（批量导入）。
    """
    cfg = config.load_config()
    ext = cfg.get("extensions") or {}
    mcp_cfg = dict(ext.get("mcp") or {})
    servers = dict(mcp_cfg.get("servers") or {})
    changed = False
    if isinstance(body.get("mcpServers"), dict):
        # 标准 mcpServers 包装格式：批量导入/覆盖
        for sid, scfg in body["mcpServers"].items():
            if not isinstance(scfg, dict):
                continue
            servers[str(sid).strip()] = _normalize_mcp_entry(scfg)
            changed = True
        if not changed:
            raise HTTPException(400, "mcpServers 中没有有效条目")
    else:
        sid = str(body.get("id") or "").strip()
        if not sid:
            raise HTTPException(400, "需要 id")
        servers[sid] = _normalize_mcp_entry(body)
        changed = True
    mcp_cfg["servers"] = servers
    ext["mcp"] = mcp_cfg
    config.save_config({"extensions": ext}, replace={"extensions"})
    await get_mcp_manager().connect_all()
    return _mcp_view()


@app.delete("/api/mcp/servers/{sid}")
async def api_delete_mcp(sid: str):
    cfg = config.load_config()
    ext = cfg.get("extensions") or {}
    mcp_cfg = dict(ext.get("mcp") or {})
    servers = dict(mcp_cfg.get("servers") or {})
    if sid not in servers:
        raise HTTPException(404, "MCP 服务不存在")
    servers.pop(sid)
    mcp_cfg["servers"] = servers
    ext["mcp"] = mcp_cfg
    config.save_config({"extensions": ext}, replace={"extensions"})
    await get_mcp_manager().connect_all()
    return _mcp_view()


@app.post("/api/mcp/reconnect")
async def api_reconnect_mcp():
    await get_mcp_manager().connect_all()
    return _mcp_view()


@app.get("/api/models/available")
async def api_available_models(base_url: str | None = None, api_key: str | None = None):
    """探测 OpenAI 兼容端点的可用模型列表，供设置面板切换。

    - 不传参数：用当前配置连接
    - 传 base_url/api_key：探测「待测端点」（改地址前先看能连上哪些模型）
    返回 normalized 列表 + 当前模型 id + 是否连通。
    """
    full = config.load_config()
    cfg = full["model"]
    # 默认探测「当前适配器实际在用的端点」——Mock 模式下它指向 mock server，
    # 而非配置里的 8080（llama.cpp 默认），否则会误报不可达。
    default_url = _adapter.base_url if _adapter else cfg["base_url"]
    target = (base_url or default_url).rstrip("/")
    key = api_key if api_key is not None else cfg.get("api_key", "local")
    if not key or ModelAdapter.is_masked_key(key):
        key = cfg.get("api_key", "local")
    result: dict[str, Any] = {
        "base_url": target,
        "current_model": _adapter.model_id if _adapter else cfg["model_id"],
        "models": [],
        "reachable": False,
        "error": None,
    }
    if ModelAdapter.is_masked_key(key):
        result["error"] = "API Key 是脱敏占位符（***），请填入真实密钥后再测试连接"
        return result
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            resp = await client.get(
                f"{target}/models",
                headers={"Authorization": f"Bearer {key}"},
            )
            resp.raise_for_status()
            data = resp.json()
        models = []
        for m in data.get("data", []):
            if not isinstance(m, dict) or not m.get("id"):
                continue
            cw = None
            for k in ("context_window", "context_length", "max_position_embeddings"):
                v = m.get(k)
                if isinstance(v, (int, float)) and v > 0:
                    cw = int(v)
                    break
            caps = m.get("capabilities", [])
            models.append({
                "id": str(m["id"]),
                "context_window": cw,
                "is_multimodal": bool(caps and any("vision" in str(c).lower() or "image" in str(c).lower() for c in caps)),
                "owned_by": m.get("owned_by", ""),
            })
        result["models"] = models
        result["reachable"] = True
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
    return result


@app.get("/api/model/profile")
async def api_profile():
    if not _profile or not _adapter:
        await _reconnect()
    return {
        "profile": _profile.to_dict(_adapter.mode) if _profile else None,
        "mode": _adapter.mode.value if _adapter else "small",
        "connection": _connection_view(),
        "usage_policy": "原生全量上下文，不做裁剪/压缩" if _adapter and _adapter.mode == ContextMode.LARGE
                        else "小模型精算：计数/裁剪/压缩/推理剥离",
    }


@app.post("/api/model/mode")
async def api_set_mode(body: dict):
    mode = body.get("mode", "auto")
    if not _adapter:
        raise HTTPException(400, "模型未初始化")
    _adapter.set_mode(mode)
    if _agent:
        _agent.guard.set_mode(_adapter.mode)  # 同步精算引擎与校准器开关
    return {"mode": _adapter.mode.value}


@app.post("/api/model/reasoning")
async def api_set_reasoning(body: dict):
    mode = body.get("mode", "off")
    if not _adapter:
        raise HTTPException(400, "模型未初始化")
    _adapter.set_reasoning(mode)
    return {"reasoning": _adapter.reasoning_setting}


@app.get("/api/context/budget")
async def api_context_budget():
    """精算预算模型：预算反推参数 + 校准状态 + 最近一次 breakdown。

    前端状态条 hover / 检查器预算区块调用。无最近 breakdown 时用空消息估算一份。
    """
    if not _agent or not _adapter:
        await _reconnect()
    guard = _agent.guard
    breakdown = guard.token_budget.last_breakdown
    if breakdown is None:
        bd = guard.token_budget.measure([], guard._last_tools)
        breakdown = bd
    return {
        "mode": _adapter.mode.value if _adapter else "small",
        "model": {
            "context_window": guard.profile.context_window,
            "output_reserve": guard.token_budget.output_reserve,
            "safety_margin": guard.token_budget.safety_margin,
        },
        "calibration": guard.calibrator.to_dict(),
        "breakdown": breakdown.to_dict(),
    }


# ---------- 文档 ----------
@app.post("/api/documents/upload")
async def api_upload(file: UploadFile = File(...), task_id: str = Form("")):
    suffix = Path(file.filename or "").suffix.lower()
    doc_id = "doc_" + uuid.uuid4().hex[:10]
    target = config.DOCS_DIR / f"{doc_id}{suffix}"
    content = await file.read()
    target.write_bytes(content)

    try:
        ir = parse_document(target)
    except Exception as e:
        raise HTTPException(400, f"解析失败：{e}")

    _doc_registry[doc_id] = ir
    ir_path = config.DOCS_DIR / f"{doc_id}.ir.json"
    ir.save(ir_path)
    db.register_document(doc_id, str(target), ir.type, str(ir_path), ir.total_tokens,
                         name=file.filename or "", task_id=task_id or "")

    budget = _adapter.small_budget if _adapter else 16000
    preflight = ir.preflight(budget)
    from .docs.ocr import ocr_status
    return {
        "doc_id": doc_id,
        "type": ir.type,
        "name": file.filename or ir.meta.get("file_name") or "未命名文件",
        "meta": ir.meta,
        "total_tokens": ir.total_tokens,
        "blocks": len(ir.blocks),
        "outline": [o.title for o in ir.outline[:20]],
        "preflight": preflight,
        "chunk_plan": ir.chunk_plan(budget)[:10] if preflight["over_limit"] else [],
        "ocr": ir.meta.get("ocr") or ocr_status(),
    }


@app.get("/api/documents")
async def api_list_documents(task_id: str = ""):
    result = []
    for row in db.list_documents(task_id=task_id):
        item = dict(row)
        # 行主键列名是 id；UI 与 toAttachment 统一读 doc_id——
        # 缺这个字段曾导致附件列表「点单个文件全选」。
        item["doc_id"] = row["id"]
        ir = _doc_registry.get(row["id"])
        if not ir:
            try:
                ir = DocumentIR.load(Path(row["ir_path"]))
                _doc_registry[row["id"]] = ir
            except Exception:
                ir = None
        if ir:
            item["blocks"] = len(ir.blocks)
            item["outline"] = [o.title for o in ir.outline[:20]]
            item["meta"] = ir.meta
        else:
            item["blocks"] = 0
            item["outline"] = []
            item["meta"] = {}
        result.append(item)
    return result


@app.get("/api/documents/{doc_id}")
async def api_get_document(doc_id: str):
    ir = _doc_registry.get(doc_id)
    if not ir:
        row = db.get_document(doc_id)
        if not row:
            raise HTTPException(404, "文档不存在")
        try:
            ir = DocumentIR.load(Path(row["ir_path"]))
            _doc_registry[doc_id] = ir
        except Exception as e:
            raise HTTPException(500, f"IR 加载失败：{e}")
    return ir.to_dict()


@app.delete("/api/documents/{doc_id}")
async def api_delete_document(doc_id: str):
    row = db.get_document(doc_id)
    if not row:
        raise HTTPException(404, "文档不存在")
    db.delete_document(doc_id)
    _doc_registry.pop(doc_id, None)
    for suffix in (".ir.json",):
        try:
            Path(row["ir_path"]).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        Path(row["source"]).unlink(missing_ok=True)
    except OSError:
        pass
    return {"ok": True}


# ---------- 任务 ----------
@app.get("/api/tasks")
async def api_list_tasks():
    """任务列表（带会话数与最近活跃时间，meta 含需求/规划）。"""
    return db.list_tasks()


def _parse_plan_json(raw: str) -> dict:
    """解析规划 JSON，带截断修复；彻底失败时保留原始输出便于人工查看。"""
    import json as _json
    raw = (raw or "").strip()
    if not raw:
        return {"goal": "", "decisions": [], "steps": [{"title": "模型未返回内容", "detail": ""}],
                "acceptance": [], "risks": []}
    try:
        start, end = raw.index("{"), raw.rindex("}") + 1
    except ValueError:
        return {"goal": "", "decisions": [], "steps": [{"title": "原始输出", "detail": raw[:800]}],
                "acceptance": [], "risks": []}
    s = raw[start:end]
    for candidate in (s, _repair_truncated_json(s)):
        try:
            plan = _json.loads(candidate)
            if isinstance(plan, dict):
                for k in ("decisions", "acceptance", "risks"):
                    if not isinstance(plan.get(k), list):
                        plan[k] = []
                if not isinstance(plan.get("steps"), list):
                    plan["steps"] = []
                return plan
        except Exception:
            continue
    return {"goal": "", "decisions": [], "steps": [{"title": "原始输出", "detail": raw[:800]}],
            "acceptance": [], "risks": []}


def _repair_truncated_json(s: str) -> str:
    """修复被 max_tokens 截断的 JSON：补齐缺失的引号/括号，丢弃最后一个未闭合的数组元素。"""
    # 丢弃最后一个不完整的数组元素（截断通常发生在元素中间）
    for closer in (']', '}'):
        last = s.rfind(',' + closer)
        if last > 0:
            s = s[:last + 1] + closer.lstrip(',')
            break
    # 统计括号/中括号并补齐
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in '{[':
            stack.append(ch)
        elif ch in '}]':
            if stack and (stack[-1] == '{' and ch == '}' or stack[-1] == '[' and ch == ']'):
                stack.pop()
    out = s.rstrip().rstrip(',')
    if in_str:
        out += '"'
    for open_ch in reversed(stack):
        out += '}' if open_ch == '{' else ']'
    return out


async def generate_task_plan(tid: str) -> dict:
    """【已废弃 / deprecated】R3 旧规划路径。

    历史上这个函数在对话流里现场生成 task.meta.plan 并直接注入 system 让
    AgentLoop 继续执行——没有任何用户审批节点，正是用户反馈「没让我确认就
    执行了」的根源。现已统一切到 engine/plan.py 的 PlanManager：生成计划 →
    三态审批 → 批准后才执行。

    保留这个空壳函数只是为了不炸掉老调用点的 import；新代码不应再调用它。
    真正的规划入口：plan_manager.create() + /api/plan/{id}/decide。
    """
    raise HTTPException(
        410,
        "R3 旧规划接口已废弃：请改用 /api/plan/create 生成计划，"
        "再通过 /api/plan/{plan_id}/decide 批准后执行。",
    )


@app.post("/api/tasks")
async def api_create_task(body: dict = {}):
    tid = str(body.get("id") or "task_" + uuid.uuid4().hex[:10])
    title = str(body.get("title") or "新任务").strip() or "新任务"
    requirement = str(body.get("requirement") or "").strip()
    try:
        workspace_path = workspace_mod.resolve_task_workspace(
            body, task_id=tid, title=title, creating=True,
        )
    except workspace_mod.WorkspaceError as exc:
        raise HTTPException(400, str(exc))
    db.create_task(
        tid,
        title,
        body.get("goal", ""),
        body.get("profile_id", "local"),
        workspace=workspace_path,
        meta={"requirement": requirement} if requirement else {},
    )
    # 新任务默认带一个可对话的会话
    sid = "s_" + uuid.uuid4().hex[:10]
    db.create_session(
        sid, "会话 1",
        _adapter.mode.value if _adapter else "small",
        _adapter.reasoning_setting if _adapter else "off",
        task_id=tid,
    )
    # 注意：不再后台自动生成 R3 规划。规划改由 PlanManager 在首轮对话时触发，
    # 用户审批前不会进入执行。
    return {"id": tid, "session_id": sid, "task": db.get_task(tid)}


# ---------- 任务完成复核（F-44）：执行完毕自动对照用户要求自查 ----------
REVIEW_SYSTEM = (
    "你是任务验收复核员。对照用户的原始要求，检查 Agent 本轮执行结果是否满足要求。"
    "只输出一个紧凑的单行 JSON（不要换行、不要多余文字）："
    '{"met": true或false, "summary":"一句话结论", "gaps":["未满足点/建议的后续动作"]}'
    "gaps 最多 4 项、每项不超过 50 字；完全满足时 gaps 为空数组。"
)

async def _review_run(question: str, answer: str, tool_log: list, task: dict | None) -> dict:
    """轻量复核：一次小模型调用，对照用户要求检查执行结果。失败时返回降级结果不抛错。"""
    tool_brief = "；".join(
        f"{t.get('name')}({'成功' if t.get('ok') else '失败'})" for t in (tool_log or [])[:10]
    ) or "（未调用工具）"
    goal_line = ""
    if task:
        tmeta = task.get("meta") or {}
        req = str(tmeta.get("requirement") or task.get("goal") or "").strip()
        if req and req not in question:
            goal_line = f"\n任务需求描述：{req[:600]}"
    prompt = (
        f"用户要求：{question[:1200]}{goal_line}\n\n"
        f"本轮执行动作：{tool_brief[:400]}\n\n"
        f"执行结果（Agent 最终回复）：\n{answer[:3000]}\n\n"
        "请输出复核 JSON。"
    )
    try:
        r = await _adapter.chat(
            [{"role": "system", "content": REVIEW_SYSTEM},
             {"role": "user", "content": prompt}],
            reasoning=ReasoningMode.OFF, max_tokens=300,
        )
        parsed = _parse_plan_json(r.content or "")
        if isinstance(parsed, dict) and "met" in parsed:
            gaps = [str(x)[:60] for x in (parsed.get("gaps") or []) if x][:4]
            return {"met": bool(parsed.get("met")), "summary": str(parsed.get("summary") or "")[:200],
                    "gaps": gaps}
    except Exception as e:
        print(f"[复核] 模型调用失败：{e}", flush=True)
        return {"met": None, "summary": "复核模型调用失败，已跳过自动复核", "gaps": []}


async def _review_bg(run_id: str, session_id: str, task_id: str,
                     question: str, answer: str, tool_log: list, task: dict | None) -> None:
    """F-44 后台复核：不阻塞 SSE 流收尾，结果落 run_events（event=review）。

    轨迹视图与历史回放按 run_events 重建复核卡，刷新/重开会话仍可见。
    """
    try:
        review = await _review_run(question, answer, tool_log, task)
        db.add_run_event(run_id, session_id, task_id, "review", review)
    except Exception as e:
        print(f"[复核] 后台复核失败：{e}", flush=True)


async def _distill_task_memory(task_id: str, question: str, answer: str,
                               tool_log: list[dict] | None = None) -> None:
    """R2：每轮成功对话后自动提炼「值得长期记住的信息」存入任务记忆。

    用 LLM 判断与提炼（最多 3 条、每条 ≤80 字）；失败静默跳过，绝不影响对话主流程。
    自动记忆上限 50 条，超出滚动淘汰最旧的自动记忆；
    与已有记忆重复（含手动记忆）的条目直接跳过，避免记忆表被同义条目刷屏。
    """
    try:
        if not _adapter:
            return
        existing = db.list_task_memories(task_id, limit=50)
        existing_txt = "\n".join(f"- {m['content']}" for m in existing) or "（暂无）"
        tool_brief = ""
        if tool_log:
            names = [str(t.get("name")) for t in tool_log if t.get("name")]
            if names:
                tool_brief = f"\n本轮执行过的工具：{'、'.join(names[:10])}"
        prompt = (
            "从下面这轮对话中提炼「这个任务里值得跨会话记住的信息」"
            "（如用户偏好、关键决定、重要结论、路径/参数约定）。\n"
            "规则：最多 3 条；每条一行、以 - 开头、不超过 80 字；"
            "与「已有记忆」重复或只是换说法的不要输出；"
            "没有值得记的就输出「无」。\n\n"
            f"已有记忆（不要重复这些）：\n{existing_txt}{tool_brief}\n\n"
            f"用户：{question[:500]}\n助手：{answer[:800]}"
        )
        r = await _adapter.chat(
            [{"role": "system", "content": "你是记忆提炼助手，只输出以 - 开头的条目或「无」。"},
             {"role": "user", "content": prompt}],
            reasoning=ReasoningMode.OFF, max_tokens=200,
        )
        existing_keys = {"".join(str(m.get("content") or "").split()).lower() for m in existing}
        for line in (r.content or "").splitlines():
            line = line.strip().lstrip("-•* ").strip()
            if not line or line in ("无", "没有", "无。"):
                continue
            key = "".join(line.split()).lower()
            if key in existing_keys:  # 入库前再次查重
                continue
            existing_keys.add(key)
            db.add_task_memory(task_id, line[:80], source="auto")
        autos = [m for m in db.list_task_memories(task_id, limit=200) if m["source"] == "auto"]
        for m in autos[50:]:
            db.delete_task_memory(m["id"])
    except Exception as e:
        # 提炼失败不影响对话主流程，但打印原因便于诊断（此前静默吞错导致无 auto 记忆难排查）
        print(f"[distill] 任务记忆提炼失败：{e.__class__.__name__}: {e}", flush=True)


async def _distill_user_profile(question: str, answer: str) -> None:
    """R19：每轮成功后后台提炼「跨任务稳定信号」，合并进本地用户画像。

    只收长期特征（角色 / 长期偏好 / 语气风格）；单次任务的临时信息留在任务记忆里。
    失败静默跳过；手工锁定的字段由 user_persona.merge_distilled 保证不被覆盖。
    """
    try:
        if not _adapter:
            return
        current = persona_mod.load()
        if not current.get("auto_distill", True):
            return
        known = []
        for p in current.get("preferences") or []:
            if isinstance(p, dict) and p.get("key"):
                known.append(f"{p['key']}={p.get('value')}")
        known_txt = "；".join(known[:15]) or "（暂无）"
        prompt = (
            "判断下面这轮对话是否暴露了【跨任务稳定】的用户特征：身份角色、长期偏好、语气风格。\n"
            "只输出一个 JSON 对象，没有就输出 {\"none\":true}。结构：\n"
            '{"identity":{"昵称":"","称呼我为":""},'
            '"persona":{"语气人设":"","回复详略":"","口头禅":""},'
            '"roles":[{"role":"","confidence":0.6,"evidence":["依据"]}],'
            '"preferences":[{"key":"","value":""}],'
            '"forbidden":["不希望的做法"]}\n'
            "规则：只写本轮有证据的字段，没有把握就省略；不要把一次性任务内容当偏好；"
            "不要编造；已知偏好（见下）重复的就不要再输出。\n\n"
            f"已知偏好：{known_txt}\n\n"
            f"用户：{question[:600]}\n助手：{answer[:1000]}"
        )
        r = await _adapter.chat(
            [{"role": "system", "content": "你是用户画像提炼助手，只输出 JSON。"},
             {"role": "user", "content": prompt}],
            reasoning=ReasoningMode.OFF, max_tokens=400,
        )
        from .plan import _extract_json  # 复用同一套容错 JSON 提取
        delta = _extract_json(r.content or "")
        if not delta or delta.get("none"):
            return
        persona_mod.merge_distilled(delta)
    except Exception as e:
        print(f"[persona] 用户画像提炼失败：{e.__class__.__name__}: {e}", flush=True)


# 后台任务强引用集：asyncio.create_task 只被事件循环弱引用，不持有会在执行中途被 GC
_bg_tasks: set[asyncio.Task] = set()

def spawn_bg(coro) -> None:
    """创建后台任务并持有强引用，完成自动出集。"""
    t = asyncio.create_task(coro)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


@app.patch("/api/tasks/{tid}")
async def api_update_task(tid: str, body: dict):
    if not db.get_task(tid):
        raise HTTPException(404, "任务不存在")
    fields = {k: body[k] for k in ("title", "goal", "status", "profile_id") if k in body}
    if "workspace" in body or "workspace_mode" in body:
        task = db.get_task(tid)
        try:
            fields["workspace"] = workspace_mod.resolve_task_workspace(
                body, task_id=tid, title=str(fields.get("title") or task["title"]),
            )
        except workspace_mod.WorkspaceError as exc:
            raise HTTPException(400, str(exc))
    if "requirement" in body or "meta" in body:
        task = db.get_task(tid)
        meta = dict(task.get("meta") or {})
        if "requirement" in body:
            meta["requirement"] = str(body["requirement"] or "").strip()
        if "meta" in body and isinstance(body["meta"], dict):
            meta.update(body["meta"])
        fields["meta"] = meta
    if not fields:
        raise HTTPException(400, "没有可更新的字段")
    if "status" in fields and fields["status"] not in ("active", "paused", "done"):
        raise HTTPException(400, "status 只能是 active / paused / done")
    db.update_task(tid, **fields)
    return db.get_task(tid)


@app.post("/api/tasks/{tid}/plan")
async def api_task_plan(tid: str, body: dict = {}):
    """生成 / 重新生成任务规划（已切到 PlanManager 三态审批）。

    保留旧路径只是为了兼容前端老按钮；实际上等价于调 /api/plan/create，
    生成后状态为 awaiting_approval，必须再调 /api/plan/{id}/decide(approve) 才会执行。
    """
    from .plan import plan_manager
    if not _adapter:
        await _reconnect()
    task = db.get_task(tid)
    if not task:
        raise HTTPException(404, "任务不存在")
    if str(body.get("requirement") or "").strip():
        meta = dict(task.get("meta") or {})
        meta["requirement"] = str(body["requirement"]).strip()
        db.update_task(tid, meta=meta)
        task = db.get_task(tid)
    goal = str(body.get("goal") or task.get("goal") or "").strip()
    tmeta = task.get("meta") or {}
    req = str(tmeta.get("requirement") or "").strip()
    if req and req not in goal:
        goal = f"{goal}\n任务需求描述：{req}" if goal else req
    if not goal:
        raise HTTPException(400, "请先填写任务需求或目标，再生成规划")
    sid = str(body.get("session_id") or "")
    try:
        with workspace_mod.workspace_scope(workspace_mod.task_workspace(task)):
            v = await plan_manager.create(goal, sid, tid, _adapter)
    except workspace_mod.WorkspaceError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "plan": v, "task": db.get_task(tid)}


@app.get("/api/tasks/{tid}/memories")
async def api_task_memories(tid: str):
    if not db.get_task(tid):
        raise HTTPException(404, "任务不存在")
    return db.list_task_memories(tid)


@app.post("/api/tasks/{tid}/memories")
async def api_add_task_memory(tid: str, body: dict):
    if not db.get_task(tid):
        raise HTTPException(404, "任务不存在")
    content = str(body.get("content") or "").strip()
    if not content:
        raise HTTPException(400, "content 不能为空")
    return db.add_task_memory(tid, content, source=str(body.get("source") or "manual"))


@app.delete("/api/tasks/{tid}/memories/{mid}")
async def api_delete_task_memory(tid: str, mid: str):
    if not db.get_task(tid):
        raise HTTPException(404, "任务不存在")
    # 归属校验：防止用 A 任务的路径删掉 B 任务的记忆
    if not any(m.get("id") == mid for m in db.list_task_memories(tid)):
        raise HTTPException(404, "记忆不存在或不属于该任务")
    db.delete_task_memory(mid)
    return {"ok": True}


@app.delete("/api/tasks/{tid}")
async def api_delete_task(tid: str):
    tasks = db.list_tasks()
    if not db.get_task(tid):
        raise HTTPException(404, "任务不存在")
    if len(tasks) <= 1:
        raise HTTPException(400, "至少保留一个任务")
    # 任务删除级联清理该任务的文档（行 + data/docs 文件），并同步清掉内存 IR 缓存
    removed_docs = db.delete_task(tid)
    for did in removed_docs:
        _doc_registry.pop(did, None)
    return {"ok": True, "tasks": db.list_tasks()}


@app.post("/api/tasks/{tid}/sessions")
async def api_create_task_session(tid: str, body: dict = {}):
    """在指定任务下新建会话（任务内多轮工作线程）。"""
    if not db.get_task(tid):
        raise HTTPException(404, "任务不存在")
    sid = body.get("id") or "s_" + uuid.uuid4().hex[:10]
    count = len(db.list_sessions(tid)) + 1
    db.create_session(
        sid, body.get("title", f"会话 {count}"),
        body.get("mode", _adapter.mode.value if _adapter else "small"),
        body.get("reasoning", _adapter.reasoning_setting if _adapter else "off"),
        task_id=tid,
    )
    return {"id": sid, "task_id": tid}


# ---------- 会话 ----------
@app.get("/api/sessions")
async def api_list_sessions(task_id: str | None = None):
    return db.list_sessions(task_id)


@app.post("/api/sessions")
async def api_create_session(body: dict = {}):
    sid = body.get("id") or "s_" + uuid.uuid4().hex[:10]
    db.create_session(
        sid,
        body.get("title", "新会话"),
        body.get("mode", _adapter.mode.value if _adapter else "small"),
        body.get("reasoning", _adapter.reasoning_setting if _adapter else "off"),
        task_id=body.get("task_id", "task_default"),
    )
    return {"id": sid}


@app.delete("/api/sessions/{sid}")
async def api_delete_session(sid: str):
    db.delete_session(sid)
    return {"ok": True}


@app.get("/api/sessions/{sid}/messages")
async def api_get_messages(sid: str):
    return db.get_messages(sid)


# ---------- 对话（SSE） ----------
# ---------- Plan 模式（R9 / §3.6）：只读探索 → 计划 → 三态审批 → Build 执行 ----------
@app.post("/api/plan/create")
async def api_plan_create(body: dict):
    from .plan import plan_manager
    if not _adapter:
        await _reconnect()
    task_id = str(body.get("task_id") or "")
    try:
        task = db.get_task(task_id) if task_id else None
        # 规划目标注入任务需求：让计划按这个任务的具体情况设计，而不是通用模板
        goal = str(body.get("goal") or "").strip()
        if task:
            tmeta = task.get("meta") or {}
            req = str(tmeta.get("requirement") or task.get("goal") or "").strip()
            if req and req not in goal:
                goal = f"{goal}\n任务需求描述：{req}" if goal else req
        with workspace_mod.workspace_scope(workspace_mod.task_workspace(task)):
            # R18：支持 workflow_id（模板名或 id）直接按模板骨架规划
            wf = None
            wf_ref = str(body.get("workflow_id") or "").strip()
            if wf_ref:
                wf = workflow_mod.get(wf_ref)
                if wf is None:
                    raise HTTPException(404, f"工作流「{wf_ref}」不存在")
            v = await plan_manager.create(
                goal,
                str(body.get("session_id") or ""),
                task_id,
                _adapter,
                workflow=wf,
            )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"计划生成失败：{e}")
    return {"ok": True, "plan": v}


@app.get("/api/plans")
async def api_plans(task_id: str | None = None):
    out = []
    for p in db.list_plans(task_id):
        try:
            p["plan"] = json.loads(p.get("plan_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            p["plan"] = {}
        out.append(p)
    return {"plans": out}


@app.get("/api/plan/{plan_id}")
async def api_plan_get(plan_id: str):
    from .plan import plan_manager
    try:
        return {"ok": True, "plan": plan_manager.view(plan_id)}
    except KeyError:
        raise HTTPException(404, "计划不存在")


@app.post("/api/plan/{plan_id}/decide")
async def api_plan_decide(plan_id: str, body: dict):
    from .plan import plan_manager
    try:
        v = plan_manager.decide(plan_id, str(body.get("decision") or ""),
                                str(body.get("feedback") or ""))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "plan": v}


@app.post("/api/plan/{plan_id}/regenerate")
async def api_plan_regenerate(plan_id: str, body: dict):
    from .plan import plan_manager
    if not _adapter:
        await _reconnect()
    try:
        current = plan_manager.view(plan_id)
        task = db.get_task(current.get("task_id", ""))
        with workspace_mod.workspace_scope(workspace_mod.task_workspace(task)):
            v = await plan_manager.regenerate(plan_id, _adapter,
                                              str(body.get("feedback") or ""))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "plan": v}


@app.post("/api/plan/{plan_id}/execute")
async def api_plan_execute(plan_id: str):
    """Build 阶段 SSE：逐步执行已批准计划，实时透传工具/输出事件。"""
    from .plan import plan_manager
    if not _agent or not _adapter:
        await _reconnect()
    try:
        current = plan_manager.view(plan_id)
    except KeyError:
        raise HTTPException(404, "计划不存在")
    task = db.get_task(current.get("task_id", ""))
    try:
        workspace_path = workspace_mod.task_workspace(task)
    except workspace_mod.WorkspaceError as exc:
        raise HTTPException(400, str(exc))
    lock_key = str(current.get("session_id") or f"plan:{plan_id}")
    await _acquire_session_lock(lock_key)
    try:
        ctx = _new_run_context(_agent.guard, lock_key, str(current.get("task_id") or ""))
    except BaseException:
        _release_session_lock(lock_key)
        raise
    completed = False

    def release() -> None:
        _active_runs.pop(ctx.run_id, None)
        _release_session_lock(lock_key)

    async def gen():
        nonlocal completed
        def pack(obj: dict) -> str:
            try:
                db.add_run_event(ctx.run_id, ctx.session_id, ctx.task_id,
                                 str(obj.get("event") or "message"),
                                 {k: v for k, v in obj.items() if k != "event"})
            except Exception:
                pass  # 日志故障不能中断正在执行的模型/工具。
            return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"
        try:
            yield pack({"event": "start", "run_id": ctx.run_id,
                        "session_id": current.get("session_id"), "plan_id": plan_id})
            p_tokens: list[str] = []
            p_tool_log: list[dict] = []
            p_done = False
            p_summary = ""
            p_goal = str(current.get("goal") or "")
            with workspace_mod.workspace_scope(workspace_path):
                async for ev in plan_manager.execute(plan_id, _agent, _adapter, run_context=ctx):
                    t = ev.get("event")
                    if t == "token":
                        p_tokens.append(ev.get("text", ""))
                    elif t == "tool_end":
                        p_tool_log.append({"name": ev.get("name"), "ok": ev.get("ok")})
                    elif t == "plan_done":
                        p_done = ev.get("status") == "done"
                        p_summary = str(ev.get("summary") or "")
                    yield pack(ev)
            # F-44：计划执行完成后自动复核转入后台，结果落 run_events，
            # 不再阻塞计划执行流的收尾（[DONE] 立即下发）。
            p_task = db.get_task(str(current.get("task_id") or "")) if current.get("task_id") else None
            if p_task and p_done and p_summary:
                p_req = str((p_task.get("meta") or {}).get("requirement") or p_goal or p_task.get("goal") or "")
                spawn_bg(_review_bg(ctx.run_id, ctx.session_id, ctx.task_id,
                                    p_req or p_goal, p_summary, p_tool_log, p_task))
        except ValueError as e:
            completed = True
            yield pack({"event": "error", "text": f"计划执行失败：{e}"})
            yield "data: [DONE]\n\n"
        except asyncio.CancelledError:
            if ctx.is_cancelled:
                db.update_plan(plan_id, status="cancelled")
                yield pack({"event": "error", "text": "计划执行已取消", "code": "run_cancelled"})
            else:
                raise
        else:
            completed = True
            yield "data: [DONE]\n\n"
        finally:
            if not completed:
                _cancel_run_context(ctx)
                try:
                    if plan_manager.view(plan_id).get("status") == "building":
                        db.update_plan(plan_id, status="cancelled")
                except Exception:
                    pass  # 客户端断开时的状态收尾不能影响连接清理。
            release()

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.delete("/api/plan/{plan_id}")
async def api_plan_delete(plan_id: str):
    db.delete_plan(plan_id)
    return {"ok": True}


# ---------- per-tool 权限矩阵 + Windows 沙箱 ----------
@app.get("/api/permission/rules")
async def api_permission_rules():
    return {"rules": (config.load_config().get("permission") or {}).get("rules") or []}


@app.post("/api/permission/rules")
async def api_set_permission_rules(body: dict):
    return await api_set_permission({"rules": body.get("rules")})


@app.get("/api/sandbox")
async def api_sandbox():
    from .sandbox import sandbox_status
    return sandbox_status()


@app.get("/api/ocr/status")
async def api_ocr_status():
    from .docs.ocr import ocr_status
    return ocr_status()


@app.post("/api/sandbox/test")
async def api_sandbox_test():
    """真实执行一条命令，回报 Job Object 与受限令牌是否生效（验收用）。

    实测含多个同步 subprocess（最长可阻塞 ~90s），必须放进线程池执行，
    否则会冻结整个事件循环——所有会话的 SSE / 取消 / 权限接口一起挂起。
    """
    return await asyncio.to_thread(_sandbox_test_sync)


def _sandbox_test_sync():
    """沙箱实测的同步实现（仅供 api_sandbox_test 在线程池中调用）。"""
    import os
    import subprocess as sp
    from .agent.tools import tool_bash
    from .sandbox import try_spawn_restricted
    from . import config as _cfg
    cmd = "Write-Output SANDBOX_OK" if os.name == "nt" else "echo SANDBOX_OK"
    res = tool_bash(cmd)
    out: dict = {"ok": res.ok, "content": (res.content or "")[:300], "meta": res.meta}

    # 受限令牌实测：比较普通令牌与受限令牌下 whoami /priv 的权限列表
    if os.name == "nt":
        try:
            cwd = str(_cfg.get_workspace_dir())
            base = sp.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", "whoami /priv"],
                capture_output=True, text=True, encoding="utf-8", errors="ignore",
                timeout=30,
            ).stdout
            child, notice = try_spawn_restricted(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", "whoami /priv"], cwd)
            if child is not None:
                import time as _t
                from .sandbox import SandboxSession
                sb = SandboxSession()
                sb.start()
                sb.attach_handle(child.hProcess)
                child.resume()
                lines = []
                deadline = _t.monotonic() + 30
                while _t.monotonic() < deadline:
                    kind = child.next_line(5)
                    if kind == ("timeout",):
                        continue
                    if kind == ("eof",):
                        break
                    lines.append(kind[0])
                code = child.wait()
                sb.terminate()
                child.close()
                sb.close()
                rt_out = "\n".join(lines)

                def _privs(text: str) -> set[str]:
                    s: set[str] = set()
                    for ln in text.splitlines():
                        parts = ln.split()
                        if len(parts) >= 2 and parts[0].startswith("Se"):
                            s.add(parts[0].rstrip(","))
                    return s
                removed = sorted(_privs(base) - _privs(rt_out))
                out["restricted_token"] = {
                    "mode": notice, "exit_code": code,
                    "job_attached": sb.assigned,
                    "privileges_removed": removed,
                    "ok": bool(removed or code == 0),
                }
            else:
                out["restricted_token"] = {"mode": "", "ok": False, "reason": notice or "未启用"}
        except Exception as e:
            out["restricted_token"] = {"mode": "", "ok": False, "reason": f"实测异常：{e}"}
    return out


# ---------- 预算计量账本（P3） ----------
@app.get("/api/ledger")
async def api_ledger():
    return db.ledger_summary()


# ---------- 会话 fork / 导出（P3） ----------
@app.post("/api/sessions/{sid}/fork")
async def api_fork_session(sid: str, body: dict | None = None):
    new_id = "s_" + uuid.uuid4().hex[:10]
    if not db.fork_session(sid, new_id, str((body or {}).get("title") or "")):
        raise HTTPException(404, "源会话不存在")
    return {"ok": True, "session_id": new_id}


@app.get("/api/sessions/{sid}/export")
async def api_export_session(sid: str):
    s = db.get_session(sid)
    if not s:
        raise HTTPException(404, "会话不存在")
    return {"format": "sparrowwork/v1", "session": s,
            "messages": db.get_messages(sid, limit=10000)}


# ---------- 推理开关启动自检（§3.2 / §8） ----------
@app.post("/api/model/reasoning/selfcheck")
async def api_reasoning_selfcheck():
    from .selfcheck import run_selfcheck
    if not _adapter:
        await _reconnect()
    return await run_selfcheck(_adapter, _profile)


# ---------- 分步编排断点状态（P3 / §8） ----------
@app.get("/api/steps/state")
async def api_steps_state(doc_id: str, question: str):
    return {"state": db.get_step_state(doc_id, question)}


@app.delete("/api/steps/state")
async def api_steps_clear(doc_id: str, question: str):
    db.clear_step_state(doc_id, question)
    return {"ok": True}


# ---------- 角色化子代理并行（R10 / P3） ----------
@app.post("/api/agents/run")
async def api_agents_run(body: dict):
    from .agents import run_agents
    if not _adapter:
        await _reconnect()
    goal = str(body.get("goal") or "").strip()
    if not goal:
        raise HTTPException(400, "goal 不能为空")
    roles = [str(r) for r in (body.get("roles") or ["doc", "code", "review"])]
    task = db.get_task(str(body.get("task_id") or ""))
    try:
        workspace_path = workspace_mod.task_workspace(task)
    except workspace_mod.WorkspaceError as exc:
        raise HTTPException(400, str(exc))
    try:
        with workspace_mod.workspace_scope(workspace_path):
            return await run_agents(goal, roles, _adapter,
                                    max_concurrency=int(body.get("max_concurrency") or 3), loop=_agent)
    except Exception as e:
        raise HTTPException(500, f"子代理执行失败：{e}")


@app.post("/api/chat")
async def api_chat(body: dict):
    session_id = str(body.get("session_id") or "s_" + uuid.uuid4().hex[:10])
    question = str(body.get("message") or "").strip()
    if not question:
        raise HTTPException(400, "message 不能为空")
    # 在读取历史和写入用户消息前取锁，避免同会话并发请求乱序。
    await _acquire_session_lock(session_id)
    if not _agent or not _adapter:
        try:
            await _reconnect()
        except BaseException:
            _release_session_lock(session_id)
            raise
    sess = db.get_session(session_id) or {}
    task_id = str(sess.get("task_id") or body.get("task_id") or "")
    try:
        ctx = _new_run_context(_agent.guard, session_id, task_id)
    except BaseException:
        _release_session_lock(session_id)
        raise

    released = False

    def release() -> None:
        # 幂等：异常路径与 producer 收尾可能都会调用，重复释放会把锁记数扣穿。
        nonlocal released
        if released:
            return
        released = True
        _active_runs.pop(ctx.run_id, None)
        _release_session_lock(session_id)

    try:
        return await _prepare_chat(body, session_id, question, ctx, release)
    except BaseException:
        _cancel_run_context(ctx)
        release()
        raise


async def _prepare_chat(body: dict, session_id: str, question: str, ctx: RunContext,
                        release: Callable[[], None]) -> StreamingResponse:
    if not db.get_session(session_id):
        db.create_session(session_id, task_id=body.get("task_id", "task_default"))

    # R1/R2 任务上下文：工作路径（ContextVar 随请求任务上下文生效与销毁）
    # + 目标/需求/规划摘要 + 任务记忆注入 system。
    sess0 = db.get_session(session_id) or {}
    task_id = str(sess0.get("task_id") or body.get("task_id") or "")
    task = db.get_task(task_id) if task_id else None
    try:
        workspace_path = workspace_mod.task_workspace(task)
    except workspace_mod.WorkspaceError as exc:
        raise HTTPException(400, str(exc))
    task_sys_msgs: list[ChatMessage] = []
    if task:
        meta0 = task.get("meta") or {}
        ctx_lines: list[str] = []
        if task.get("goal"):
            ctx_lines.append(f"任务目标：{task['goal']}")
        if meta0.get("requirement"):
            ctx_lines.append(f"需求描述：{meta0['requirement']}")
        # 规划上下文：从 PlanManager 取该任务最新已批准的计划注入 system，
        # 让 AgentLoop 知道自己在按哪份计划推进。旧 meta.plan 字段不再读取。
        try:
            recent = db.list_plans(task_id, limit=5)
        except Exception:
            recent = []
        approved_plan = next(
            (p for p in recent if p.get("status") in ("approved", "building")),
            None,
        )
        if approved_plan:
            plan_json = approved_plan.get("plan") if isinstance(approved_plan.get("plan"), dict) else {}
            if plan_json.get("goal"):
                ctx_lines.append(f"任务规划目标：{plan_json['goal']}")
            step_titles = [s.get("title") for s in (plan_json.get("steps") or [])
                           if isinstance(s, dict) and s.get("title")]
            if step_titles:
                ctx_lines.append("已批准的规划步骤：" + " → ".join(step_titles[:8]))
        # 记忆注入前先归一化去重（蒸馏可能产生语义相同的重复条目），manual 手动记忆优先
        task_mems = db.list_task_memories(task_id, limit=30)
        seen_mem: set[str] = set()
        deduped: list[dict] = []
        for m in task_mems:
            key = "".join(str(m.get("content") or "").split()).lower()
            if not key or key in seen_mem:
                continue
            seen_mem.add(key)
            deduped.append(m)
        deduped.sort(key=lambda m: 0 if m.get("source") == "manual" else 1)
        task_mems = deduped[:12]
        if task_mems:
            ctx_lines.append("任务记忆（跨会话沉淀，供参考）：")
            ctx_lines += [f"- {m['content']}" for m in task_mems]
        if ctx_lines:
            task_sys_msgs.append(ChatMessage(role="system",
                                             content="[任务上下文]\n" + "\n".join(ctx_lines)))
            if task.get("workspace"):
                task_sys_msgs.append(ChatMessage(
                    role="system",
                    content=f"[当前任务工作路径] {task['workspace']}\n"
                            "文件与命令操作都应在此路径下进行（相对路径基于它解析）。",
                ))

    # 从 DB 恢复历史（reasoning 不入历史）
    raw_history = db.get_messages(session_id, limit=100)
    history: list[ChatMessage] = []
    for m in raw_history:
        if m["role"] == "system":
            continue
        # DB 里 assistant.tool_calls 存的是工具执行日志（{"name","ok"}），不是 OpenAI
        # tool_calls 结构；历史里也没有与之配对的 tool 消息。原样回灌会让 DeepSeek
        # 等严格校验的端点返回 422。历史只需要最终回复文本，一律不回灌 tool_calls。
        history.append(ChatMessage(role=m["role"], content=m["content"]))
    # 任务上下文插在最前（在文档上下文之前），system 消息由 AgentLoop 合并为单条
    if task_sys_msgs:
        history[:0] = task_sys_msgs

    # 文档上下文注入：兼容单 doc_id 与多附件 doc_ids
    doc_ids: list[str] = []
    raw_ids = body.get("doc_ids") or []
    if not isinstance(raw_ids, list):
        raw_ids = [raw_ids]
    for value in [*raw_ids, body.get("doc_id")]:
        if isinstance(value, str) and value not in doc_ids:
            doc_ids.append(value)
    doc_irs: list[tuple[str, DocumentIR, str]] = []  # (doc_id, ir, 原始文件名)
    for doc_id in doc_ids[:8]:  # 最多注入 8 个附件文档
        ir = _doc_registry.get(doc_id)
        if not ir:
            # 启动恢复可能失败，按需从磁盘 IR 补载，保证文档上下文不丢
            row = db.get_document(doc_id)
            if row:
                try:
                    ir = DocumentIR.load(Path(row["ir_path"]))
                    _doc_registry[doc_id] = ir
                except Exception:
                    ir = None
        if not ir:
            continue
        row = db.get_document(doc_id)
        doc_name = str(row["name"]) if row and row["name"] else doc_id
        doc_irs.append((doc_id, ir, doc_name))

    # 长上下文模型：所有附件合计在可用输入预算 60% 以内时直接注入全文——
    # 无需 doc_search 检索、无需分步切片；超预算才退回「大纲 + doc_search 检索」模式。
    inline_all = False
    if doc_irs:
        try:
            avail = ctx.guard.token_budget.available_input(system_tokens=0, tool_tokens=0)
        except Exception:
            avail = 16000
        total_doc_tokens = sum(ir.total_tokens for _, ir, _ in doc_irs)
        inline_all = total_doc_tokens <= max(2000, int(avail * 0.6))

    for doc_id, ir, doc_name in doc_irs:
        # 附件落盘路径：上传时文件被改名为 doc_xxx.docx 存进 data/docs，
        # agent 想用 read/grep 直接访问原文件时必须知道这个路径，否则「工具找不到文件」。
        row_p = db.get_document(doc_id)
        stored_path = str(row_p.get("source") or "") if row_p else ""
        path_line = f"\n原始文件已保存至：{stored_path}（可直接用 read 工具读取该路径）" if stored_path else ""
        if inline_all:
            full_text = "\n\n".join(b.content for b in ir.blocks)
            history.append(ChatMessage(
                role="system",
                content=(
                    f"已加载文档全文：《{doc_name}》（约 {ir.total_tokens} token，内容已完整注入）。"
                    f"回答时直接引用全文内容，无需调用 doc_search 检索。{path_line}\n\n{full_text}"
                ),
            ))
        else:
            outline_text = "\n".join(f"- {o.title}" for o in ir.outline[:20])
            history.append(ChatMessage(
                role="system",
                content=(
                    f"已加载文档：《{doc_name}》（ID：{doc_id}，仅调用 doc_search 时使用），"
                    f"共 {len(ir.blocks)} 块，约 {ir.total_tokens} token。\n"
                    f"大纲：\n{outline_text}\n"
                    f"获取细节先用 doc_search 浏览（keyword 留空），再用关键词精检索；"
                    f"keyword 支持多个关键词（空格分隔）。不要仅凭大纲猜测内容。"
                ),
            ))

    # @ 上下文引用（F-14）：用户在输入区以 @ 选择的工作区文件 / 任务记忆，
    # 以系统消息形式告知 agent 路径清单，agent 可直接用 read/grep 处理。
    raw_mentions = body.get("mentions") or []
    if not isinstance(raw_mentions, list):
        raw_mentions = [raw_mentions]
    mentions = [str(x).strip() for x in raw_mentions if str(x).strip()][:10]
    if mentions:
        history.append(ChatMessage(
            role="system",
            content="[用户引用的上下文] 本轮消息中用户明确引用了以下路径/条目，请优先围绕它们工作：\n"
                    + "\n".join(f"- {x}" for x in mentions),
        ))

    # R19 用户画像注入：跨任务稳定特征压缩成一段 system 提示，影响称呼/详略/技术默认值。
    # 画像为空时不注入，避免给小模型塞无用上下文。
    persona_prompt = persona_mod.to_prompt()
    if persona_prompt:
        history.append(ChatMessage(role="system", content=persona_prompt))

    # 多模态：图片附件（data:image/... base64）仅在模型画像支持视觉时送入 image_url 段；
    # 纯文本模型不静默丢弃，而是明确提示用户切换模型或启用 OCR。
    raw_images = body.get("images") or []
    if not isinstance(raw_images, list):
        raw_images = [raw_images]
    images = [str(x) for x in raw_images[:4] if str(x).startswith("data:image/")]
    vision_ok = bool(_profile and getattr(_profile, "is_multimodal", False))
    user_content: Any = None
    if images and vision_ok:
        user_content = [{"type": "text", "text": question}] + [
            {"type": "image_url", "image_url": {"url": u}} for u in images
        ]

    reasoning_override = body.get("reasoning")
    reasoning = ReasoningMode(reasoning_override) if reasoning_override in ("auto", "off", "on") else None
    tools = body.get("tools")
    # 带文档附件且未显式指定工具时收窄工具集：小模型容易被 glob/bash 带偏，
    # 但必须保留读取类工具（doc_search + read/grep/list_dir）——
    # 「总结文档」之外用户常要求「处理/对比/落盘」文件，只剩 doc_search 会导致模型无工具可用。
    if doc_ids and not tools:
        tools = ["doc_search", "read", "grep", "list_dir"]

    # 首条消息自动生成会话标题（WorkBuddy 风格会话列表）
    if not raw_history:
        title = question.replace("\n", " ").strip()[:24]
        db.update_session(session_id, title=title or "新会话")

    db.add_message(session_id, "user", question)

    def pack(obj: dict) -> str:
        """序列化一条 SSE 事件并落库。放在 sse_stream 外层：producer 的异常分支也要用。"""
        try:
            db.add_run_event(ctx.run_id, ctx.session_id, ctx.task_id,
                             str(obj.get("event") or "message"),
                             {k: v for k, v in obj.items() if k != "event"})
        except Exception:
            pass  # 日志故障不能中断正在执行的模型/工具。
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

    async def sse_stream():
        nonlocal tools
        full_content = ""
        tool_log = []
        reasoning_log = ""
        event_count = 0
        had_error = False
        real_usage: dict = {}

        yield pack({"event": "start", "session_id": session_id, "run_id": ctx.run_id,
                    "mode": _adapter.mode.value, "reasoning": _adapter.reasoning_setting})
        if images and not vision_ok:
            yield pack({"event": "notice", "text":
                        f"已附带 {len(images)} 张图片，但当前模型画像为纯文本，未送入视觉通道；"
                        "可切换到多模态模型，或安装 Tesseract 后走 OCR 降级。"})

        # Plan 模式前置（R9 三态审批）：任务【有显式需求】但还没有 awaiting_approval
        # 或 approved 的 plan 时——本轮先生成一份完整计划推给用户，然后立刻结束，
        # 不调用 AgentLoop、不写文件。等用户在审批点 approve 后再继续对话。
        # 这是对旧 R3「现场生成 plan + 注入 system + 静默继续执行」的直接替换。
        # 触发条件只看 meta.requirement（用户显式填写的需求描述），不看 task.goal——
        # goal 可能是 DB 初始化时给 task_default 灌的占位符，不该强迫审批。
        if task:
            from .plan import plan_manager
            tmeta = task.get("meta") or {}
            has_req = str(tmeta.get("requirement") or "").strip()
            # R18 工作流唤醒：显式 workflow_id > `/工作流 名称` 前缀 > trigger_keywords 命中。
            wf = None
            explicit_wid = str(body.get("workflow_id") or "").strip()
            wf_question = question or ""
            if not explicit_wid:
                m = re.match(r"^/工作流\s*(\S+)", wf_question)
                if m:
                    explicit_wid = m.group(1)
                    wf_question = wf_question[m.end():].strip() or wf_question
            if explicit_wid:
                wf = workflow_mod.get(explicit_wid)
            elif has_req:
                # 关键词自动命中仅在任务有显式需求时生效，避免普通聊天被"修复""报错"
                # 这类高频词劫持成计划审批。显式 /工作流 或 workflow_id 不受此限。
                wf = workflow_mod.match(wf_question)
            recent_plans = db.list_plans(task_id, limit=5) if task_id else []
            active_plan = next(
                (p for p in recent_plans
                 if p.get("status") in ("awaiting_approval", "approved", "building")),
                None,
            )
            if (has_req or wf is not None) and active_plan is None:
                goal_for_plan = has_req or wf_question or (wf.get("name") if wf else "")
                if question and question not in goal_for_plan:
                    goal_for_plan = f"{question}\n任务需求描述：{has_req}" if has_req else question
                try:
                    with workspace_mod.workspace_scope(workspace_path):
                        plan_view = await plan_manager.create(
                            goal_for_plan, session_id, task_id, _adapter, workflow=wf,
                        )
                except Exception as e:
                    yield pack({"event": "error",
                                "text": f"生成计划失败：{str(e)[:200]}"})
                    yield "data: [DONE]\n\n"
                    return
                # 完整计划推给前端审批卡：human_readable 已经拼好目标/步骤/风险。
                text = "已为该任务生成一份计划，请审批后再执行。"
                if plan_view.get("workflow_id"):
                    text = f"已按工作流「{plan_view['workflow_id']}」生成计划，请审批后再执行。"
                yield pack({"event": "plan_generated", "plan": plan_view, "text": text})
                yield "data: [DONE]\n\n"
                return
            elif active_plan is not None and active_plan.get("status") == "awaiting_approval":
                # 已生成但还没批：不要再调模型，直接把当前计划再推一次提醒用户。
                try:
                    pv = plan_manager.view(active_plan["id"])
                    yield pack({"event": "plan_awaiting_approval", "plan": pv,
                                "text": "该任务已有一份待审批计划，请先批准、拒绝或要求重新规划。"})
                except Exception:
                    pass

        # 超限文档分步自动编排（R7 / P1 收尾①）：仅小模型模式自动触发，
        # 大模型按设计不做上下文控制。多文档时取第一个超限文档走分步。
        use_steps = False
        step_ir = None
        step_doc_id = ""
        if _adapter.mode == ContextMode.SMALL:
            for did in doc_ids:
                ir = _doc_registry.get(did)
                if ir and ir.preflight(_adapter.small_budget)["over_limit"]:
                    use_steps, step_ir, step_doc_id = True, ir, did
                    break

        if use_steps:
            from .docs.step_runner import run_document_steps
            async for ev in run_document_steps(
                question=question,
                doc_id=step_doc_id,
                ir=step_ir,
                adapter=_adapter,
                budget=_adapter.small_budget,
                run_context=ctx,
            ):
                event_count += 1
                t = ev.get("event")
                if t == "token":
                    full_content += ev.get("text", "")
                elif t == "done":
                    full_content = ev.get("content") or full_content
                    real_usage = ev.get("usage") or real_usage
                elif t == "error":
                    had_error = True
                yield pack(ev)
        else:
            # 技能渐进加载：登记全部简介，命中时注入全文；技能声明的工具集约束生效
            all_skills = skill_mod.discover_skills()
            enabled = skill_mod.enabled_skill_ids()
            brief = skill_mod.skills_brief(all_skills, enabled)
            # 单独调用技能（F-13）：body.skill_id 指定时强制注入该技能全文；
            # / 或 @ 唤醒（F-14b）：body.wake_skills 数组同样强制注入
            forced_skill = None
            forced_id = str(body.get("skill_id") or "").strip()
            if forced_id:
                forced_skill = next((s for s in all_skills if s.id == forced_id), None)
            wake_ids = body.get("wake_skills")
            if not isinstance(wake_ids, list):
                wake_ids = []
            wake_skills = []
            for wid in [str(x).strip() for x in wake_ids if str(x).strip()][:5]:
                if wid != forced_id:
                    ws = next((s for s in all_skills if s.id == wid), None)
                    if ws:
                        wake_skills.append(ws)
            hits = ([forced_skill] if forced_skill
                    else skill_mod.match_skills(question, all_skills, enabled))
            if wake_skills:
                hits = list(dict.fromkeys((hits or []) + wake_skills))
            if brief and not doc_ids and not forced_skill:  # 文档问答时已有专用提示，避免重复
                history.append(ChatMessage(role="system", content=brief))
            if hits:
                history.append(ChatMessage(role="system", content=skill_mod.skill_full_prompt(hits)))
                allowed = set().union(*[set(s.allowed_tools) for s in hits if s.allowed_tools])
                if allowed and not tools:
                    tools = sorted(allowed | {"system_info"})  # 始终保留环境探测能力
                yield pack({"event": "notice", "text": "已加载技能：" + "、".join(s.name for s in hits)})

            # 专家注入：激活的专家长期生效；未激活但命中关键词时提示可激活（唤醒模式）
            active_eid = expert_mod.active_expert_id()
            active_expert = expert_mod.get_expert(active_eid) if active_eid else None
            if active_expert and not doc_ids:
                history.append(ChatMessage(role="system",
                                           content=expert_mod.expert_system_prompt(active_expert)))
                yield pack({"event": "notice", "text": f"专家「{active_expert.name}」已接管本次对话"})
                if active_expert.skills:  # 联动专家关联技能
                    linked = [s for s in all_skills if s.id in active_expert.skills]
                    if linked:
                        history.append(ChatMessage(role="system",
                                                   content=skill_mod.skill_full_prompt(linked)))
            else:
                wake_experts = expert_mod.match_experts(question)
                if wake_experts:
                    yield pack({"event": "notice",
                                "text": "检测到匹配专家：" + "、".join(e.name for e in wake_experts)
                                        + "（可在 Agent 设置 → 专家 中激活）"})

            # 自定义角色设定（用户在个人画像里配置的人设/要求）
            try:
                custom_persona = str(((config.load_config().get("persona") or {})
                                      .get("custom_prompt")) or "").strip()
            except Exception:
                custom_persona = ""
            if custom_persona:
                history.insert(0, ChatMessage(role="system",
                                              content="[用户自定义角色设定] 请严格遵循：\n" + custom_persona))

            # MCP 工具只快照到当前运行，绝不修改 AgentLoop 全局共享状态。
            mgr = get_mcp_manager()
            if mgr.tools and not doc_ids:
                ctx.mcp_tools = dict(mgr.handlers())
                ctx.mcp_schemas = dict(mgr.schemas())
            else:
                ctx.mcp_tools = {}
                ctx.mcp_schemas = {}

            # MCP 唤醒（F-31）：需求文本命中「未连接的已配置服务」时自动连接并快照工具
            try:
                _mcp_servers = ((config.load_config().get("extensions") or {})
                                .get("mcp") or {}).get("servers") or {}
                _qn = question.lower()
                hit_sids = [
                    sid for sid, scfg in _mcp_servers.items()
                    if scfg.get("enabled") is not False and sid not in mgr.clients
                    and re.sub(r"\s+", "", sid.lower()) in re.sub(r"\s+", "", _qn)
                ]
                if hit_sids and not doc_ids:
                    yield pack({"event": "notice", "text": "正在唤醒 MCP 服务：" + "、".join(hit_sids) + "…"})
                    await mgr.connect_all()
                    got_tools = [t.name for t in mgr.tools.values() if t.server in hit_sids]
                    if got_tools:
                        ctx.mcp_tools = dict(mgr.handlers())
                        ctx.mcp_schemas = dict(mgr.schemas())
                        yield pack({"event": "notice",
                                    "text": f"已唤醒 MCP 服务：{hit_sids[0]}（{len(got_tools)} 个工具可用）"})
                    else:
                        err = str(mgr.errors.get(hit_sids[0]) or "连接失败")
                        yield pack({"event": "notice",
                                    "text": f"MCP 唤醒失败：{err[:120]}"})
            except Exception as _wake_err:
                yield pack({"event": "notice", "text": f"MCP 唤醒异常：{str(_wake_err)[:120]}"})

            async for ev in _agent.run(
                user_input=question,
                history=history,
                tools=tools,
                reasoning=reasoning,
                doc_ids=doc_ids,
                user_content=user_content,
                run_context=ctx,
            ):
                event_count += 1
                if ev.type == "token":
                    full_content += ev.data.get("text", "")
                elif ev.type == "reasoning":
                    reasoning_log += ev.data.get("text", "")
                elif ev.type == "tool_end":
                    tool_log.append({"name": ev.data.get("name"), "ok": ev.data.get("ok")})
                elif ev.type == "error":
                    had_error = True
                if ev.type == "done":
                    full_content = ev.data.get("content") or full_content
                    real_usage = ev.data.get("usage") or real_usage

                yield pack(ev.to_sse())

        # 失败轮次不落空助手消息，避免历史里留下无法解释的空白气泡。
        # tool_log 仅用于个人画像统计，不是 OpenAI tool_calls 结构，不能回灌给模型（见上文历史恢复）。
        if full_content and not had_error:
            db.add_message(session_id, "assistant", full_content, tool_calls=tool_log or None)
            # R2 任务记忆自动提炼：后台执行，不阻塞 [DONE]
            if task:
                spawn_bg(_distill_task_memory(task_id, question, full_content, tool_log))
            # R19 用户画像自动提炼（跨任务稳定信号）：与任务记忆并列，后台执行
            spawn_bg(_distill_user_profile(question, full_content))
        # F-44 任务完成复核：本轮实际动手（有工具调用）且正常结束时转入后台执行，
        # 不再阻塞 [DONE]；结果落 run_events，轨迹视图与历史回放仍可见。
        if task and full_content and not had_error and tool_log:
            spawn_bg(_review_bg(ctx.run_id, session_id, str(task_id), question,
                                full_content, tool_log, task))
        # 先取 AgentLoop 实测 breakdown 快照，再调 usage（usage 内部会重新 measure，顺序不能反）
        run_guard = ctx.guard or _agent.guard
        real_budget = (
            run_guard.token_budget.last_breakdown.to_dict()
            if run_guard.token_budget.last_breakdown else None
        )
        # 预算计量账本：优先用模型返回的真实 prompt/completion_tokens，
        # 分步编排没有原始 usage 时退回本地 breakdown 的 sent_tokens 估算。
        prompt_t = int(real_usage.get("prompt_tokens") or 0)
        completion_t = int(real_usage.get("completion_tokens") or 0)
        if not prompt_t and real_budget:
            prompt_t = int(real_budget.get("sent_tokens") or real_budget.get("input_tokens") or 0)
        sess = db.get_session(session_id) or {}
        db.ledger_add(
            session_id, sess.get("task_id") or "",
            _adapter.model_id if _adapter else "",
            prompt_t, completion_t,
            role="steps" if use_steps else "chat",
        )
        yield pack({
            "event": "final",
            "content": full_content,
            "session_id": session_id,
            "usage": run_guard.usage(history + [ChatMessage("user", question)]),
            "budget": real_budget,
            "usage_real": real_usage,
        })
        yield "data: [DONE]\n\n"

    # 生产者-消费者：任务运行放在独立 asyncio.Task 中，客户端断开（崩溃恢复/重载）
    # 不再取消运行——任务在后台继续跑完并照常写库；事件无人消费时只在内存里丢，不堆积。
    producer_done = asyncio.Event()
    events = SseEventQueue()
    completed = False

    async def producer():
        nonlocal completed
        try:
            with workspace_mod.workspace_scope(workspace_path):
                async for chunk in sse_stream():
                    if chunk == "data: [DONE]\n\n":
                        completed = True
                    events.put(chunk)
        except asyncio.CancelledError:
            _cancel_run_context(ctx)  # 显式取消（停止按钮等）才走这里
        except Exception as e:
            try:
                events.put(pack({"event": "error", "text": f"运行异常：{type(e).__name__}: {e}"}))
            except Exception:
                pass  # 事件投递失败不影响收尾
        finally:
            events.finish()  # 结束哨兵
            # 会话锁必须保留到运行真正结束：断开连接后运行仍在跑，
            # 提前释放会让同一会话被两条运行同时写入。
            release()

    producer_task = asyncio.create_task(producer())

    async def scoped_stream():
        try:
            while True:
                chunk = await events.get()
                if chunk is None:
                    producer_done.set()
                    break
                yield chunk
        finally:
            if not producer_task.done():
                # 客户端断开：不取消运行（结果照常入库），但停止把事件堆进内存
                events.close_consumer()

    return StreamingResponse(scoped_stream(), media_type="text/event-stream")


@app.get("/api/health")
async def health():
    return {"status": "ok", "mock": USE_MOCK, "adapter": _adapter.model_id if _adapter else None}


@app.post("/api/ui/error")
async def api_ui_error(payload: dict):
    """前端 ErrorBoundary 上报渲染异常：落盘 data/logs/ui_errors.log 供定位白屏/崩溃根因。"""
    try:
        log_dir = config.ROOT / "data" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        entry = {
            "time": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
            "message": str(payload.get("message") or "")[:2000],
            "stack": str(payload.get("stack") or "")[:4000],
            "component_stack": str(payload.get("component_stack") or "")[:6000],
            "version": str(payload.get("version") or ""),
            "url": str(payload.get("url") or ""),
        }
        with (log_dir / "ui_errors.log").open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(f"[ui-error] {entry['message'][:200]}", flush=True)
        return {"ok": True}
    except Exception as e:  # 上报失败不影响前端
        return {"ok": False, "error": str(e)}


def main():
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser(description="SparrowWork Engine")
    parser.add_argument("--mock", action="store_true", help="使用内置 Mock 模型（联调用）")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    global USE_MOCK
    USE_MOCK = args.mock
    cfg = config.load_config()["server"]
    uvicorn.run(
        app,
        host=args.host or cfg["host"],
        port=args.port or cfg["port"],
    )


if __name__ == "__main__":
    main()
