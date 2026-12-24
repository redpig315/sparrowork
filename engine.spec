# -*- coding: utf-8 -*-
"""PyInstaller 打包配置（onedir 模式）—— SparrowWork 本地引擎。

用法（在项目根目录，需先 pip install pyinstaller）：
    pyinstaller engine.spec --noconfirm --distpath dist --workpath build/pyinstaller

产物：dist/engine/engine.exe 及其依赖文件（由 build_desktop.ps1 复制到
      src-tauri/resources/engine/ 后随 Tauri 安装包分发）。

注意：
  * 本文件只是 PyInstaller 的配置，不要直接用 python 执行；本机未运行 PyInstaller。
  * SPECPATH 是 PyInstaller 执行 spec 时注入的变量，指向本文件所在目录。
  * 引擎真正入口是同目录的 engine_entry.py。
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve()  # noqa: F821  # 由 PyInstaller 注入

# collect_submodules 在 spec 顶层就执行，此时 PyInstaller 尚未应用 pathex，
# 需先把项目根加入 sys.path，否则递归收集不到 engine 的子模块。
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# hiddenimports：显式覆盖 Web 栈、业务包全部子模块、文档解析依赖。
# engine 采用 collect_submodules 递归收集，避免遗漏 agent/context/docs/models/store 等子包。
hiddenimports = [
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.protocols",
    "uvicorn.lifespan",
    "fastapi",
    "starlette",
    "httpx",
    "httpcore",
    "anyio",
    "pydantic",
    "pydantic_core",
    "multipart",
    # 文档解析：PyMuPDF 新旧模块名都列出，openpyxl 供表格解析
    # （olefile 未在任何业务代码中使用，列在这里只会产生构建警告）
    "fitz",
    "pymupdf",
    "docx",
    "pptx",
    "openpyxl",
    # 可选依赖，装不上时业务代码会自动降级
    "tiktoken",
    # Browser Agent（R20）：playwright 驱动系统 Edge/Chrome
    "playwright",
] + collect_submodules("engine")

# datas：随包带上技能定义与已构建前端静态资源（离线可用）。
# 第二项是相对于运行时 _MEIPASS 的目标路径；不需要前端时可删掉 ui/dist 那一行。
datas = [
    (str(ROOT / "skills"), "skills"),
    (str(ROOT / "ui" / "dist"), "ui/dist"),
    # R18 内置工作流模板：workflows.py 按 __file__/workflows_builtin 定位，
    # 冻结后 __file__ 在 _internal/engine 下，datas 目标必须与之对齐。
    (str(ROOT / "engine" / "workflows_builtin"), "engine/workflows_builtin"),
]

# playwright 的 node 驱动目录必须随包分发（约 50MB），否则冻结后启动浏览器直接崩；
# 运行时 playwright 按 Path(__file__).parent.parent/"driver" 定位，
# datas 目标 "playwright/driver" 与 _internal/playwright/ 布局对齐。
import playwright as _pw  # noqa: E402
_pw_driver = Path(_pw.__file__).resolve().parent / "driver"
if _pw_driver.exists():
    datas.append((str(_pw_driver), "playwright/driver"))

a = Analysis(  # noqa: F821
    [str(ROOT / "engine_entry.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,   # onedir：依赖交给下面的 COLLECT
    name="engine",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    # console=False 时 Windows 不弹黑色控制台窗口，适合正式发布；
    # 排查启动失败时改成 True 可看到 uvicorn 的报错输出（改完重新打包即可）。
    # engine_entry.py 已对 sys.stdout / sys.stderr 为 None 做了兜底。
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="engine",   # 输出目录名 => dist/engine/
)
