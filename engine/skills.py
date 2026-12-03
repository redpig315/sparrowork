"""技能系统：SKILL.md 渐进式加载。

约定：
- 技能目录（默认 <项目>/skills 与 <工作区>/skills）下每个子目录一个技能，含 SKILL.md。
- SKILL.md 顶部用 --- 包裹 frontmatter：name / description / tags / tools（可选）。
- 平时只把「名称 + 简介」登记给模型；当用户输入命中技能（关键词/标签/OCR）时，
  才把 SKILL.md 全文注入系统提示，节省小模型上下文。
- 技能可声明 allowed_tools，命中时把工具集收窄到声明范围（未声明则不限制）。
"""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config


@dataclass
class Skill:
    id: str
    name: str
    description: str
    body: str
    path: str
    tags: list[str] = field(default_factory=list)
    allowed_tools: list[str] = field(default_factory=list)
    source: str = "project"  # project | workspace | user | data
    dir: str = ""  # 技能根目录（含脚本/资源；data 来源可含任意脚本文件）

    def brief(self) -> str:
        return f"- {self.name}（{self.id}）：{self.description}"

    def to_dict(self, include_body: bool = False) -> dict:
        d = {
            "id": self.id, "name": self.name, "description": self.description,
            "tags": self.tags, "allowed_tools": self.allowed_tools,
            "path": self.path, "source": self.source, "dir": self.dir,
        }
        if include_body:
            d["body"] = self.body
        return d


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """解析 --- 包裹的简易 frontmatter（key: value，list 用逗号分隔）。"""
    fm: dict[str, Any] = {}
    body = text
    m = re.match(r"^\ufeff?---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if m:
        head, body = m.group(1), m.group(2)
        for line in head.splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            v = v.strip().strip('"\'')
            if v.startswith("[") and v.endswith("]"):
                fm[k.strip()] = [x.strip().strip('"\'') for x in v[1:-1].split(",") if x.strip()]
            else:
                fm[k.strip()] = v
    return fm, body.strip()


def _load_dir(directory: Path, source: str) -> list[Skill]:
    skills: list[Skill] = []
    if not directory.exists():
        return skills
    for md in directory.glob("*/SKILL.md"):
        try:
            text = md.read_text(encoding="utf-8", errors="ignore")
            fm, body = _parse_frontmatter(text)
            sid = fm.get("name") or md.parent.name
            sid = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "-", str(sid))
            skills.append(Skill(
                id=str(sid),
                name=str(fm.get("name") or md.parent.name),
                description=str(fm.get("description") or "（无描述）"),
                body=body,
                path=str(md),
                tags=fm.get("tags", []) if isinstance(fm.get("tags"), list) else [],
                allowed_tools=fm.get("tools", []) if isinstance(fm.get("tools"), list) else [],
                source=source,
                dir=str(md.parent),
            ))
        except Exception:
            continue
    return skills


def discover_skills() -> list[Skill]:
    """发现技能：用户自建（data/skills）、项目、工作区与用户级（~/.workbuddy 兼容）。

    同 id 时先发现的优先：用户自建 > 项目 > 工作区 > 用户级。
    """
    seen: set[str] = set()
    out: list[Skill] = []
    dirs = [
        (_data_skills_dir(), "data"),
        (config.ROOT / "skills", "project"),
        (config.get_workspace_dir() / "skills", "workspace"),
        (Path.home() / ".workbuddy" / "skills", "user"),
    ]
    for d, source in dirs:
        for s in _load_dir(d, source):
            if s.id not in seen:
                seen.add(s.id)
                out.append(s)
    return out


def _data_skills_dir() -> Path:
    """用户自建技能目录（随引擎数据目录，可增删改）。"""
    d = config.DATA_DIR / "skills"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slugify(name: str) -> str:
    sid = re.sub(r"\s+", "-", str(name).strip()) or "skill"
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "-", sid)[:60]


def _write_skill_md(path: Path, name: str, description: str, body: str,
                    tags: list[str], allowed_tools: list[str]) -> None:
    fm_lines = [f"name: {name}", f"description: {description}"]
    if tags:
        fm_lines.append("tags: [" + ", ".join(tags) + "]")
    if allowed_tools:
        fm_lines.append("tools: [" + ", ".join(allowed_tools) + "]")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + "\n".join(fm_lines) + "\n---\n\n" + body.strip() + "\n",
                    encoding="utf-8")


