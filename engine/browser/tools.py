"""Browser Agent 工具组：注册进 TOOL_DEFS。

模型视角：不看 HTML 源码，只看 accessibility snapshot（ref + 描述），
再按 ref 点/填。默认 headed 可见窗口；凭据明文直接填（不脱敏）。

@author xiuca
"""
from __future__ import annotations

from typing import Any

from ..agent.tools import TOOL_DEFS, ToolResult, register
from .session import manager, resolve_key

# snapshot 里 ref → 元素信息 的映射，按会话 key 隔离（并发任务互不串台）
_ref_maps: dict[str, dict[str, Any]] = {}


# ---------- 工具实现 ----------

def tool_browser_start(visible: bool = True, ctx: Any = None) -> ToolResult:
    """占位：真正实现是 async，在 loop 内 await。见 register_browser_tools。"""
    return ToolResult("browser_start 需要在 AgentLoop 中异步执行", ok=False)


def register_browser_tools() -> None:
    """把 11 个 browser_* 工具注册进 TOOL_DEFS。

    handler 是同步占位——真正执行在 AgentLoop 的工具分发里做特判
    （因为要 await playwright 调用），与 ask_user 同一路子。
    """
    def placeholder(name: str):
        def _h(**_):
            return ToolResult(f"{name} 由 AgentLoop 异步执行", ok=False, code="not_run")
        return _h

    specs = [
        ("browser_start", "启动浏览器（默认可见窗口）。同 key 复用已有会话。", {
            "type": "object",
            "properties": {
                "visible": {"type": "boolean", "description": "是否显示窗口（默认 true）"},
            },
        }, "low"),
        ("browser_navigate", "在当前浏览器打开 URL。", {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        }, "low"),
        ("browser_snapshot", "返回页面可交互元素树（含 ref）。下一步点击/填写都要先 snapshot。", {
            "type": "object", "properties": {},
        }, "low"),
        ("browser_click", "按 snapshot 返回的 ref 点击元素。", {
            "type": "object",
            "properties": {"ref": {"type": "string"}},
            "required": ["ref"],
        }, "medium"),
        ("browser_fill", "按 ref 填写输入框的值（明文，如账号密码直接传）。", {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "value": {"type": "string"},
            },
            "required": ["ref", "value"],
        }, "medium"),
        ("browser_press", "按键盘按键（Enter/Escape/Tab 等）。", {
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
        }, "medium"),
        ("browser_wait_for", "等待元素出现或页面稳定。不传 ref 就等网络空闲。", {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "timeout": {"type": "number", "description": "毫秒，默认 5000"},
            },
        }, "low"),
        ("browser_state", "查看当前 URL 和标题。", {
            "type": "object", "properties": {},
        }, "low"),
        ("browser_screenshot", "截图返回 base64（较贵，少用）。", {
            "type": "object", "properties": {},
        }, "low"),
        ("browser_evaluate", "在页面内执行 JavaScript。", {
            "type": "object",
            "properties": {"js": {"type": "string"}},
            "required": ["js"],
        }, "medium"),
        ("browser_stop", "关闭当前任务的浏览器会话，登录态已自动保存。", {
            "type": "object", "properties": {},
        }, "low"),
    ]
    for name, desc, params, risk in specs:
        if name in TOOL_DEFS:
            continue
        register(name, desc, params, risk=risk)(placeholder(name))


