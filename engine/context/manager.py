"""上下文管理：token 计数、模型画像、双模式策略、推理剥离、历史裁剪。

设计要点：
- 小模型模式：精算 token，裁剪工具结果，历史压缩，reasoning 不入历史
- 大模型模式：原生全量上下文，不做任何裁剪/压缩
- tiktoken 可选，失败时启发式估算（中文≈1.5token/字，英文≈0.25token/字符）

@author SparrowWork Contributors
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from .. import config

try:
    import tiktoken

    _ENC = tiktoken.get_encoding("cl100k_base")
except Exception:  # 离线环境无 tiktoken 时降级
    _ENC = None


class ContextMode(str, Enum):
    SMALL = "small"   # 精算治理
    LARGE = "large"   # 原生不控制


class ReasoningMode(str, Enum):
    AUTO = "auto"
    OFF = "off"
    ON = "on"


def count_tokens(text: str) -> int:
    """统计 token 数，tiktoken 优先，降级用启发式。"""
    if not text:
        return 0
    if _ENC is not None:
        try:
            return len(_ENC.encode(text))
        except Exception:
            pass
    # 启发式：CJK 字符按 1.5 token，其余按 0.28 token/字符
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    other = len(text) - cjk
    return int(cjk * 1.5 + other * 0.28) + 1


@dataclass
class ModelProfile:
    """模型能力画像。"""
    model_id: str
    context_window: int = 32768
    is_multimodal: bool = False
    tool_call_support: str = "unknown"  # native | json_mode | text_only | unknown
    reasoning_family: str | None = None  # qwen3 | gemma4 | deepseek_r1 | None
    provider: str = "llamacpp"
    is_local: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    def decide_mode(self, large_threshold: int = 65536, force: str = "auto") -> ContextMode:
        if force == ContextMode.SMALL.value:
            return ContextMode.SMALL
        if force == ContextMode.LARGE.value:
            return ContextMode.LARGE
        return ContextMode.LARGE if self.context_window >= large_threshold else ContextMode.SMALL

    def to_dict(self, mode: ContextMode | None = None) -> dict[str, Any]:
        d = {
            "model_id": self.model_id,
            "context_window": self.context_window,
            "is_multimodal": self.is_multimodal,
            "tool_call_support": self.tool_call_support,
            "reasoning_family": self.reasoning_family,
            "provider": self.provider,
            "is_local": self.is_local,
        }
        if mode:
            d["context_mode"] = mode.value
        d.update(self.extra)
        return d


@dataclass
class ChatMessage:
    role: str
    content: str
    tool_calls: list[dict] | None = None
    tool_call_id: str | None = None
    name: str | None = None

    @staticmethod
    def _valid_tool_call(tc: Any) -> bool:
        """是否为合法 OpenAI tool_call（必须有 id + function.name）。"""
        if not isinstance(tc, dict) or not tc.get("id"):
            return False
        fn = tc.get("function")
        return isinstance(fn, dict) and bool(fn.get("name"))

    def to_api(self) -> dict[str, Any]:
        """输出给模型 API 的消息（reasoning 已在上游剥离）。

        防御：历史/画像数据里可能混入 {"name","ok"} 之类的调试日志，
        原样发出会被严格校验的端点 422 拒绝；结构不合法则整段丢弃。
        """
        msg: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls and all(self._valid_tool_call(tc) for tc in self.tool_calls):
            msg["tool_calls"] = [
                {**tc, "type": "function"} if not tc.get("type") else tc
                for tc in self.tool_calls
            ]
        if self.tool_call_id:
            msg["tool_call_id"] = self.tool_call_id
        if self.name and self.role == "tool":
            msg["name"] = self.name
        return msg

    def estimate_tokens(self) -> int:
        n = count_tokens(self.content)
        if self.tool_calls:
            n += count_tokens(str(self.tool_calls))
        return n


def strip_reasoning(message: dict[str, Any]) -> str:
    """从模型响应中剥离推理内容，只取最终答案。

    llama.cpp: content 或 reasoning_content；Ollama: thinking；vLLM: reasoning。
    """
    content = message.get("content") or ""
    if isinstance(content, list):  # 多模态 content 段
        parts = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(p.get("text", ""))
        content = "".join(parts)
    return str(content).strip()


def extract_reasoning(message: dict[str, Any]) -> str:
    """提取推理内容（用于调试展示，不写入历史）。"""
    for key in ("reasoning_content", "reasoning", "thinking"):
        val = message.get(key)
        if val:
            return str(val)
    return ""


def atomic_message_groups(messages: list[ChatMessage]) -> list[list[int]]:
    """将 assistant.tool_calls 及其 tool 结果聚成不可拆分的消息组。"""
    groups: list[list[int]] = []
    i = 0
    while i < len(messages):
        message = messages[i]
        if message.role == "assistant" and message.tool_calls:
            group = [i]
            i += 1
            while i < len(messages) and messages[i].role == "tool":
                group.append(i)
                i += 1
            groups.append(group)
        else:
            groups.append([i])
            i += 1
    return groups


def keep_recent_groups(messages: list[ChatMessage], limit: int) -> list[ChatMessage]:
    """按消息条数保留最近若干组，绝不从工具调用与结果中间截断。"""
    if limit <= 0:
        return []
    selected: list[int] = []
    for group in reversed(atomic_message_groups(messages)):
        if selected and len(selected) + len(group) > limit:
            break
        selected = group + selected
        if len(selected) >= limit:
            break
    return [messages[i] for i in selected]


class ContextGuard:
    """上下文守护：小模型精算裁剪，大模型直通。

    精算能力委托给 context.budget.TokenBudget：
    - 预算从窗口反推（扣输出预留/工具schema/系统提示/安全边际）
    - 消息级计数含 role 包装与 tool_calls 开销
    - usage() 返回 breakdown（保留 used/total/ratio/level 兼容旧 UI）
    - prepare() 用 plan_trim 做 token 驱动的裁剪
    - record_usage() 用模型真实 usage 反馈校准
    """

    def __init__(
        self,
        profile: ModelProfile,
        mode: ContextMode,
        budget: int = 16000,
        max_history: int = 40,
        tool_result_head: int = 1500,
        tool_result_tail: int = 800,
        calibration_path: str | None = None,
    ):
        # 延迟导入避免循环：budget.py 依赖本模块的 ChatMessage/ModelProfile。
        from .budget import Calibrator, TokenBudget

        self.profile = profile
        self.mode = mode
        self.budget = budget           # 兼容旧配置（P1 起实际预算由窗口反推）
        self.max_history = max_history
        self.tool_head = tool_result_head
        self.tool_tail = tool_result_tail

        path = Path(calibration_path) if calibration_path else config.CALIBRATION_PATH
        self.calibrator = Calibrator(path=path, enabled=(mode == ContextMode.SMALL))
        self.token_budget = TokenBudget(profile, mode, calibrator=self.calibrator)
        self._last_tools: list[dict] = []

    def fork(self) -> "ContextGuard":
        """复制运行级守护状态；各自加载校准状态，预算与工具快照互不串扰。"""
        return ContextGuard(
            profile=self.profile, mode=self.mode, budget=self.budget,
            max_history=self.max_history, tool_result_head=self.tool_head,
            tool_result_tail=self.tool_tail, calibration_path=str(self.calibrator.path) if self.calibrator.path else None,
        )

    def set_mode(self, mode: ContextMode) -> None:
        """模式切换时同步精算引擎与校准器。"""
        self.mode = mode
        self.token_budget.mode = mode
        self.calibrator.enabled = (mode == ContextMode.SMALL)

    @property
    def effective_budget(self) -> int:
        if self.mode == ContextMode.LARGE:
            return self.profile.context_window
        # 延迟导入避免循环依赖（budget 依赖本模块的 ChatMessage/ModelProfile）
        from .budget import count_tools_tokens
        return self.token_budget.available_input(
            system_tokens=0, tool_tokens=count_tools_tokens(self._last_tools, self.calibrator)
        )

    def trim_tool_result(self, text: str) -> str:
        """小模型模式裁剪过长的工具结果，保留头尾（按 token 精算后按字符切）。"""
        if self.mode == ContextMode.LARGE:
            return text
        if count_tokens(text) <= self.tool_head + self.tool_tail:
            return text
        limit = (self.tool_head + self.tool_tail) * 2
        if len(text) <= limit:
            return text
        head = int(limit * 0.65)
        tail = limit - head
        return (
            text[:head]
            + f"\n\n... [已裁剪 {len(text) - limit} 字符] ...\n\n"
            + text[-tail:]
        )

    def usage(self, messages: list[ChatMessage], tools: list[dict] | None = None) -> dict[str, Any]:
        """精算 usage。返回 breakdown，并保留 used/total/ratio/level 兼容字段。"""
        bd = self.token_budget.measure(messages, tools if tools is not None else self._last_tools)
        # 兼容字段：total 用窗口，used 用含固定开销的总输入；level/ratio 用 breakdown 的口径。
        return {
            "used": bd.input_tokens,
            "total": bd.context_window,
            "ratio": bd.ratio,
            "level": bd.level,
            "breakdown": bd.to_dict(),
        }

    def prepare(self, messages: list[ChatMessage], tools: list[dict] | None = None) -> list[dict[str, Any]]:
        """准备发送给模型的消息列表。"""
        from .budget import plan_trim

        if tools is not None:
            self._last_tools = tools

        if self.mode == ContextMode.LARGE:
            return [m.to_api() for m in messages]

        # 精算裁剪：token 驱动，工具结果优先、旧历史次之、system 永不丢。
        decision = plan_trim(
            messages,
            self._last_tools,
            self.token_budget,
            tool_head_chars=self.tool_head * 2,
            tool_tail_chars=self.tool_tail * 2,
        )
        clip_map = decision.tool_clip_chars
        kept = set(decision.kept_indices)
        prepared: list[ChatMessage] = []
        for idx, m in enumerate(messages):
            if idx not in kept:
                continue
            if idx in clip_map:
                limit = clip_map[idx]
                head = int(limit * 0.7)
                tail = limit - head
                text = m.content
                clipped = (
                    text[:head] + f"\n... [已裁剪 {len(text) - limit} 字符] ...\n" + text[-tail:]
                    if len(text) > limit else text
                )
                m = ChatMessage(
                    role=m.role, content=clipped,
                    tool_call_id=m.tool_call_id, name=m.name,
                )
            prepared.append(m)

        # 消息条数硬上限：工具调用与结果必须作为原子组保留或丢弃。
        if len(prepared) > self.max_history:
            head = [m for m in prepared if m.role == "system"]
            tail = keep_recent_groups([m for m in prepared if m.role != "system"], self.max_history)
            prepared = head + tail

        return [m.to_api() for m in prepared]

    def record_usage(self, usage: dict[str, Any] | None) -> float | None:
        """模型返回 usage 后反馈校准，返回更新后的 factor。"""
        return self.token_budget.record_usage(usage)

    def should_compact(self, messages: list[ChatMessage]) -> bool:
        if self.mode == ContextMode.LARGE:
            return False
        return self.token_budget.measure(messages, self._last_tools).ratio >= 0.9
