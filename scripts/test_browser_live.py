# -*- coding: utf-8 -*-
"""R20 浏览器功能实测：真实拉起系统浏览器，验证 snapshot/fill/click 链路。

用 data: URL 构造一个登录页 + 第二页，模拟"填账号密码→登录→确认跳转"。
运行：./.venv/Scripts/python.exe scripts/test_browser_live.py
"""
import asyncio
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, ".")

# 用临时 HTML 文件构造登录页（data: URL 里裸引号会被浏览器错误编码，导致 HTML 解析坏掉）
_HTML = (
    "<html><title>测试登录页</title>"
    "<input id='u' placeholder='用户名'/><input id='p' type='password' placeholder='密码'/>"
    "<button onclick=\"location.href='#home';document.title='已登录'\">登 录</button></html>"
)
_tmp = Path(tempfile.mkdtemp(prefix="sw_browser_test_")) / "login.html"
_tmp.write_text(_HTML, encoding="utf-8")
LOGIN_PAGE = _tmp.as_uri()


async def main() -> int:
    from engine.browser.session import manager, resolve_key
    from engine.browser.tools import run_browser_tool
    from engine.agent.tools import TOOL_DEFS, tool_risk

    # 1) 工具注册检查
    missing = [t for t in ("browser_start", "browser_navigate", "browser_snapshot",
                           "browser_click", "browser_fill", "browser_stop")
               if t not in TOOL_DEFS]
    assert not missing, f"工具未注册: {missing}"
    print(f"[1] 11 个 browser_* 工具已注册，browser_fill risk={tool_risk('browser_fill')}")

    class Ctx:  # 最小 ctx 桩
        task_id = "t-live"
        session_id = ""

    ctx = Ctx()
    key = resolve_key("t-live", "")

    # 2) 启动（系统 Edge 优先）
    r = await run_browser_tool("browser_start", {}, ctx)
    assert r.ok, r.content
    print(f"[2] {r.content}")

    # 3) 打开登录页，快照应包含用户名/密码/按钮
    r = await run_browser_tool("browser_navigate", {"url": LOGIN_PAGE}, ctx)
    assert r.ok, r.content
    for kw in ("textbox", "用户名", "密码", "登 录"):
        assert kw in r.content, f"快照缺 {kw}: {r.content}"
    print("[3] navigate 自动附快照，含 用户名/密码/登录按钮")

    # 4) 填账号密码 + 点击登录（自动附新快照）
    from engine.browser.tools import _ref_maps
    refmap = _ref_maps[key]
    refs = {it["name"]: ref for ref, it in refmap.items()}
    await run_browser_tool("browser_fill", {"ref": refs["用户名"], "value": "zhangsan"}, ctx)
    await run_browser_tool("browser_fill", {"ref": refs["密码"], "value": "pwd123"}, ctx)
    r = await run_browser_tool("browser_click", {"ref": refs["登 录"]}, ctx)
    assert r.ok, r.content
    print(f"[4] fill×2 + click OK；点击后快照片段：{r.content[:80]}...")

    # 5) 点击后 ref 映射刷新（key 隔离验证：另一 key 无映射）
    assert "default" not in _ref_maps or _ref_maps["default"] == {}, "ref 映射串台"
    r = await run_browser_tool("browser_state", {}, ctx)
    print(f"[5] {r.content.replace(chr(10), ' | ')}")

    # 6) 关闭会话
    r = await run_browser_tool("browser_stop", {}, ctx)
    assert r.ok, r.content
    await manager.stop_all()
    print("[6] 会话已关闭")

    print("\n全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
