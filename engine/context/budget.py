"""精算 token 预算：预算反推 + 消息级计数 + 分项计量 + usage 反馈校准 + 裁剪决策。

设计哲学（小模型专用，大模型模式直通不经过本模块）：
- 预算不是拍脑袋的常量，而是从 context_window 逐项反推出来的可用额度。
- 计数要算上 OpenAI 消息格式的包装开销与 tool_calls 序列化开销，而不是只数正文。
- 估算永远有误差，用模型返回的真实 usage.prompt_tokens 做反馈校准，滑动平均修正系数。

本模块为纯逻辑，不依赖 FastAPI / 网络，可独立单元测试。

@author SparrowWork Contributors
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .manager import (
    ChatMessage, ContextMode, ModelProfile, atomic_message_groups, count_tokens,
)

# ---------- 计数常量（参考 tiktoken num_tokens_from_messages 的经验值） ----------
# OpenAI chat 格式每条消息的固定开销：role 键、content 键、消息分隔标记。
# tiktoken 官方算法按 key/value 逐项 +3~4；这里取稳健的 4。
MSG_WRAPPER_TOKENS = 4
# 每个 tool_call 的额外结构开销（id/type/function 键 + 分隔标记）。
TOOL_CALL_WRAPPER_TOKENS = 6
# 工具 schema 计入预算时的说明：序列化后计数，无需额外常量。
# 安全边际下限：反推后可用输入不得少于该值。
MIN_AVAILABLE_INPUT = 512


# ============================================================
# 1. 校准器：用真实 usage 修正估算误差
# ============================================================
class Calibrator:
    """usage 反馈校准器。

    factor = 真实 prompt_tokens / 本地估算 tokens 的滑动平均。
    例：中文用 cl100k 常低估，factor > 1；英文/代码可能 factor ≈ 1。
    仅在小模型模式启用；结果持久化到 data/budget_calibration.json。
    """

    MIN_FACTOR = 0.5
    MAX_FACTOR = 3.0
    WINDOW = 12  # 滑动窗口大小

    def __init__(self, path: Path | None = None, enabled: bool = True):
        self.path = path
        self.enabled = enabled
        self.factor = 1.0
        self.samples: list[float] = []
        self.hits = 0  # 累计校准次数
        self._lock = threading.Lock()
        if self.path and self.path.exists():
            self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))  # type: ignore[union-attr]
            samples = data.get("samples", [])
            if isinstance(samples, list):
                self.samples = [float(x) for x in samples][-self.WINDOW :]
            self.hits = int(data.get("hits", len(self.samples)))
            self.factor = self._compute_factor()
        except (OSError, ValueError, TypeError):
            pass

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {"factor": round(self.factor, 4), "samples": self.samples, "hits": self.hits},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _compute_factor(self) -> float:
        if not self.samples:
            return 1.0
        avg = sum(self.samples) / len(self.samples)
        return max(self.MIN_FACTOR, min(self.MAX_FACTOR, avg))

    def record(self, estimated: int, actual: int) -> float:
        """记录一次真实 usage，返回更新后的 factor。"""
        if not self.enabled or estimated <= 0 or actual <= 0:
            return self.factor
        ratio = actual / estimated
        # 丢弃明显异常的样本（如模型只回了 1 token、或统计口径不一致）。
        if ratio < 0.2 or ratio > 5.0:
            return self.factor
        with self._lock:
            self.samples.append(round(ratio, 4))
            self.samples = self.samples[-self.WINDOW :]
            self.hits += 1
            self.factor = self._compute_factor()
            self._save()
        return self.factor

    def apply(self, tokens: int) -> int:
        """把估算 token 按校准系数修正。"""
        if not self.enabled or tokens <= 0:
            return tokens
        return int(tokens * self.factor + 0.5)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "factor": round(self.factor, 4),
            "samples": len(self.samples),
            "hits": self.hits,
            "calibrated": len(self.samples) > 0,
        }


# ============================================================
# 2. 消息级精确计数
# ============================================================
def count_message_tokens(message: ChatMessage | dict[str, Any], calibrator: Calibrator | None = None) -> int:
    """单条消息的 token 数：正文 + 包装开销 + tool_calls 开销。

    比 count_tokens(msg.content) 更精确，因为真实请求里 role 键、content 键、
    消息分隔标记、tool_calls 的 JSON 结构都要占 token。
    """
    if isinstance(message, dict):
        role = str(message.get("role", ""))
        content = message.get("content") or ""
        tool_calls = message.get("tool_calls")
    else:
        role = message.role
        content = message.content
        tool_calls = message.tool_calls

    if isinstance(content, list):  # 多模态 content 段，只累计文本部分
        text = "".join(
            p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
        )
    else:
        text = str(content or "")

    n = count_tokens(text) + count_tokens(role) + MSG_WRAPPER_TOKENS
    if tool_calls:
        n += count_tokens(json.dumps(tool_calls, ensure_ascii=False))
        n += len(tool_calls) * TOOL_CALL_WRAPPER_TOKENS
    if calibrator:
        return calibrator.apply(n)
    return n


def count_tools_tokens(tools: list[dict] | None, calibrator: Calibrator | None = None) -> int:
    """工具 schema 序列化后的 token 数。工具定义随每次请求发送，必须计入预算。"""
    if not tools:
        return 0
    n = count_tokens(json.dumps(tools, ensure_ascii=False))
    return calibrator.apply(n) if calibrator else n


def count_messages_tokens(
    messages: Iterable[ChatMessage | dict[str, Any]], calibrator: Calibrator | None = None
) -> int:
    return sum(count_message_tokens(m, calibrator) for m in messages)


# ============================================================
# 3. 分项计量结果
# ============================================================
@dataclass
class MessageCost:
    role: str
    tokens: int
    preview: str
    is_tool: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "tokens": self.tokens,
            "preview": self.preview,
            "is_tool": self.is_tool,
        }


@dataclass
class BudgetBreakdown:
    """一次请求的预算拆解。字段设计兼顾后端计算与前端展示。"""

    mode: str
    context_window: int
    output_reserve: int
    tool_schema_tokens: int
    safety_margin: int
    system_tokens: int
    available_input: int          # 可用于 用户+历史+工具结果 的额度
    input_tokens: int             # 含输出预留/安全边际的总占用（展示口径）
    sent_tokens: int = 0          # 实际发给模型的 prompt token 估算（校准口径）：system+消息+工具schema，不含预留/边际
    by_role: dict[str, int] = field(default_factory=dict)
    items: list[MessageCost] = field(default_factory=list)
    headroom: int = 0             # available_input - 实际用于消息的部分
    ratio: float = 0.0
    level: str = "ok"
    calibration_factor: float = 1.0
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "context_window": self.context_window,
            "output_reserve": self.output_reserve,
            "tool_schema_tokens": self.tool_schema_tokens,
            "safety_margin": self.safety_margin,
            "system_tokens": self.system_tokens,
            "available_input": self.available_input,
            "input_tokens": self.input_tokens,
            "sent_tokens": self.sent_tokens,
            "by_role": self.by_role,
            "items": [i.to_dict() for i in self.items],
            "headroom": self.headroom,
            "ratio": self.ratio,
            "level": self.level,
            "calibration_factor": round(self.calibration_factor, 4),
            "note": self.note,
        }

    @staticmethod
    def _level(ratio: float) -> str:
        if ratio < 0.7:
            return "ok"
        if ratio < 0.9:
            return "warn"
        if ratio < 1.0:
            return "danger"
        return "overflow"


# ============================================================
# 4. 预算模型：反推 + 计量
# ============================================================
class TokenBudget:
    """小模型精算预算。大模型模式返回直通 breakdown，不做任何限制。"""

    def __init__(
        self,
        profile: ModelProfile,
        mode: ContextMode = ContextMode.SMALL,
        output_reserve: int | None = None,
        safety_ratio: float = 0.05,
        calibrator: Calibrator | None = None,
    ):
        self.profile = profile
        self.mode = mode
        self.calibrator = calibrator
        window = int(profile.context_window or 32768)
        # 输出预留：上限 2048，且不超过窗口的 1/8；保证短窗口下也能留出生成空间。
        self.output_reserve = output_reserve if output_reserve is not None else min(2048, max(256, window // 8))
        self.safety_margin = int(window * safety_ratio)
        self.last_breakdown: BudgetBreakdown | None = None

    @property
    def factor(self) -> float:
        return self.calibrator.factor if self.calibrator else 1.0

    def available_input(self, system_tokens: int, tool_tokens: int) -> int:
        """从窗口反推可用于消息（用户+历史+工具结果）的额度。"""
        raw = (
            self.profile.context_window
            - self.output_reserve
            - tool_tokens
            - system_tokens
            - self.safety_margin
        )
        return max(MIN_AVAILABLE_INPUT, int(raw))

    def measure(
        self,
        messages: list[ChatMessage],
        tools: list[dict] | None = None,
    ) -> BudgetBreakdown:
        """分项计量当前消息列表，产出 breakdown 并缓存为 last_breakdown。"""
        if self.mode == ContextMode.LARGE:
            total = sum(count_message_tokens(m) for m in messages)
            bd = BudgetBreakdown(
                mode="large",
                context_window=self.profile.context_window,
                output_reserve=0,
                tool_schema_tokens=0,
                safety_margin=0,
                system_tokens=0,
                available_input=self.profile.context_window,
                input_tokens=total,
                sent_tokens=total,
                by_role={},
                items=[],
                headroom=self.profile.context_window - total,
                ratio=total / self.profile.context_window if self.profile.context_window else 0,
                level="ok",
                note="大模型原生全量上下文，不做裁剪/压缩/预算限制",
            )
            self.last_breakdown = bd
            return bd

        cal = self.calibrator
        tool_tokens = count_tools_tokens(tools, cal)
        system_tokens = 0
        by_role: dict[str, int] = {}
        items: list[MessageCost] = []

        for m in messages:
            cost = count_message_tokens(m, cal)
            if m.role == "system":
                system_tokens += cost
            by_role[m.role] = by_role.get(m.role, 0) + cost
            body = m.content if isinstance(m.content, str) else json.dumps(m.content, ensure_ascii=False)
            preview = re.sub(r"\s+", " ", body)[:40]
            items.append(
                MessageCost(role=m.role, tokens=cost, preview=preview, is_tool=m.role == "tool")
            )

        available = self.available_input(system_tokens, tool_tokens)
        # 消息中除 system 外的部分（用户+历史+工具结果）才是可用的竞争对象。
        message_tokens = sum(v for k, v in by_role.items() if k != "system")
        headroom = available - message_tokens
        fixed = system_tokens + tool_tokens + self.safety_margin + self.output_reserve
        input_tokens = fixed + message_tokens
        denom = available if available else 1
        ratio = message_tokens / denom

        bd = BudgetBreakdown(
            mode="small",
            context_window=self.profile.context_window,
            output_reserve=self.output_reserve,
            tool_schema_tokens=tool_tokens,
            safety_margin=self.safety_margin,
            system_tokens=system_tokens,
            available_input=available,
            input_tokens=input_tokens,
            sent_tokens=sum(by_role.values()) + tool_tokens,
            by_role=by_role,
            items=items,
            headroom=headroom,
            ratio=round(ratio, 3),
            level=BudgetBreakdown._level(ratio),
            calibration_factor=factor_value(cal),
        )
        self.last_breakdown = bd
        return bd

    def record_usage(self, usage: dict[str, Any] | None) -> float | None:
        """模型返回 usage 后做反馈校准（仅小模型模式）。"""
        if not usage or self.mode == ContextMode.LARGE or not self.calibrator:
            return None
        actual = usage.get("prompt_tokens")
        if not isinstance(actual, (int, float)) or actual <= 0:
            return None
        # 校准基准必须是「实际发送 content 的 token」，不能含输出预留/安全边际——
        # 真实 usage.prompt_tokens 只统计实际 prompt，两者口径必须一致。
        estimated = self.last_breakdown.sent_tokens if self.last_breakdown else 0
        if estimated <= 0:
            return None
        return self.calibrator.record(int(estimated), int(actual))


def factor_value(cal: Calibrator | None) -> float:
    return cal.factor if cal else 1.0


# ============================================================
# 5. 裁剪决策：token 驱动的优先级策略
# ============================================================
@dataclass
class TrimDecision:
    """裁剪决策：告诉调用方保留哪些消息、丢弃哪些、工具结果裁到多少。"""

    kept_indices: list[int]
    dropped_indices: list[int]
    tool_clip_chars: dict[int, int]   # index -> 保留的字符上限
    freed_tokens: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kept": len(self.kept_indices),
            "dropped": len(self.dropped_indices),
            "clipped_tools": len(self.tool_clip_chars),
            "freed_tokens": self.freed_tokens,
            "reason": self.reason,
        }


def plan_trim(
    messages: list[ChatMessage],
    tools: list[dict] | None,
    budget: TokenBudget,
    keep_recent: int = 6,
    tool_head_chars: int = 1200,
    tool_tail_chars: int = 500,
) -> TrimDecision:
    """规划裁剪动作（不修改原列表）。

    优先级（从先裁到后裁）：
    1. 工具结果头尾裁剪（信息密度低、可重新检索）
    2. 丢弃较早的非 system 消息（保留最近 keep_recent 条）
    3. system 消息永不丢弃（承载任务约束）
    """
    bd = budget.measure(messages, tools)
    overflow = -bd.headroom
    if overflow <= 0:
        return TrimDecision(
            kept_indices=list(range(len(messages))),
            dropped_indices=[],
            tool_clip_chars={},
            freed_tokens=0,
            reason="预算充足，无需裁剪",
        )

    clip_map: dict[int, int] = {}
    freed = 0
    limit = tool_head_chars + tool_tail_chars
    # 第一步：裁剪工具结果
    for idx, m in enumerate(messages):
        if freed >= overflow:
            break
        if m.role != "tool":
            continue
        chars_est = len(m.content)
        if chars_est <= limit:
            continue
        clip_map[idx] = limit
        # 粗估释放量：按当前计数密度折算。
        freed += int((chars_est - limit) * 0.3)

    # 第二步：仍超限则按时间丢历史。system 与最近消息组受保护，
    # assistant.tool_calls + tool 结果必须整组保留或整组丢弃。
    groups = [g for g in atomic_message_groups(messages)
              if all(messages[i].role != "system" for i in g)]
    protected: set[int] = set()
    protected_count = 0
    for group in reversed(groups):
        if protected_count >= keep_recent:
            break
        protected.update(group)
        protected_count += len(group)

    dropped: list[int] = []
    if freed < overflow:
        for group in groups:
            if freed >= overflow:
                break
            if any(i in protected for i in group):
                continue
            dropped.extend(group)
            freed += sum(count_message_tokens(messages[i], budget.calibrator) for i in group)

    kept = [i for i in range(len(messages)) if i not in dropped]
    reason = f"超出预算约 {overflow} token："
    parts = []
    if clip_map:
        parts.append(f"裁剪 {len(clip_map)} 条工具结果")
    if dropped:
        parts.append(f"丢弃 {len(dropped)} 条旧消息")
    reason += "、".join(parts) if parts else "已尝试裁剪"

    return TrimDecision(
        kept_indices=kept,
        dropped_indices=dropped,
        tool_clip_chars=clip_map,
        freed_tokens=freed,
        reason=reason,
    )