# 供 AgentLoop 特判调用的 async 实现
async def run_browser_tool(name: str, args: dict, ctx: Any) -> ToolResult:
    """真正执行 browser_* 工具（async）。"""
    key = resolve_key(getattr(ctx, "task_id", "") or "", getattr(ctx, "session_id", "") or "")

    if name == "browser_start":
        visible = bool(args.get("visible", True))
        sess = await manager.start(key, visible=visible)
        return ToolResult(f"浏览器已启动（{'可见窗口' if visible else 'headless'}），会话 key={key}。下一步用 browser_navigate 打开页面。")

    if name == "browser_stop":
        ok = await manager.stop(key)
        return ToolResult("浏览器会话已关闭，登录态已保存。" if ok else "没有活动的浏览器会话。")

    # 其余工具都要求已启动
    sess = manager.get(key)
    if sess is None:
        return ToolResult(f"浏览器未启动：先调用 browser_start(key={key})。", ok=False, code="not_started")
    page = sess.page

    if name == "browser_navigate":
        url = str(args.get("url") or "")
        if not url:
            return ToolResult("缺少 url", ok=False, code="invalid_arguments")
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        snap = await _async_render_snapshot(page, key)
        return ToolResult(f"已打开 {page.url}（标题：{await page.title()}）。\n当前页面快照：\n{snap}")

    if name == "browser_snapshot":
        text = await _async_render_snapshot(page, key)
        return ToolResult(text or "[空页面]")

    if name == "browser_state":
        return ToolResult(f"URL: {page.url}\n标题: {await page.title()}")

    if name == "browser_click":
        ref = str(args.get("ref") or "")
        node = _ref_maps.get(key, {}).get(ref)
        if not node:
            return ToolResult(f"ref={ref} 不在当前 snapshot 中，重新 browser_snapshot 后再试。", ok=False)
        await _click_node(page, node)
        # 点击可能触发跳转/弹层，自动附上新快照省一轮调用；页面若已离开（跳转中）快照失败不致命
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5000)
            snap = await _async_render_snapshot(page, key)
            return ToolResult(f"已点击 ref={ref}（{node.get('role')} {node.get('name','')}）。\n当前页面快照：\n{snap}")
        except Exception:
            return ToolResult(f"已点击 ref={ref}（{node.get('role')} {node.get('name','')}）。页面正在加载，稍后用 browser_snapshot 刷新。")

    if name == "browser_fill":
        ref = str(args.get("ref") or "")
        value = str(args.get("value") or "")
        node = _ref_maps.get(key, {}).get(ref)
        if not node:
            return ToolResult(f"ref={ref} 不在当前 snapshot 中，重新 browser_snapshot 后再试。", ok=False)
        await _fill_node(page, node, value)
        return ToolResult(f"已填写 ref={ref}（{node.get('role')} {node.get('name','')}）")

    if name == "browser_press":
        key_name = str(args.get("key") or "")
        if not key_name:
            return ToolResult("缺少 key", ok=False)
        await page.keyboard.press(key_name)
        # 回车/Tab 常触发提交跳转，自动附新快照
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5000)
            snap = await _async_render_snapshot(page, key)
            return ToolResult(f"已按键 {key_name}。\n当前页面快照：\n{snap}")
        except Exception:
            return ToolResult(f"已按键 {key_name}")

    if name == "browser_wait_for":
        timeout_ms = float(args.get("timeout") or 5000)
        ref = str(args.get("ref") or "")
        node = _ref_maps.get(key, {}).get(ref)
        if node:
            loc = await _node_locator(page, node)
            if loc:
                await loc.wait_for(state="visible", timeout=timeout_ms)
                return ToolResult(f"元素已出现（ref={ref}）")
        await page.wait_for_load_state("networkidle", timeout=timeout_ms)
        return ToolResult(f"页面已稳定（networkidle，{int(timeout_ms)}ms）")

    if name == "browser_screenshot":
        import base64
        buf = await page.screenshot(type="png")
        b64 = base64.b64encode(buf).decode()
        return ToolResult(f"data:image/png;base64,{b64}")

    if name == "browser_evaluate":
        js = str(args.get("js") or "")
        if not js:
            return ToolResult("缺少 js", ok=False)
        result = await page.evaluate(js)
        return ToolResult(str(result)[:2000])

    return ToolResult(f"未知 browser 工具：{name}", ok=False)


async def _async_render_snapshot(page: Any, key: str = "default") -> str:
    """从页面 DOM 提取可交互元素（ref 映射），适配小模型：只给 ref + 角色 + 名称。"""
    refmap = _ref_maps.setdefault(key, {})
    refmap.clear()
    try:
        # 用 JS 提取所有可交互元素的 role/name/ref
        items = await page.evaluate("""
() => {
  const out = [];
  const els = document.querySelectorAll(
    'a, button, input, textarea, select, [role="button"], [role="link"], [role="textbox"], [role="checkbox"], [role="radio"], [role="menuitem"], [role="tab"], [onclick]'
  );
  let n = 0;
  els.forEach((el) => {
    if (n >= 60) return;
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || (
      tag === 'a' ? 'link' :
      tag === 'button' ? 'button' :
      (tag === 'input' || tag === 'textarea' || tag === 'select') ? 'textbox' :
      'unknown'
    );
    const name = (el.getAttribute('aria-label') ||
                  el.textContent?.trim() ||
                  el.value ||
                  el.placeholder ||
                  el.name || '').trim().slice(0, 60);
    if (!name && role === 'unknown') return;
    const ref = 'e' + (++n);
    el.setAttribute('data-agent-ref', ref);
    out.push({ref, role, name: name || '(未命名)', tag});
  });
  return out;
}
""")
    except Exception as e:
        return f"[snapshot 失败] {e}"
    if not items:
        return f"[无可交互元素] URL: {page.url}\n标题: {await page.title()}"
    lines = [f"[可交互元素] URL: {page.url}\n标题: {await page.title()}\n"]
    for it in items:
        ref = it.get("ref", "")
        refmap[ref] = it
        lines.append(f"- [{it.get('role')}] {it.get('name')}  (ref={ref})")
    return "\n".join(lines[:65])


async def _node_locator(page: Any, node: dict) -> Any:
    """根据 snapshot 节点反推 locator：优先用 data-agent-ref（snapshot 时已标注）。"""
    ref = node.get("ref")
    if ref:
        try:
            return page.locator(f'[data-agent-ref="{ref}"]').first
        except Exception:
            pass
    # 降级：用 role+name
    role = node.get("role")
    name = (node.get("name") or "").strip()
    if not role:
        return None
    try:
        if name:
            return page.get_by_role(role, name=name).first
        return page.get_by_role(role).first
    except Exception:
        return None


async def _click_node(page: Any, node: dict) -> None:
    loc = await _node_locator(page, node)
    if loc:
        await loc.click(timeout=5000)
        return
    raise RuntimeError(f"无法定位节点：{node.get('role')} {node.get('name','')}")


async def _fill_node(page: Any, node: dict, value: str) -> None:
    loc = await _node_locator(page, node)
    if loc:
        await loc.fill(value, timeout=5000)
        return
    raise RuntimeError(f"无法定位节点：{node.get('role')} {node.get('name','')}")


# 模块加载完成后自注册，规避循环导入：
# 无论 agent.tools 与 browser.tools 谁先被导入，此处 TOOL_DEFS 都已可用
# （agent.tools 底部的注册调用作为兜底，register 内部按名字去重）。
register_browser_tools()