def create_skill(name: str, description: str, body: str,
                 tags: list[str] | None = None, allowed_tools: list[str] | None = None) -> Skill:
    """在 data/skills 下创建技能（SKILL.md 格式，与目录技能互相兼容）。"""
    name = str(name).strip()
    if not name:
        raise ValueError("技能名称不能为空")
    sid = _slugify(name)
    taken = {s.id for s in discover_skills()}
    base = sid
    n = 2
    while sid in taken:
        sid = f"{base}-{n}"
        n += 1
    md = _data_skills_dir() / sid / "SKILL.md"
    _write_skill_md(md, name, str(description or "（无描述）"), str(body or ""),
                    [str(t) for t in (tags or []) if str(t).strip()],
                    [str(t) for t in (allowed_tools or []) if str(t).strip()])
    for s in _load_dir(_data_skills_dir(), "data"):
        if s.id == sid:
            return s
    raise ValueError("技能创建后读取失败")


def get_skill(sid: str) -> Skill | None:
    for s in discover_skills():
        if s.id == sid:
            return s
    return None


def update_skill(sid: str, name: str | None = None, description: str | None = None,
                 body: str | None = None, tags: list[str] | None = None,
                 allowed_tools: list[str] | None = None) -> Skill:
    """更新技能。仅 data 来源（用户自建）可改；project/workspace/user 只读。"""
    cur = get_skill(sid)
    if cur is None:
        raise FileNotFoundError(f"技能 {sid} 不存在")
    if cur.source != "data":
        raise PermissionError("目录技能（项目/工作区/用户级）为只读，请复制为新技能后修改")
    md = Path(cur.path)
    _write_skill_md(md,
                    str(name or cur.name),
                    str(description if description is not None else cur.description),
                    str(body if body is not None else cur.body),
                    tags if tags is not None else cur.tags,
                    allowed_tools if allowed_tools is not None else cur.allowed_tools)
    updated = get_skill(sid)
    if updated is None:
        raise ValueError("技能更新后读取失败")
    return updated


def delete_skill(sid: str) -> None:
    """删除技能。仅 data 来源（用户自建）可删。"""
    cur = get_skill(sid)
    if cur is None:
        raise FileNotFoundError(f"技能 {sid} 不存在")
    if cur.source != "data":
        raise PermissionError("目录技能（项目/工作区/用户级）为只读，无法删除")
    target = Path(cur.path).parent
    try:
        shutil.rmtree(target)
    except OSError as e:
        raise ValueError(f"删除技能目录失败（{target}）：{e}") from e
    if target.exists():
        raise ValueError(f"技能目录删除后仍存在：{target}")


# ---------- 导入（zip / 文件夹）：让技能可以携带脚本等任意资源 ----------

_SKILL_MD = "SKILL.md"


def _ensure_skill_md(skill_dir: Path, name: str) -> None:
    """目录缺 SKILL.md 时自动生成占位（body 说明可用脚本能力）。"""
    if (skill_dir / _SKILL_MD).exists():
        return
    desc = "（导入技能，未提供描述）"
    # 尝试用 README 首行做描述
    for readme in ("README.md", "readme.md", "README.txt"):
        rp = skill_dir / readme
        if rp.exists():
            try:
                first = next(
                    (ln.strip("# \t") for ln in rp.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()),
                    "")
                if first:
                    desc = first[:120]
            except Exception:
                pass
            break
    body = (
        f"# {name}\n\n"
        "本技能由导入创建，目录内已包含随包携带的全部文件（脚本/模板/资源）。\n"
        "执行时可用 run_command / list / read 工具查看并运行目录中的脚本；"
        "补全本文件以描述触发时机与工作方法。"
    )
    _write_skill_md(skill_dir / _SKILL_MD, name, desc, body, [], [])


def _slug_for_import(name: str, taken: set[str]) -> str:
    base = _slugify(name) or "skill"
    sid = base
    n = 2
    while sid in taken:
        sid = f"{base}-{n}"
        n += 1
    return sid


def _finalize_imported() -> list[Skill]:
    """导入完成后从 data/skills 重新发现并返回新增技能。"""
    return _load_dir(_data_skills_dir(), "data")


