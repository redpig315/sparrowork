"""R19 用户画像：跨任务稳定信号（角色 / 长期偏好 / 语气），纯本地存储。

设计要点（D17-3 已锁定）：
- 自动提炼 + 手工编辑：每轮对话后台提炼增量；用户手工改过的字段标 manual，
  自动提炼永不覆盖。
- 存储：``data/profile/user_profile.json``，纯本地文件，不进任何云端同步。
- 注入：压缩成约 300 token 的「用户画像参考」段注入 system prompt，影响称呼、
  详略与技术默认值；画像为空时不注入。
- 单次任务的临时信息只进任务记忆，不进画像（由调用方 _distill_user_profile 判断）。

@author xiuca
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import config

PROFILE_PATH: Path = config.DATA_DIR / "profile" / "user_profile.json"

IDENTITY_FIELDS = ("昵称", "称呼我为", "头像")
PERSONA_FIELDS = ("语气人设", "回复详略", "口头禅")
# 自动提炼替换阈值：同名偏好冲突时，候选值累计到该次数才替换旧值
PREF_REPLACE_THRESHOLD = 3


def _default() -> dict[str, Any]:
    return {
        "identity": {k: "" for k in IDENTITY_FIELDS},
        "persona": {k: "" for k in PERSONA_FIELDS},
        "roles": [],
        "preferences": [],
        "forbidden": [],
        "auto_distill": True,
        # 用户手工编辑过的字段路径（如 "identity.昵称"），自动提炼永不覆盖
        "manual_fields": [],
    }


def _normalize(raw: Any) -> dict[str, Any]:
    data = _default()
    if not isinstance(raw, dict):
        return data
    for group in ("identity", "persona"):
        src = raw.get(group)
        if isinstance(src, dict):
            for k in data[group]:
                v = src.get(k)
                if isinstance(v, (str, int, float)):
                    data[group][k] = str(v)[:120]
    for g in ("roles", "preferences", "forbidden"):
        src = raw.get(g)
        if isinstance(src, list):
            data[g] = [x for x in src if isinstance(x, (dict, str))][:30]
    if isinstance(raw.get("auto_distill"), bool):
        data["auto_distill"] = raw["auto_distill"]
    mf = raw.get("manual_fields")
    if isinstance(mf, list):
        data["manual_fields"] = [str(x) for x in mf if isinstance(x, str)][:60]
    return data


def load() -> dict[str, Any]:
    if not PROFILE_PATH.exists():
        return _default()
    try:
        return _normalize(json.loads(PROFILE_PATH.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, OSError):
        return _default()


def save(data: dict[str, Any]) -> dict[str, Any]:
    data = _normalize(data)
    PROFILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROFILE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PROFILE_PATH)
    return data


def is_empty(data: dict[str, Any]) -> bool:
    return not any(data.get("identity", {}).values()) \
        and not any(data.get("persona", {}).values()) \
        and not data.get("roles") and not data.get("preferences")


def manual_update(patch: dict[str, Any]) -> dict[str, Any]:
    """用户手工编辑：写入并锁定对应字段（source=manual）。"""
    data = load()
    for group in ("identity", "persona"):
        src = patch.get(group)
        if isinstance(src, dict):
            for k, v in src.items():
                if k in data[group]:
                    data[group][k] = str(v)[:120]
                    path = f"{group}.{k}"
                    if path not in data["manual_fields"]:
                        data["manual_fields"].append(path)
    for g in ("roles", "preferences", "forbidden"):
        if isinstance(patch.get(g), list):
            data[g] = patch[g]
    if isinstance(patch.get("auto_distill"), bool):
        data["auto_distill"] = patch["auto_distill"]
    return save(data)


def _locked(data: dict[str, Any], path: str) -> bool:
    return path in data.get("manual_fields", [])


def merge_distilled(delta: dict[str, Any]) -> dict[str, Any]:
    """合并一轮自动提炼的增量，遵循「不覆盖手工字段 / 冲突累计 count」规则。"""
    data = load()
    if not data.get("auto_distill", True):
        return data

    # identity / persona：仅填空，不覆盖已有值；手工锁定的直接跳过
    for group in ("identity", "persona"):
        src = delta.get(group)
        if not isinstance(src, dict):
            continue
        for k, v in src.items():
            if k not in data[group]:
                continue
            path = f"{group}.{k}"
            if _locked(data, path):
                continue
            val = str(v).strip()[:120]
            if val and not data[group][k]:
                data[group][k] = val

    # roles：按角色名合并，置信度缓慢累加，证据去重
    for r in delta.get("roles") or []:
        if not isinstance(r, dict):
            continue
        name = str(r.get("role") or "").strip()[:60]
        if not name:
            continue
        item = next((x for x in data["roles"]
                     if isinstance(x, dict) and str(x.get("role")) == name), None)
        evidence = [str(e)[:120] for e in (r.get("evidence") or []) if str(e).strip()]
        if item:
            item["confidence"] = round(min(1.0, float(item.get("confidence") or 0.5) + 0.1), 2)
            ev = list(item.get("evidence") or [])
            for e in evidence:
                if e not in ev:
                    ev.append(e)
            item["evidence"] = ev[-5:]
        else:
            data["roles"].append({
                "role": name,
                "confidence": round(float(r.get("confidence") or 0.5), 2),
                "evidence": evidence[:5],
                "updated": str(r.get("updated") or ""),
            })
    data["roles"] = data["roles"][:20]

    # preferences：同 key 同值 count+1；不同值累计到阈值才替换（避免噪声抖动）
    for p in delta.get("preferences") or []:
        if not isinstance(p, dict):
            continue
        key = str(p.get("key") or "").strip()[:40]
        val = str(p.get("value") or "").strip()[:120]
        if not key or not val:
            continue
        item = next((x for x in data["preferences"]
                     if isinstance(x, dict) and str(x.get("key")) == key), None)
        if item is None:
            data["preferences"].append({"key": key, "value": val,
                                        "source": "distill", "count": 1})
            continue
        if item.get("source") == "manual":
            continue  # 手工偏好优先，自动提炼不覆盖
        if str(item.get("value")) == val:
            item["count"] = int(item.get("count") or 1) + 1
        else:
            cand = item.setdefault("_candidate", {"value": val, "count": 0})
            if cand.get("value") == val:
                cand["count"] = int(cand.get("count") or 0) + 1
            else:
                cand.update({"value": val, "count": 1})
            if int(cand["count"]) >= PREF_REPLACE_THRESHOLD:
                item["value"] = val
                item["count"] = 1
                item.pop("_candidate", None)
    data["preferences"] = data["preferences"][:30]

    # forbidden：并集去重
    banned = {str(x).strip() for x in data.get("forbidden") or [] if str(x).strip()}
    for f in delta.get("forbidden") or []:
        s = str(f).strip()[:60]
        if s:
            banned.add(s)
    data["forbidden"] = sorted(banned)[:30]

    return save(data)


def to_prompt(max_chars: int = 900) -> str:
    """压缩成注入 system prompt 的「用户画像参考」段；为空返回空串。"""
    data = load()
    if is_empty(data):
        return ""
    lines: list[str] = []
    ident = data["identity"]
    name = (ident.get("称呼我为") or ident.get("昵称") or "").strip()
    if name:
        lines.append(f"- 称呼用户为「{name}」")
    per = data["persona"]
    if per.get("语气人设"):
        lines.append(f"- 语气人设：{per['语气人设']}")
    if per.get("回复详略"):
        lines.append(f"- 回复详略：{per['回复详略']}")
    if per.get("口头禅"):
        lines.append(f"- 可偶尔使用口头禅：{per['口头禅']}")
    roles = [r.get("role") for r in data["roles"] if isinstance(r, dict) and r.get("role")]
    if roles:
        lines.append("- 用户可能的身份：" + "、".join(roles[:4]))
    prefs = [f"{p.get('key')}={p.get('value')}" for p in data["preferences"]
             if isinstance(p, dict) and p.get("key")]
    if prefs:
        lines.append("- 长期偏好：" + "；".join(prefs[:8]))
    if data.get("forbidden"):
        lines.append("- 避免：" + "；".join(str(x) for x in data["forbidden"][:5]))
    body = "\n".join(lines)
    if not body:
        return ""
    if len(body) > max_chars:
        body = body[:max_chars] + "…"
    return "[用户画像参考] 以下为跨任务沉淀的用户长期特征，按需自然遵循，不要刻意复述：\n" + body
