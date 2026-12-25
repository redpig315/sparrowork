# -*- coding: utf-8 -*-
"""README 截图生成：主界面 + 样式设置中心（v0.11.1 新质感 UI）。

前置：engine.exe 运行于 8765；vite dev 运行于 5173。
运行：./.venv/Scripts/python.exe scripts/make_readme_shots.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, ".")
OUT = Path("D:/code/小模型coder/github-publish/docs")


async def main() -> int:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch(channel="msedge", headless=True)
        except Exception:
            browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={"width": 1440, "height": 900},
                                      device_scale_factor=2)
        await page.goto("http://127.0.0.1:5173", wait_until="networkidle")
        await page.wait_for_timeout(2500)  # 等会话列表/遥测条数据加载

        # 1) 主界面：点进一个历史会话，展示真实对话与执行轨迹
        OUT.mkdir(parents=True, exist_ok=True)
        try:
            await page.locator(".session-row", has_text="展示一下你的新功能").first.click(timeout=4000)
            await page.wait_for_timeout(3000)
        except Exception as e:
            print("session click fallback:", e)
        # 展示性清理：滚到消息顶部；隐藏离线环境才出现的红色连接横幅（连上模型时本就不显示）
        await page.evaluate("""() => {
            const el = document.querySelector('.chat-scroll');
            if (el) el.scrollTop = 0;
            document.querySelectorAll('.topbar, .top-bar, header').forEach((b) => {
                if (b.textContent && b.textContent.includes('模型连接异常')) b.style.display = 'none';
            });
        }""")
        await page.wait_for_timeout(600)
        await page.screenshot(path=str(OUT / "ui-preview.png"), full_page=False)
        print("shot 1: ui-preview.png")

        # 2) 样式设置中心（appearance 标签，含主题色卡/强调色/密度）
        await page.click(".side-settings")
        await page.wait_for_timeout(1500)
        await page.screenshot(path=str(OUT / "ui-style-settings.png"), full_page=False)
        print("shot 2: ui-style-settings.png")

        await browser.close()
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