def import_skill_zip(zip_source: Path | bytes, name_hint: str | None = None) -> list[Skill]:
    """导入 zip 技能包。zip 根或单一子目录下含 SKILL.md 即可；无 SKILL.md 自动生成。

    name_hint：zip 文件名（去扩展名），作为根级 SKILL.md 时的技能命名依据。
    返回本次导入的技能列表。
    """
    import io
    import zipfile

    try:
        if isinstance(zip_source, Path):
            zf = zipfile.ZipFile(zip_source)
            display_name = zip_source.stem or "zip"
        else:
            zf = zipfile.ZipFile(io.BytesIO(zip_source))
            display_name = str(name_hint or "").strip() or "zip"
    except zipfile.BadZipFile as e:
        raise ValueError(f"不是有效的 zip 文件：{e}") from e
    with zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        if not names:
            raise ValueError("zip 内没有文件")
        # 剥掉最外层公共前缀（zip 常见的单根文件夹）
        first_segments = {n.split("/", 1)[0] for n in names}
        prefix = ""
        if len(first_segments) == 1 and "/" in names[0]:
            seg = next(iter(first_segments))
            if not seg.endswith(_SKILL_MD):
                prefix = seg + "/"
        entries = [(n[len(prefix):], zf.read(n)) for n in names if len(n) > len(prefix)]
        entries = [(rel, data) for rel, data in entries if rel.strip()]
        if not entries:
            raise ValueError("zip 内容为空")
    return _import_entries(entries, display_name)


def import_skill_folder(src: Path) -> list[Skill]:
    """导入本地文件夹为技能（整体复制到 data/skills/<id>/）。"""
    if not src.exists() or not src.is_dir():
        raise ValueError(f"文件夹不存在或不是目录：{src}")
    entries: list[tuple[str, bytes]] = []
    for p in sorted(src.rglob("*")):
        if p.is_file():
            if any(part in ("__pycache__", ".git", "node_modules") for part in p.parts):
                continue
            try:
                entries.append((p.relative_to(src).as_posix(), p.read_bytes()))
            except OSError:
                continue
    if not entries:
        raise ValueError("文件夹中没有可导入的文件")
    return _import_entries(entries, src.name or "folder")


def _import_entries(entries: list[tuple[str, bytes]], display_name: str) -> list[Skill]:
    """把 (相对路径, 内容) 列表落盘为技能目录。多技能包（多个 SKILL.md）会全部导入。"""
    before = {s.id for s in _finalize_imported()}
    # 找出所有 SKILL.md 的位置 → 每个位置对应一个技能根
    md_positions = [rel for rel, _ in entries if rel.split("/")[-1] == _SKILL_MD]
    if not md_positions:
        # 无 SKILL.md：整个包作为单技能导入，以包名/首层目录命名
        top = entries[0][0].split("/")[0]
        root_name = top if "/" in entries[0][0] else display_name
        target_root = _data_skills_dir() / _slug_for_import(root_name, before)
        if target_root.exists():
            raise ValueError(f"目标目录已存在：{target_root}")
        for rel, data in entries:
            dest = target_root / rel
            if ".." in Path(rel).parts or Path(rel).is_absolute():
                continue  # 防路径穿越
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        _ensure_skill_md(target_root, target_root.name)
    else:
        for md_rel in md_positions:
            skill_root_rel = "/".join(md_rel.split("/")[:-1])
            skill_name = skill_root_rel.split("/")[-1] if skill_root_rel else display_name
            sid = _slug_for_import(skill_name, before)
            before.add(sid)
            target_root = _data_skills_dir() / sid
            if target_root.exists():
                raise ValueError(f"目标目录已存在：{target_root}")
            for rel, data in entries:
                if skill_root_rel and not rel.startswith(skill_root_rel + "/"):
                    continue
                inner = rel[len(skill_root_rel) + 1:] if skill_root_rel else rel
                if not inner or inner == _SKILL_MD:
                    continue
                if ".." in Path(inner).parts or Path(inner).is_absolute():
                    continue
                dest = target_root / inner
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            if not (target_root / _SKILL_MD).exists():
                # SKILL.md 在多层目录深处的情况：原样补齐
                md_data = next(data for rel, data in entries if rel == md_rel)
                dest = target_root / _SKILL_MD
                dest.write_bytes(md_data)
    imported = [s for s in _finalize_imported() if s.id not in before]
    if not imported:
        raise ValueError("导入完成但没有发现新技能（SKILL.md 解析失败或技能 id 重复）")
    return imported


