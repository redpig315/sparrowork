"""交互式权限仲裁：危险命令不再直接拒绝，而是暂停 Agent Loop 等待用户确认。

设计要点
--------
* SSE 是单向流，服务端无法"回问"。因此 AgentLoop 在遇到高风险工具时先 yield
  一个 ``permission_request`` 事件，再 ``await`` 本模块的 Future；前端通过
  ``POST /api/permission/decide`` 提交决定，事件被 set，SSE 流随即继续执行。
* 三态决策 allow / deny / ask：低风险自动放行；高风险默认 ask（而不是旧版直接
  deny），用户批准后才真正执行（含删除、Shell 命令）。
* ``always`` 记住命令签名并落盘（config.json ``permission.always_rules``），
  重启后同类命令不再重复询问。
"""
from __future__ import annotations

import asyncio
import fnmatch
import re
from dataclasses import dataclass, field
from typing import Any

# 删除 / 覆盖 / 格式化等不可逆操作的关键词（用于醒目警告，不影响是否询问）
_DANGER_PATTERNS = (
    "rm ", "rm -", "remove-item", "del ", "erase ", "unlink", "shutil.rmtree",
    "format ", "mkfs", "diskpart", "rd /s", "rmdir /s", "drop table",
    "truncate", "git reset --hard", "git clean -", "删除", "清空", "格式化",
)


@dataclass
class _Pending:
    request_id: str
    signature: str
    event: asyncio.Event = field(default_factory=asyncio.Event)
    decision: str = "deny"  # allow | deny | always | timeout | cancelled
    # permission_request 事件的完整 payload（name/command/args/timeout 等），
    # 页面刷新后前端据此重建确认卡
    detail: dict = field(default_factory=dict)


def _load_always() -> set[str]:
    """启动时从 config.json 恢复 always 规则（permission.always_rules）。"""
    try:
        from . import config
        rules = (config.load_config().get("permission") or {}).get("always_rules")
        if isinstance(rules, list):
            return {str(s) for s in rules if s}
    except Exception:
        pass
    return set()


def _save_always(sigs: set[str]) -> None:
    """always 规则变更后落盘；失败不打断审批流程（下次启动仅丢失新增规则）。"""
    try:
        from . import config
        config.save_config({"permission": {"always_rules": sorted(sigs)}})
    except Exception:
        pass


class PermissionBroker:
    """待确认请求的注册 / 等待 / 决议（单进程单事件循环，无需锁）。"""

    def __init__(self) -> None:
        self._pending: dict[str, _Pending] = {}
        self._always: set[str] = _load_always()

    # ---------- 始终允许 ----------
    def is_always_allowed(self, signature: str) -> bool:
        return signature in self._always

    def always_signatures(self) -> list[str]:
        return sorted(self._always)

    def clear_always(self) -> None:
        self._always.clear()
        _save_always(self._always)

    # ---------- pending 生命周期 ----------
    def create(self, request_id: str, signature: str, detail: dict | None = None) -> None:
        self._pending[request_id] = _Pending(
            request_id=request_id, signature=signature, detail=detail or {})

    def ensure(self, request_id: str, signature: str, detail: dict | None = None) -> None:
        """兼容未提前注册的调用方；已存在的请求绝不被覆盖。"""
        self._pending.setdefault(request_id, _Pending(
            request_id=request_id, signature=signature, detail=detail or {}))

    async def wait(self, request_id: str, timeout: float) -> str:
        p = self._pending.get(request_id)
        if p is None:
            return "cancelled"
        try:
            await asyncio.wait_for(p.event.wait(), timeout=max(1.0, timeout))
        except asyncio.TimeoutError:
            p.decision = "timeout"
        finally:
            self._pending.pop(request_id, None)
        return p.decision

    def decide(self, request_id: str, decision: str) -> dict[str, Any] | None:
        p = self._pending.get(request_id)
        if p is None:
            return None
        if decision == "always":
            p.decision = "always"
            self._always.add(p.signature)
            _save_always(self._always)  # 持久化：重启后同类命令不再重复询问
        elif decision == "allow":
            p.decision = "allow"
        elif decision == "cancel":
            p.decision = "cancelled"
        else:
            p.decision = "deny"
        p.event.set()
        return {"signature": p.signature, "decision": p.decision}

    def cancel(self, request_id: str) -> bool:
        return self.decide(request_id, "cancel") is not None

    def pending_ids(self) -> list[str]:
        return list(self._pending)

    def pending_details(self) -> list[dict[str, Any]]:
        """带完整 payload 的挂起请求列表（页面刷新后重建确认卡用）。"""
        return [
            {"request_id": p.request_id, "detail": dict(p.detail)}
            for p in self._pending.values()
        ]


# 全局单例（main.py 与 AgentLoop 共享）
broker = PermissionBroker()


@dataclass
class _Interaction:
    """一次 ask_user 挂起：无限期等待用户答复（D17-2 不设超时）。"""
    request_id: str
    detail: dict = field(default_factory=dict)
    event: asyncio.Event = field(default_factory=asyncio.Event)
    reply: dict = field(default_factory=lambda: {"cancelled": True})


