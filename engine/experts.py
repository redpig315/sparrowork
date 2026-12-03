"""专家系统：可创建、复用的角色包（角色提示词 + 关联技能）。

- 专家 = {id, name, description, prompt, skills[], tags[]}，存于 data/experts.json。
- 激活的专家在每次对话注入其角色提示词（system），并可自动联动其关联技能。
- 未激活时，对话开始按需求文本关键词「唤醒」匹配的专家（notice 提示，不自动切换）。
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config

PATH = config.DATA_DIR / "experts.json"


@dataclass
class Expert:
    id: str
    name: str
    description: str
    prompt: str
    skills: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    builtin: bool = False

    def to_dict(self, include_prompt: bool = False) -> dict:
        d = {
            "id": self.id, "name": self.name, "description": self.description,
            "skills": self.skills, "tags": self.tags, "builtin": self.builtin,
        }
        if include_prompt:
            d["prompt"] = self.prompt
        return d


def _load() -> list[Expert]:
    if not PATH.exists():
        return []
    try:
        rows = json.loads(PATH.read_text(encoding="utf-8"))
        out = []
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            out.append(Expert(
                id=str(r["id"]), name=str(r.get("name") or r["id"]),
                description=str(r.get("description") or ""),
                prompt=str(r.get("prompt") or ""),
                skills=[str(x) for x in (r.get("skills") or []) if str(x).strip()],
                tags=[str(x) for x in (r.get("tags") or []) if str(x).strip()],
                builtin=bool(r.get("builtin")),
            ))
        return out
    except (json.JSONDecodeError, OSError):
        return []


def _save(experts: list[Expert]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(
        [e.to_dict(include_prompt=True) for e in experts], ensure_ascii=False, indent=2),
        encoding="utf-8")


def list_experts() -> list[Expert]:
    return _load()


def get_expert(eid: str) -> Expert | None:
    for e in _load():
        if e.id == eid:
            return e
    return None


def _slugify(name: str) -> str:
    sid = re.sub(r"\s+", "-", str(name).strip()) or "expert"
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "-", sid)[:60]


def create_expert(name: str, description: str, prompt: str,
                  skills: list[str] | None = None, tags: list[str] | None = None) -> Expert:
    name = str(name).strip()
    if not name:
        raise ValueError("专家名称不能为空")
    if not str(prompt or "").strip():
        raise ValueError("专家提示词不能为空")
    eid = "exp_" + uuid.uuid4().hex[:10]
    e = Expert(id=eid, name=name, description=str(description or ""),
               prompt=str(prompt).strip(),
               skills=[str(x) for x in (skills or []) if str(x).strip()],
               tags=[str(x) for x in (tags or []) if str(x).strip()])
    experts = _load()
    experts.append(e)
    _save(experts)
    return e


def update_expert(eid: str, name: str | None = None, description: str | None = None,
                  prompt: str | None = None, skills: list[str] | None = None,
                  tags: list[str] | None = None) -> Expert:
    experts = _load()
    for i, e in enumerate(experts):
        if e.id == eid:
            if e.builtin:
                raise PermissionError("内置专家为只读，请复制后修改")
            updated = Expert(
                id=e.id,
                name=str(name or e.name),
                description=str(description if description is not None else e.description),
                prompt=str(prompt if prompt is not None else e.prompt).strip(),
                skills=([str(x) for x in skills if str(x).strip()]
                        if skills is not None else e.skills),
                tags=([str(x) for x in tags if str(x).strip()]
                      if tags is not None else e.tags),
                builtin=False,
            )
            experts[i] = updated
            _save(experts)
            return updated
    raise FileNotFoundError(f"专家 {eid} 不存在")


def delete_expert(eid: str) -> None:
    experts = _load()
    remaining = [e for e in experts if e.id != eid]
    if len(remaining) == len(experts):
        raise FileNotFoundError(f"专家 {eid} 不存在")
    if any(e.builtin for e in experts if e.id == eid):
        raise PermissionError("内置专家为只读，无法删除")
    _save(remaining)
    if active_expert_id() == eid:
        set_active_expert(None)


# ---------- 激活状态（config.extensions.experts.active） ----------

def active_expert_id() -> str | None:
    ex = (config.load_config().get("extensions") or {}).get("experts") or {}
    active = str(ex.get("active") or "").strip()
    return active or None


def set_active_expert(eid: str | None) -> dict:
    ex = dict(config.load_config().get("extensions") or {})
    exd = dict(ex.get("experts") or {})
    exd["active"] = str(eid or "").strip() or None
    ex["experts"] = exd
    config.save_config({"extensions": ex})
    return {"active": exd["active"]}


def expert_system_prompt(e: Expert) -> str:
    return (
        f"[专家模式] 本次对话由专家「{e.name}」接管，请在回答中严格遵循以下角色设定：\n"
        f"{e.prompt}"
    )


def match_experts(question: str, experts: list[Expert] | None = None,
                  limit: int = 2) -> list[Expert]:
    """按需求文本关键词唤醒匹配的专家（激活中的专家不重复提示）。"""
    experts = experts if experts is not None else list_experts()
    active = active_expert_id()
    q = re.sub(r"\s+", "", question.lower())
    name_l = lambda s: re.sub(r"\s+", "", str(s).lower())
    hits: list[tuple[int, Expert]] = []
    for e in experts:
        if e.id == active:
            continue
        score = 0
        score += 4 if e.name and name_l(e.name) in q else 0
        score += sum(2 for t in e.tags if len(t) >= 2 and name_l(t) in q)
        desc_l = name_l(e.description)
        score += sum(1 for w in set(re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9_]{3,}", q))
                     if w in desc_l)
        if score >= 4:
            hits.append((score, e))
    hits.sort(key=lambda x: -x[0])
    return [e for _, e in hits[:limit]]
