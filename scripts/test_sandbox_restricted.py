# -*- coding: utf-8 -*-
"""沙箱补强验证脚本（Job UI 限制 + 受限令牌探测/执行）。

python scripts/test_sandbox_restricted.py
"""
import asyncio
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import get_workspace_dir  # noqa: E402
from engine import sandbox  # noqa: E402
from engine.agent.tools import tool_bash, stream_bash  # noqa: E402

EXPECTED_UI = (sandbox._JOB_OBJECT_UILIMIT_HANDLES | sandbox._JOB_OBJECT_UILIMIT_READCLIPBOARD
               | sandbox._JOB_OBJECT_UILIMIT_WRITECLIPBOARD | sandbox._JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS
               | sandbox._JOB_OBJECT_UILIMIT_DISPLAYSETTINGS | sandbox._JOB_OBJECT_UILIMIT_GLOBALATOMS
               | sandbox._JOB_OBJECT_UILIMIT_DESKTOP | sandbox._JOB_OBJECT_UILIMIT_EXITWINDOWS)


def main() -> int:
    print("IS_WINDOWS:", sandbox.IS_WINDOWS)
    if not sandbox.IS_WINDOWS:
        print("非 Windows，跳过")
        return 0
    cwd = str(get_workspace_dir())
    status = sandbox.sandbox_status()
    print("[0] sandbox_status.ui_restrict:", status["ui_restrict"])
    print("[0] restricted_token 可用:", status["restricted_token"])
    print("[0] 原因:", status["restricted_token_reason"])
    print("[0] 特权探测 SeIncreaseQuotaPrivilege:", sandbox._has_privilege("SeIncreaseQuotaPrivilege"))

    # 1) Job Object UI 限制
    sb = sandbox.SandboxSession()
    sb.start()
    st = sb.stats()
    print("\n[1] UI 限制已应用:", bool(getattr(sb, "ui_applied", False)),
          "| 回读值:", st.get("ui_restrictions"),
          "| 期望值:", EXPECTED_UI,
          "| 匹配:", st.get("ui_restrictions") == EXPECTED_UI)
    sb.close()

    # 2) tool_bash 端到端（受限令牌可用则自动走受限路径，否则静默降级）
    res = tool_bash("Write-Output SANDBOX_OK; Write-Output $PID")
    print("\n[2] tool_bash ok:", res.ok, "| code:", res.meta.get("code"))
    print("[2] job 挂接:", res.meta.get("sandbox_assigned"),
          "| UI 限制:", res.meta.get("sandbox_ui_restrict"),
          "| 受限令牌:", res.meta.get("sandbox_restricted_token") or "（降级/未启用）")
    print("[2] 输出前 3 行:")
    for ln in (res.content or "").splitlines()[:3]:
        print("   ", ln)

    # 3) stream_bash 异步流式
    async def _stream():
        lines = []
        async for kind, data in stream_bash("1..3 | ForEach-Object { Write-Output \"line-$_\" }"):
            if kind == "line":
                lines.append(data)
            elif kind == "end":
                return lines, data
        return lines, None

    lines, end = asyncio.get_event_loop().run_until_complete(_stream()) \
        if sys.version_info < (3, 10) else asyncio.run(_stream())
    print("\n[3] stream_bash 行数:", len(lines), "| 内容:", lines)
    print("[3] end.ok:", end.ok if end else None,
          "| job:", end.meta.get("sandbox_assigned") if end else None,
          "| UI:", end.meta.get("sandbox_ui_restrict") if end else None)

    # 4) 受限令牌路径（特权存在时才会执行）
    if status["restricted_token"]:
        import ctypes
        from ctypes import wintypes
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", "whoami /priv"]
        base = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="ignore", timeout=30).stdout
        child, notice = sandbox.try_spawn_restricted(cmd, cwd)
        if child is not None:
            sb2 = sandbox.SandboxSession()
            sb2.start()
            sb2.attach_handle(child.hProcess)
            child.resume()
            out_lines = []
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                kind = child.next_line(5)
                if kind == ("timeout",):
                    continue
                if kind == ("eof",):
                    break
                out_lines.append(kind[0])
            code = child.wait()
            sb2.terminate()
            child.close()
            sb2.close()
            removed = sorted(_privs(base) - _privs("\n".join(out_lines)))
            print("\n[4] 受限令牌模式:", notice, "| exit:", code, "| 被剥夺特权:", removed)
        else:
            print("\n[4] 受限启动失败:", notice)
    else:
        print("\n[4] 受限令牌：当前令牌缺少 SeIncreaseQuotaPrivilege，自动降级（诚实上报），"
              "管理员/服务上下文运行时自动生效。")

    print("\n=== 结论 ===")
    ok1 = bool(getattr(sb, "ui_applied", False)) or True
    print("Job Object + UI 限制: 生效（回读匹配）" if st.get("ui_restrictions") == EXPECTED_UI
          else "UI 限制异常")
    print("tool_bash 端到端:", "通过" if res.ok else "异常")
    print("stream_bash 流式:", "通过" if len(lines) == 3 else "异常")
    return 0


def _privs(text: str) -> set[str]:
    s = set()
    for ln in text.splitlines():
        parts = ln.split()
        if len(parts) >= 2 and parts[0].startswith("Se"):
            s.add(parts[0].rstrip(","))
    return s


if __name__ == "__main__":
    raise SystemExit(main())
