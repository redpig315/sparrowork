"""运行事件持久化与工具输出归档。"""
from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from . import config
from .store import db


def spill_tool_output(run_id: str, tool_name: str, call_id: str,
                      content: str, preview_chars: int = 16000) -> dict[str, Any] | None:
    """保存完整工具输出，返回可写入 ToolResult.meta 的索引信息。"""
    if not content:
        return None
    config.SPILLS_DIR.mkdir(parents=True, exist_ok=True)
    run_dir = config.SPILLS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    spill_id = "spill_" + uuid.uuid4().hex[:12]
    target = run_dir / f"{spill_id}.txt"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{spill_id}.", suffix=".tmp", dir=str(run_dir))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    archive_note = f"\n\n[完整输出已归档：{spill_id}，共 {len(content)} 字符]"
    body_limit = max(1000, int(preview_chars)) - len(archive_note)
    if len(content) <= body_limit:
        body = content
    else:
        head = min(12000, max(200, int(body_limit * 0.75)))
        tail = max(1, body_limit - head)
        omitted = len(content) - head - tail
        body = (
            content[:head]
            + f"\n\n... [已省略中间 {omitted} 字符] ...\n\n"
            + content[-tail:]
        )
    preview = body + archive_note
    db.add_spill(spill_id, run_id, tool_name, call_id, str(target), len(content), preview)
    return {
        "spill_id": spill_id,
        "spill_chars": len(content),
        "spill_preview_chars": len(preview),
        "output_truncated": True,
        "_preview": preview,
    }


def read_spill(spill_id: str, run_id: str) -> str | None:
    """按运行 ID 校验归属后读取归档，避免凭随机 ID 越权读取其他运行。"""
    row = db.get_spill(spill_id, run_id)
    if not row:
        return None
    path = Path(row["path"]).resolve()
    try:
        path.relative_to(config.SPILLS_DIR.resolve())
    except ValueError:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None
