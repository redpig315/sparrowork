"""R18 工作流模板：声明式 YAML 模板 + Plan 模式编排。

设计要点（D17-1 已锁定）：
- 不做独立确定性 WorkflowRunner；模板只提供 ``steps_hint`` 骨架与
  ``tools_whitelist``，由 PlanManager 生成计划并按现有三态审批 / 步骤工具白名单 /
  SQLite 断点续跑执行。
- 内置模板放在 ``engine/workflows_builtin/*.yaml``（随包分发，只读）；
  用户模板放在 ``data/workflows/*.yaml``（可导入、可改）。
- 启用状态存 config.json ``workflows.enabled``（缺省 None = 全部启用）。

@author xiuca
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import config

BUILTIN_DIR: Path = Path(__file__).resolve().parent / "workflows_builtin"
USER_DIR: Path = config.DATA_DIR / "workflows"


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml  # PyYAML 在依赖中已固定
    except ImportError:
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _normalize(raw: dict[str, Any], wid: str, builtin: bool) -> dict[str, Any]:
    steps = []
    for st in raw.get("steps_hint") or []:
        if not isinstance(st, dict):
            continue
        steps.append({
            "title": str(st.get("title") or "")[:60],
            "action": str(st.get("action") or "")[:400],
            "tools": [str(t) for t in (st.get("tools") or []) if isinstance(t, str)][:8],
        })
    return {
        "id": wid,
        "name": str(raw.get("name") or wid)[:60],
        "description": str(raw.get("description") or "")[:300],
        "trigger_keywords": [str(k) for k in (raw.get("trigger_keywords") or []) if str(k).strip()][:12],
        "steps_hint": steps[:8],
        "tools_whitelist": [str(t) for t in (raw.get("tools_whitelist") or []) if isinstance(t, str)][:20],
        "risk": str(raw.get("risk") or "medium"),
        "builtin": builtin,
    }


def _disabled_ids() -> list[str]:
    """已禁用的工作流 id；新模板默认启用（不在黑名单里即启用）。"""
    cfg = config.load_config().get("workflows") or {}
    ids = cfg.get("disabled")
    return [str(x) for x in ids] if isinstance(ids, list) else []


def discover() -> list[dict[str, Any]]:
    """返回全部工作流（内置 + 用户），附带 enabled 标记。"""
    disabled = set(_disabled_ids())
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for base, builtin in ((USER_DIR, False), (BUILTIN_DIR, True)):
        if not base.exists():
            continue
        for path in sorted(base.glob("*.y*ml")):
            wid = path.stem
            if wid in seen:
                continue
            raw = _read_yaml(path)
            if not raw:
                continue
            seen.add(wid)
            item = _normalize(raw, wid, builtin)
            item["enabled"] = wid not in disabled
            out.append(item)
    return out


def get(wid: str) -> dict[str, Any] | None:
    for w in discover():
        if w["id"] == wid or w["name"] == wid:
            return w
    return None


def enabled_workflows() -> list[dict[str, Any]]:
    return [w for w in discover() if w.get("enabled", True)]


def match(question: str) -> dict[str, Any] | None:
    """按 trigger_keywords 命中（取命中关键词最多者，平局取先出现的）。"""
    q = (question or "").lower()
    if not q:
        return None
    best, best_hits = None, 0
    for w in enabled_workflows():
        hits = sum(1 for k in w.get("trigger_keywords") or [] if k.lower() in q)
        if hits > best_hits:
            best, best_hits = w, hits
    return best


def set_enabled(wid: str, enabled: bool) -> list[dict[str, Any]]:
    """启用/禁用；写 config.json workflows.disabled 黑名单。"""
    disabled = set(_disabled_ids())
    if enabled:
        disabled.discard(wid)
    else:
        disabled.add(wid)
    config.save_config({"workflows": {"disabled": sorted(disabled)}})
    return discover()


def import_yaml(text: str, name_hint: str = "") -> dict[str, Any]:
    """导入一份工作流模板 YAML 文本到 data/workflows/（与技能导入同构）。

    校验失败抛 ValueError；成功返回归一化后的模板。同名覆盖（内置模板不可覆盖）。
    """
    try:
        import yaml
        raw = yaml.safe_load(text)
    except Exception as e:
        raise ValueError(f"YAML 解析失败：{e.__class__.__name__}")
    if not isinstance(raw, dict):
        raise ValueError("YAML 顶层必须是键值映射")
    wid = _safe_id(str(raw.get("id") or name_hint or raw.get("name") or ""))
    if not wid:
        raise ValueError("缺少模板名（id / name 均为空）")
    if wid in {p.stem for p in BUILTIN_DIR.glob("*.y*ml")}:
        raise ValueError(f"「{wid}」与内置模板重名，请改名后导入")
    norm = _normalize(raw, wid, builtin=False)
    if not norm["steps_hint"]:
        raise ValueError("模板缺少 steps_hint 步骤骨架")
    USER_DIR.mkdir(parents=True, exist_ok=True)
    (USER_DIR / f"{wid}.yaml").write_text(text, encoding="utf-8")
    return norm


def _safe_id(name: str) -> str:
    """目录安全 id：保留中英数字与 -_，去危险字符，限长。"""
    import re
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", name.strip()).strip("_-")
    return s[:48]
