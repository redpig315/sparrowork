"""任务工作区：目录校验、自动创建与请求级作用域。"""
from __future__ import annotations

import re
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import config


class WorkspaceError(ValueError):
    """可向用户展示的工作区错误。"""


def safe_name(value: str, fallback: str = "task", limit: int = 48) -> str:
    """生成可跨平台使用的单个目录名。"""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text)
    text = re.sub(r"\s+", "_", text).strip(" ._")
    if not text:
        text = fallback
    # Windows 保留设备名，即使带扩展名也不能作为目录名。
    stem = text.split(".", 1)[0].upper()
    if stem in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10))}:
        text = f"_{text}"
    return text[:limit].rstrip(" .") or fallback


def validate_directory(path: str, *, allow_relative: bool = False) -> Path:
    """校验并返回规范绝对路径；不会隐式创建目录。"""
    raw = str(path or "").strip()
    if not raw:
        raise WorkspaceError("工作区路径不能为空")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        if not allow_relative:
            raise WorkspaceError("任务工作区必须使用绝对路径")
        candidate = config.ROOT / candidate
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise WorkspaceError(f"工作区路径无法解析：{exc}") from exc
    if not resolved.exists():
        raise WorkspaceError(f"文件夹不存在：{resolved}")
    if not resolved.is_dir():
        raise WorkspaceError(f"路径不是文件夹：{resolved}")
    return resolved


def create_task_workspace(task_id: str, title: str) -> Path:
    """在应用任务区创建独立目录，任务 ID 保证名称唯一。"""
    root = (config.WORKSPACE_DIR / "tasks").resolve()
    root.mkdir(parents=True, exist_ok=True)
    base = f"{safe_name(task_id, 'task', 24)}-{safe_name(title)}"
    candidate = root / base
    # 兼容旧任务或用户手动预建的同名目录。
    if candidate.exists():
        base = f"{base}-{uuid.uuid4().hex[:6]}"
        candidate = root / base
    try:
        candidate.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise WorkspaceError(f"无法新建任务文件夹：{exc}") from exc
    return candidate.resolve()


def task_workspace(task: dict | None) -> str:
    """任务目录为空时继承全局工作区；非空时必须可用。"""
    if not task:
        return ""
    raw = str(task.get("workspace") or "").strip()
    if not raw:
        return ""
    return str(validate_directory(raw))


def resolve_task_workspace(body: dict, *, task_id: str, title: str,
                           creating: bool = False) -> str:
    """解析 create / existing / inherit 三种保存模式，返回绝对路径或空值。"""
    mode = str(body.get("workspace_mode") or "").strip().lower()
    raw = str(body.get("workspace") or "").strip()
    if mode not in ("", "create", "existing", "inherit"):
        raise WorkspaceError("workspace_mode 只能是 create / existing / inherit")
    if mode == "inherit":
        return ""
    if mode == "create" or (creating and not mode and not raw):
        return str(create_task_workspace(task_id, title))
    if not raw:
        if creating:
            return str(create_task_workspace(task_id, title))
        raise WorkspaceError("请选择工作区文件夹")
    return str(validate_directory(raw))


@contextmanager
def workspace_scope(path: str) -> Iterator[None]:
    """在当前请求/运行中临时切换工作区，并保证恢复。"""
    token = config.set_active_workspace(str(path or "").strip())
    try:
        yield
    finally:
        config.reset_active_workspace(token)