def skill_dir_files(skill: Skill, limit: int = 20) -> list[str]:
    """列出技能目录内的文件（相对路径），供注入提示让模型知道可执行哪些脚本。"""
    d = Path(skill.dir) if skill.dir else Path(skill.path).parent
    if not d.exists():
        return []
    out: list[str] = []
    for p in sorted(d.rglob("*")):
        if p.is_file():
            rel = p.relative_to(d).as_posix()
            if rel != _SKILL_MD:
                out.append(rel)
            if len(out) >= limit:
                break
    return out


def enabled_skill_ids() -> set[str]:
    cfg = (config.load_config().get("extensions") or {}).get("skills") or {}
    enabled = cfg.get("enabled")
    if isinstance(enabled, list):
        return set(str(x) for x in enabled)
    # 未配置时默认全部启用
    return {s.id for s in discover_skills()}


def set_enabled_skills(ids: list[str]) -> dict:
    ex = config.load_config().get("extensions") or {}
    sk = dict(ex.get("skills") or {})
    sk["enabled"] = [str(x) for x in ids]
    ex["skills"] = sk
    config.save_config({"extensions": ex})
    return {"enabled": sk["enabled"]}


def match_skills(user_input: str, skills: list[Skill] | None = None, enabled: set[str] | None = None) -> list[Skill]:
    """按用户输入与技能的名称/描述/标签做关键词匹配（中英文混合，简单可靠）。"""
    skills = skills or discover_skills()
    enabled = enabled if enabled is not None else enabled_skill_ids()
    q = user_input.lower()
    hits: list[tuple[int, Skill]] = []
    for s in skills:
        if s.id not in enabled:
            continue
        # 归一化：去掉空白，让 "SQL 注入" 与 "SQL注入" 视作同一词
        q_norm = re.sub(r"\s+", "", q)
        # 分词：中文按连续 2 字以上，英文按单词；短语含中英混合（如 SQL注入、go.mod）
        words = set(re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9_]{3,}", q_norm))
        phrases = set(re.findall(r"(?:[a-z0-9_]+[\u4e00-\u9fff]+|[\u4e00-\u9fff]{3,4}|[a-z0-9_.]{4,})", q_norm))
        name_l = re.sub(r"\s+", "", s.name.lower())
        desc_l = re.sub(r"\s+", "", s.description.lower())
        tags_l = [t.lower() for t in s.tags]
        strong = 0
        strong += 3 if name_l in q else 0
        strong += sum(2 for t in tags_l if len(t) >= 2 and t in q)
        # 输入中的 3-4 字短语命中技能描述/名称 → 场景命中（如"SQL注入"）
        strong += sum(2 for p in phrases if len(p) >= 3 and (p in desc_l or p in name_l))
        # description 中出现的输入词（通用兜底），最多计 2 分
        weak = sum(1 for w in words if len(w) >= 2 and w in desc_l)
        score = strong + min(weak, 2)
        if score >= 3:
            hits.append((score, s))
    hits.sort(key=lambda x: (-x[0], -len(x[1].name)))
    return [s for _, s in hits[:2]]  # 最多注入 2 个，控制上下文


def skills_brief(skills: list[Skill] | None = None, enabled: set[str] | None = None) -> str:
    """供系统提示登记用的「名称+简介」清单（渐进加载的第一步）。"""
    skills = skills or discover_skills()
    enabled = enabled if enabled is not None else enabled_skill_ids()
    usable = [s for s in skills if s.id in enabled]
    if not usable:
        return ""
    return "可用技能（用户输入命中时，技能全文会自动注入；需要时使用对应工具）：\n" + "\n".join(s.brief() for s in usable)


def skill_full_prompt(hits: list[Skill]) -> str:
    parts = []
    for s in hits:
        text = f"===== 技能：{s.name} =====\n{s.body}"
        files = skill_dir_files(s)
        if files:
            text += ("\n\n技能目录（含随包脚本/资源，可直接用 list/read 查看细节，"
                     f"用 run_command 执行其中脚本）：{s.dir}\n"
                     + "\n".join(f"- {f}" for f in files))
        parts.append(text)
    return "\n\n".join(parts)
