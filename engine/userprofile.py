"""个人用户画像：从本地使用记录自动总结习惯，叠加用户手动补充的身份信息。

纯本地统计，不上传任何数据；数据不足时给出「积累中」而非编造结论。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from typing import Any

from . import config
from .store import db

# 中文虚词/高频无意义二元组，统计关键词时过滤
_STOP = {
    "我们", "你们", "他们", "自己", "这个", "那个", "这些", "那些", "一个", "一种", "可以", "不能",
    "什么", "怎么", "如何", "为什么", "是否", "还是", "或者", "以及", "并且", "但是", "因为", "所以",
    "如果", "那么", "就是", "不是", "没有", "已经", "需要", "可能", "应该", "这样", "那样", "一下",
    "进行", "使用", "通过", "对于", "关于", "根据", "其中", "然后", "最后", "首先", "现在", "当前",
    "一下", "比较", "一些", "很多", "多少", "之后", "之前", "里面", "外面", "时候", "地方", "问题",
    "请问", "帮我", "帮我", "谢谢", "你好", "请帮", "麻烦", "我想", "我要", "帮我", "一下",
}


def _hour_label(hours: list[int]) -> str:
    if not hours:
        return "暂无记录"
    def fmt(h: int) -> str:
        if h < 6: return f"凌晨{h}点"
        if h < 12: return f"上午{h}点"
        if h == 12: return "中午12点"
        if h < 18: return f"下午{h - 12}点"
        return f"晚上{h - 12}点"
    return "、".join(fmt(h) for h in hours)


def _keywords(texts: list[str], top: int = 12) -> list[dict[str, Any]]:
    counter: Counter[str] = Counter()
    for text in texts:
        for w in re.findall(r"[A-Za-z][A-Za-z0-9_+\-.]{2,}", text):
            counter[w.lower()] += 1
        for seg in re.findall(r"[\u4e00-\u9fa5]{2,}", text):
            for i in range(len(seg) - 1):
                w = seg[i:i + 2]
                if w not in _STOP:
                    counter[w] += 1
    out = []
    for w, c in counter.most_common(top):
        if c < 2:
            break
        out.append({"word": w, "count": c})
    return out


def _tool_usage(messages: list[dict]) -> list[dict[str, Any]]:
    counter: Counter[str] = Counter()
    for m in messages:
        raw = m.get("tool_calls")
        if not raw:
            continue
        try:
            calls = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(calls, list):
            continue
        for call in calls:
            name = call.get("name") if isinstance(call, dict) else None
            if name:
                counter[str(name)] += 1
    return [{"name": k, "count": v} for k, v in counter.most_common(8)]


def build_profile() -> dict[str, Any]:
    """汇总画像：配置中的手动部分 + 本地统计出的自动部分。"""
    cfg = config.load_config()
    sessions = db.list_sessions()
    documents = db.list_documents()
    messages = db.recent_messages(limit=3000)
    user_msgs = [m for m in messages if m.get("role") == "user"]

    contents = [str(m.get("content") or "") for m in user_msgs]
    total_chars = sum(len(c) for c in contents)
    avg_chars = round(total_chars / len(contents), 1) if contents else 0.0

    hour_counter: Counter[int] = Counter()
    for m in user_msgs:
        stamp = str(m.get("created_at") or "")
        if len(stamp) >= 13 and stamp[11:13].isdigit():
            hour_counter[int(stamp[11:13])] += 1
    top_hours = [h for h, _ in hour_counter.most_common(3)]
    night_hits = sum(c for h, c in hour_counter.items() if h >= 22 or h < 6)

    doc_types = Counter(str(d.get("type") or "unknown") for d in documents)
    modes = Counter(str(s.get("mode") or "small") for s in sessions)
    reasonings = Counter(str(s.get("reasoning") or "off") for s in sessions)
    tool_usage = _tool_usage(messages)
    keywords = _keywords(contents)

    total_sessions = len(sessions)
    total_user_msgs = len(user_msgs)
    total_docs = len(documents)
    total_tools = sum(t["count"] for t in tool_usage)

    # 画像标签：只依据真实计数推导，不编造偏好
    tags: list[str] = []
    if total_docs >= 2:
        tags.append("文档处理型")
    tool_names = {t["name"] for t in tool_usage}
    if tool_names & {"grep", "glob", "bash", "read"}:
        tags.append("代码探索型")
    if contents:
        if avg_chars <= 30:
            tags.append("短问快答")
        elif avg_chars >= 120:
            tags.append("深度提问")
    if night_hits >= 3:
        tags.append("夜间工作者")
    if total_sessions:
        if modes.get("small", 0) / total_sessions >= 0.6:
            tags.append("精算上下文")
        if modes.get("large", 0) / total_sessions >= 0.6:
            tags.append("原生大上下文")
        if reasonings.get("off", 0) / total_sessions >= 0.6:
            tags.append("推理克制派")
    if total_docs and total_user_msgs >= 3:
        tags.append("多轮文档协作")
    if not tags:
        tags.append("画像积累中")

    # 自然语言总结
    if total_sessions == 0:
        summary = "还没有使用记录。开始几轮对话或上传文档后，这里会自动总结你的提问习惯与常用工具。"
    else:
        parts = [
            f"已积累 {total_sessions} 个会话、{total_user_msgs} 条提问",
            f"平均提问 {avg_chars} 字",
            f"活跃时段集中在{_hour_label(top_hours)}",
        ]
        if total_docs:
            parts.append(f"处理过 {total_docs} 份文档（{'、'.join(f'{k}×{v}' for k, v in doc_types.most_common(3))}）")
        if tool_usage:
            parts.append("常用工具 " + "、".join(f"{t['name']}×{t['count']}" for t in tool_usage[:3]))
        summary = "；".join(parts) + "。画像标签：" + "、".join(tags) + "。"

    suggestions: list[str] = []
    if not total_sessions:
        suggestions.append("试试拖入一份文档并提问，画像会逐步成型。")
    if avg_chars and avg_chars <= 40 and "精算上下文" in tags:
        suggestions.append("提问偏短且使用小模型精算模式，适合把高频问题保存为示例一键发起。")
    if "夜间工作者" in tags:
        suggestions.append("夜间长任务较多，文档超限时建议采用分步处理计划，避免上下文被占满。")
    if total_docs and "推理克制派" in tags:
        suggestions.append("推理已默认关闭，复杂任务可在顶部临时切到「自动」再切回。")
    if total_docs and total_docs >= 5:
        suggestions.append("文档较多，可在设置中心调整侧栏宽度与检查器宽度以容纳更长的文件名。")
    if not suggestions:
        suggestions.append("继续使用即可积累习惯数据，无需手动维护。")

    return {
        "ui": cfg["ui"],
        "persona": cfg["persona"],
        "stats": {
            "sessions": total_sessions,
            "user_messages": total_user_msgs,
            "assistant_messages": sum(1 for m in messages if m.get("role") == "assistant"),
            "documents": total_docs,
            "tool_calls": total_tools,
            "avg_question_chars": avg_chars,
            "top_hours": top_hours,
            "hour_label": _hour_label(top_hours),
            "doc_types": [{"name": k, "count": v} for k, v in doc_types.most_common(6)],
            "modes": [{"name": k, "count": v} for k, v in modes.most_common()],
            "reasonings": [{"name": k, "count": v} for k, v in reasonings.most_common()],
            "tools": tool_usage,
            "keywords": keywords,
        },
        "tags": tags,
        "summary": summary,
        "suggestions": suggestions,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