class InteractionBroker:
    """通用交互卡（R17）：模型主动向用户提问并等待答复。

    与 PermissionBroker 的区别：
    * 不设超时（用户决策是流程的一部分，可以慢慢想）；
    * 不落 PermissionBroker 的 always 规则；
    * 取消时返回 {"cancelled": True}，模型自行决定跳过/换路径。
    复用 PermissionBroker 的挂起-回传通道形态，前端用同一套 decide 模式。
    """

    def __init__(self) -> None:
        self._pending: dict[str, _Interaction] = {}

    def create(self, request_id: str, detail: dict | None = None) -> None:
        self._pending.setdefault(request_id, _Interaction(
            request_id=request_id, detail=detail or {}))

    async def wait(self, request_id: str, detail: dict | None = None) -> dict:
        """无限期等待用户答复；生成被取消时返回 cancelled。

        detail 仅用于兼容调用方签名（AgentLoop 会把 payload 一并传入），本方法不用。
        """
        p = self._pending.get(request_id)
        if p is None:
            return {"cancelled": True}
        try:
            await p.event.wait()
        except asyncio.CancelledError:
            # 停止生成 / SSE 断开：统一按取消处理，不让计划卡在挂起态
            self._pending.pop(request_id, None)
            return {"cancelled": True}
        finally:
            self._pending.pop(request_id, None)
        return dict(p.reply)

    def decide(self, request_id: str, choice: str = "", free_text: str | None = None,
               cancelled: bool = False) -> dict | None:
        p = self._pending.get(request_id)
        if p is None:
            return None
        if cancelled:
            p.reply = {"cancelled": True}
        else:
            p.reply = {"choice": str(choice or ""), "free_text": free_text, "cancelled": False}
        p.event.set()
        return {"request_id": request_id, **p.reply}

    def cancel(self, request_id: str) -> bool:
        return self.decide(request_id, cancelled=True) is not None

    def pending_details(self) -> list[dict[str, Any]]:
        """带完整 payload 的挂起交互（页面刷新后重建交互卡用）。"""
        return [
            {"request_id": p.request_id, "detail": dict(p.detail)}
            for p in self._pending.values()
        ]


# 全局单例（main.py 与 AgentLoop 共享）
interaction_broker = InteractionBroker()


def command_signature(name: str, args: dict) -> str:
    """"始终允许"的粒度：bash 按命令首词归类，其余按工具名。

    例如 ``Get-ChildItem D:\\`` 与 ``Get-ChildItem D:\\code`` 同属
    ``bash:get-childitem``，一次「始终允许」即可覆盖同类列目录命令；
    而 ``Remove-Item`` 不会因允许列目录而被连带放行。
    """
    if name == "bash":
        cmd = str(args.get("command") or "").strip()
        first = re.split(r"\s+", cmd)[0].lower() if cmd else ""
        return f"bash:{first}"
    return name


def is_dangerous(command: str) -> bool:
    low = (command or "").lower()
    return any(p in low for p in _DANGER_PATTERNS)


def match_rule(name: str, rules: Any) -> dict | None:
    """per-tool 权限矩阵：精确名优先，其次 fnmatch 通配（如 mcp_*、*_read）。"""
    if not isinstance(rules, list):
        return None
    valid = [r for r in rules if isinstance(r, dict)
             and str(r.get("decision")) in ("allow", "ask", "deny")]
    for r in valid:  # 精确匹配优先
        if str(r.get("tool") or "") == name:
            return r
    for r in valid:  # 通配匹配按配置顺序
        if fnmatch.fnmatch(name, str(r.get("tool") or "")):
            return r
    return None


def decide_permission(name: str, risk: str, args: dict, cfg: dict, b: PermissionBroker) -> dict[str, Any]:
    """返回 {decision, signature, reason}。decision ∈ allow / deny / ask。"""
    perm = cfg.get("permission") or {}
    preset = str(perm.get("preset") or "workspace_write")
    signature = command_signature(name, args)
    command = str(args.get("command") or args.get("path") or "")
    danger = is_dangerous(command)

    # 用户配置的权限矩阵优先于一切默认策略（deny 为硬拦截，不可被批准覆盖）
    rule = match_rule(name, perm.get("rules"))
    if rule:
        d = str(rule["decision"])
        reason = (f"命中权限规则「{rule['tool']}」→ {d}。"
                  + ("该规则为硬拒绝，如需执行请到设置中心修改规则。" if d == "deny" else ""))
        return {"decision": d, "signature": signature, "reason": reason,
                "rule": str(rule["tool"])}

    if b.is_always_allowed(signature) or b.is_always_allowed(name):
        return {"decision": "allow", "signature": signature, "reason": ""}
    if preset == "full_access":
        return {"decision": "allow", "signature": signature, "reason": ""}
    if risk == "low":
        return {"decision": "allow", "signature": signature, "reason": ""}

    if danger:
        reason = "该操作包含删除 / 覆盖，可能造成不可恢复的数据丢失，请确认后再执行。"
    elif name == "bash":
        reason = "该命令将在系统 Shell 中实际执行，可能修改文件或系统设置，请确认后再执行。"
    elif preset == "readonly":
        reason = "当前为只读权限，该操作会修改内容；确认后可临时执行本次操作。"
    else:
        reason = f"该操作风险等级为 {risk}，需要你确认后才会执行。"

    # 只读预设：写操作一律询问（可批准临时执行），而不是直接拒绝。
    if preset == "readonly":
        return {"decision": "ask", "signature": signature, "reason": reason}
    if risk == "medium":
        if perm.get("confirm_medium_risk"):
            return {"decision": "ask", "signature": signature, "reason": reason}
        return {"decision": "allow", "signature": signature, "reason": ""}
    # high / unknown：默认询问，关闭开关才自动放行
    if perm.get("confirm_high_risk", True):
        return {"decision": "ask", "signature": signature, "reason": reason}
    return {"decision": "allow", "signature": signature, "reason": ""}
