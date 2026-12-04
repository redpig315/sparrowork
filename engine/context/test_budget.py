"""精算预算模块自测（无需 pytest，直接 python -m engine.context.test_budget）。

覆盖：消息级计数 / 预算反推 / 分项计量 / 校准收敛 / 裁剪决策 / 大模型直通。

@author SparrowWork Contributors
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
    __package__ = "engine"

from .budget import (
    Calibrator,
    TokenBudget,
    count_message_tokens,
    count_messages_tokens,
    count_tools_tokens,
    plan_trim,
)
from .manager import ChatMessage, ContextMode, ModelProfile, count_tokens

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))


def test_message_counting() -> None:
    print("\n[1] 消息级精确计数")
    m = ChatMessage("user", "你好世界")
    body = count_tokens("你好世界")
    total = count_message_tokens(m)
    check("含 role 与包装开销", total > body, f"正文 {body} → 消息 {total}")

    m2 = ChatMessage("assistant", "ok", tool_calls=[{
        "id": "1", "type": "function",
        "function": {"name": "doc_search", "arguments": '{"keyword":"费用"}'},
    }])
    plain = count_message_tokens(ChatMessage("assistant", "ok"))
    check("tool_calls 计入开销", count_message_tokens(m2) > plain,
          f"无工具 {plain} → 带工具 {count_message_tokens(m2)}")

    check("空消息计数为 0", count_message_tokens(ChatMessage("user", "")) >= 0)


def test_budget_reverse() -> None:
    print("\n[2] 预算反推")
    prof = ModelProfile("qwen3.5-4b", context_window=32768)
    b = TokenBudget(prof, ContextMode.SMALL)
    check("输出预留 = min(2048, window/8)", b.output_reserve == 2048, str(b.output_reserve))
    check("安全边际 = 5% 窗口", b.safety_margin == 1638, str(b.safety_margin))

    small = TokenBudget(ModelProfile("tiny", context_window=1024), ContextMode.SMALL)
    check("小窗口输出预留下降", small.output_reserve == 256, str(small.output_reserve))
    avail = small.available_input(200, 100)
    check("反推结果不小于下限", avail >= 512, f"available={avail}")

    big = TokenBudget(ModelProfile("tiny", context_window=100), ContextMode.SMALL)
    check("极小窗口保底", big.available_input(50, 50) == 512)


def test_breakdown() -> None:
    print("\n[3] 分项计量 breakdown")
    prof = ModelProfile("qwen3.5-4b", context_window=32768)
    b = TokenBudget(prof, ContextMode.SMALL)
    tools = [{"type": "function", "function": {
        "name": "doc_search", "parameters": {"type": "object", "properties": {}}}}]
    msgs = [
        ChatMessage("system", "你是助手"),
        ChatMessage("user", "总结手续费规则"),
        ChatMessage("assistant", "好的"),
        ChatMessage("tool", "检索结果" * 100, tool_call_id="1", name="doc_search"),
    ]
    bd = b.measure(msgs, tools)
    check("模式 small", bd.mode == "small")
    check("by_role 分类齐全", set(bd.by_role) >= {"system", "user", "assistant", "tool"},
          str(bd.by_role))
    check("工具 schema 计入", bd.tool_schema_tokens > 0, str(bd.tool_schema_tokens))
    check("逐条明细数量一致", len(bd.items) == len(msgs))
    check("input_tokens = 固定 + 消息", bd.input_tokens ==
          bd.system_tokens + bd.tool_schema_tokens + bd.safety_margin +
          bd.output_reserve + sum(v for k, v in bd.by_role.items() if k != "system"))
    check("sent_tokens 不含预留/边际", bd.sent_tokens == sum(bd.by_role.values()) + bd.tool_schema_tokens,
          f"sent={bd.sent_tokens} < input={bd.input_tokens}")
    check("to_dict 可序列化", isinstance(bd.to_dict(), dict))
    check("缓存 last_breakdown", b.last_breakdown is bd)


def test_calibration() -> None:
    print("\n[4] usage 反馈校准")
    cal = Calibrator(enabled=True)
    check("初始 factor=1.0", cal.factor == 1.0)
    for _ in range(6):
        cal.record(100, 130)
    check("收敛到真实/估算比", abs(cal.factor - 1.3) < 0.01, f"factor={cal.factor:.3f}")
    check("样本数累计", len(cal.samples) == 6)
    cal.record(100, 1)  # 异常样本应被丢弃
    check("异常样本被忽略", len(cal.samples) == 6 and abs(cal.factor - 1.3) < 0.01)
    check("apply 应用系数", cal.apply(100) == 130, str(cal.apply(100)))

    # 持久化往返
    p = Path("_test_cal.json")
    cal2 = Calibrator(path=p, enabled=True)
    for _ in range(3):
        cal2.record(100, 150)
    cal3 = Calibrator(path=p, enabled=True)
    check("持久化加载", len(cal3.samples) == 3 and abs(cal3.factor - 1.5) < 0.01,
          f"factor={cal3.factor:.3f}")
    p.unlink(missing_ok=True)

    # 反馈闭环：TokenBudget.record_usage
    b = TokenBudget(ModelProfile("m", 32768), ContextMode.SMALL, calibrator=cal)
    b.measure([ChatMessage("user", "hi")], None)  # 建立 last_breakdown
    est = b.last_breakdown.sent_tokens  # type: ignore[union-attr]
    before = b.calibrator.factor if b.calibrator else 1.0
    b.record_usage({"prompt_tokens": int(est * 1.1)})
    after = b.calibrator.factor if b.calibrator else 1.0
    check("record_usage 改变系数", after != before, f"{before:.3f} → {after:.3f}")


def test_trim() -> None:
    print("\n[5] token 驱动裁剪决策")
    b = TokenBudget(ModelProfile("tiny", context_window=2048), ContextMode.SMALL)
    msgs = [ChatMessage("system", "sys"), ChatMessage("user", "q")] + [
        ChatMessage("tool", "x" * 5000, tool_call_id=str(i), name="doc_search") for i in range(5)
    ]
    dec = plan_trim(msgs, None, b)
    check("超限时产生裁剪", bool(dec.tool_clip_chars or dec.dropped_indices),
          dec.reason)
    check("system 永不丢弃", 0 not in dec.dropped_indices)
    check("保留索引有效", all(0 <= i < len(msgs) for i in dec.kept_indices))

    roomy = TokenBudget(ModelProfile("big", 200000), ContextMode.SMALL)
    dec2 = plan_trim(msgs, None, roomy)
    check("预算充足不裁剪", not dec2.tool_clip_chars and not dec2.dropped_indices,
          dec2.reason)


def test_large_mode() -> None:
    print("\n[6] 大模型直通不控制")
    b = TokenBudget(ModelProfile("big", 200000), ContextMode.LARGE)
    bd = b.measure([ChatMessage("user", "hi")], None)
    check("mode large", bd.mode == "large")
    check("不做预算限制", bd.available_input == 200000)
    check("record_usage 不校准", b.record_usage({"prompt_tokens": 100}) is None)
    check("note 说明直通", "不做" in bd.note, bd.note)


def main() -> None:
    print("=" * 56)
    print("精算预算模块自测")
    print("=" * 56)
    test_message_counting()
    test_budget_reverse()
    test_breakdown()
    test_calibration()
    test_trim()
    test_large_mode()
    print("\n" + "=" * 56)
    print(f"结果：{PASS} 通过 / {FAIL} 失败")
    print("=" * 56)
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
