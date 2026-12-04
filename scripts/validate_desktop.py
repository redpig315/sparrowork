# -*- coding: utf-8 -*-
"""桌面化交付物静态校验（不编译、不联网、不安装任何依赖）。

用法（项目根目录）：
    .venv/Scripts/python.exe scripts/validate_desktop.py

校验项：
  1. 所有 JSON 文件可被 json.load 解析；
  2. Cargo.toml 可被 tomllib 解析，并检查关键字段与依赖；
  3. tauri.conf.json / capabilities 的关键配置；
  4. 全部交付文件齐全；
  5. ui/package.json 原有字段未丢失、新增 tauri 相关字段存在；
  6. 图标 PNG/ICO 可被 PIL 打开且尺寸正确；
  7. Rust 源码基本结构（关键 Tauri 2 API、花括号配对）；
  8. Python 脚本语法（compile，不执行）；
  9. PowerShell 脚本为 UTF-8 BOM 且含中文提示、关键流程齐全。
"""
from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """记录一条校验结果。"""
    results.append((name, bool(ok), detail))


def read_text(rel: str) -> str:
    # utf-8-sig 兼容带 BOM 的 PowerShell 脚本
    return (ROOT / rel).read_text(encoding="utf-8-sig")


# ---------------------------------------------------------------- 1. 文件齐全
REQUIRED_FILES = [
    "src-tauri/Cargo.toml",
    "src-tauri/build.rs",
    "src-tauri/tauri.conf.json",
    "src-tauri/capabilities/default.json",
    "src-tauri/src/main.rs",
    "src-tauri/icons/32x32.png",
    "src-tauri/icons/128x128.png",
    "src-tauri/icons/128x128@2x.png",
    "src-tauri/icons/icon.png",
    "src-tauri/icons/icon.ico",
    "src-tauri/icons/README.md",
    "engine.spec",
    "engine_entry.py",
    "启动桌面版.bat",
    "scripts/start_app.ps1",
    "scripts/build_desktop.ps1",
    "scripts/README.md",
    "scripts/validate_desktop.py",
    "桌面化说明.md" if (ROOT / "桌面化说明.md").is_file() else "docs/桌面化说明.md",
    "ui/package.json",
]
for rel in REQUIRED_FILES:
    check(f"文件齐全：{rel}", (ROOT / rel).is_file())


# ---------------------------------------------------------------- 2. JSON 语法
JSON_FILES = [
    "src-tauri/tauri.conf.json",
    "src-tauri/capabilities/default.json",
    "ui/package.json",
]
for rel in JSON_FILES:
    try:
        with (ROOT / rel).open("r", encoding="utf-8") as fp:
            data = json.load(fp)
        check(f"JSON 合法：{rel}", True, f"顶层键 {len(data)} 个")
    except Exception as exc:  # noqa: BLE001
        check(f"JSON 合法：{rel}", False, str(exc))


# ---------------------------------------------------------------- 3. TOML 语法
try:
    cargo = tomllib.loads(read_text("src-tauri/Cargo.toml"))
    pkg = cargo["package"]
    deps = cargo["dependencies"]
    bdeps = cargo["build-dependencies"]
    check("Cargo.toml 可解析（tomllib）", True)
    check("package.name = sparrowwork", pkg.get("name") == "sparrowwork")
    check("edition = 2021", pkg.get("edition") == "2021")
    check(
        "tauri 2 + tray-icon feature",
        deps["tauri"]["version"] == "2"
        and "tray-icon" in deps["tauri"].get("features", []),
    )
    _tb = bdeps.get("tauri-build")
    check("build-dependencies tauri-build = 2",
          _tb == "2" or (isinstance(_tb, dict) and _tb.get("version") == "2"))
    for dep in ("tauri-plugin-shell", "tauri-plugin-dialog", "serde", "serde_json"):
        check(f"依赖存在：{dep}", dep in deps)
except Exception as exc:  # noqa: BLE001
    check("Cargo.toml 解析与字段", False, str(exc))


# ---------------------------------------------------------------- 4. Tauri 配置
try:
    conf = json.loads(read_text("src-tauri/tauri.conf.json"))
    build, app, bundle = conf["build"], conf["app"], conf["bundle"]
    win = app["windows"][0]

    def script_of(value) -> str:
        if isinstance(value, str):
            return value
        return value.get("script", "") if isinstance(value, dict) else ""

    def cwd_of(value) -> str:
        return value.get("cwd", "") if isinstance(value, dict) else ""

    engine_version = ""
    try:
        m = re.search(r'ENGINE_VERSION\s*=\s*"([^"]+)"', read_text("engine/_version.py"))
        if m:
            engine_version = m.group(1)
    except Exception:
        pass

    cases = [
        ("$schema 指向 v2", conf.get("$schema", "").startswith("https://schema.tauri.app/config/2")),
        ("identifier", conf.get("identifier") == "com.sparrowwork.app"),
        ("productName", conf.get("productName") == "SparrowWork"),
        ("version 与引擎一致", conf.get("version") == engine_version),
        ("frontendDist = ../ui/dist", build.get("frontendDist") == "../ui/dist"),
        ("devUrl", build.get("devUrl") == "http://127.0.0.1:5173"),
        ("beforeDevCommand = npm run dev", script_of(build.get("beforeDevCommand")) == "npm run dev"),
        ("beforeDevCommand 在 ../ui 执行", cwd_of(build.get("beforeDevCommand")) == "../ui"),
        ("beforeBuildCommand = npm run build", script_of(build.get("beforeBuildCommand")) == "npm run build"),
        ("beforeBuildCommand 在 ../ui 执行", cwd_of(build.get("beforeBuildCommand")) == "../ui"),
        ("窗口 label = main", win.get("label") == "main"),
        ("窗口标题", win.get("title") == "SparrowWork"),
        ("窗口尺寸 1440x900 / 最小 1000x640",
         win.get("width") == 1440 and win.get("height") == 900
         and win.get("minWidth") == 1000 and win.get("minHeight") == 640),
        ("app.security.csp = null", app["security"].get("csp", "缺失") is None),
        ("bundle.active = true", bundle.get("active") is True),
        ("bundle.targets = all", bundle.get("targets") == "all"),
        ("bundle.icon 齐全", len(bundle.get("icon", [])) == 5),
        ("bundle.resources 含引擎目录", any("engine" in r for r in bundle.get("resources", []))),
    ]
    for name, ok in cases:
        check(f"tauri.conf.json：{name}", ok)
except Exception as exc:  # noqa: BLE001
    check("tauri.conf.json 关键配置", False, str(exc))


# ---------------------------------------------------------------- 5. capabilities
try:
    caps = json.loads(read_text("src-tauri/capabilities/default.json"))
    check("capabilities.windows = [main]", caps.get("windows") == ["main"])
    perms = caps.get("permissions", [])
    flat = [p if isinstance(p, str) else p.get("identifier", "") for p in perms]
    for need in ("core:default", "shell:allow-spawn", "shell:allow-execute", "dialog:allow-open"):
        check(f"capabilities 含 {need}", need in flat)
    scoped = [p for p in perms if isinstance(p, dict) and p.get("allow")]
    check("shell 命令有 scope 限制", len(scoped) >= 2, f"{len(scoped)} 个带 allow 的权限")
except Exception as exc:  # noqa: BLE001
    check("capabilities 校验", False, str(exc))


# ---------------------------------------------------------------- 6. package.json 合并
try:
    pkg = json.loads(read_text("ui/package.json"))
    originals = {
        "name": "sparrowwork-ui",
        "version": "0.1.0",
        "private": True,
        "type": "module",
    }
    check("ui/package.json 原有顶层字段", all(pkg.get(k) == v for k, v in originals.items()))
    original_scripts = {
        "dev": "vite --host 127.0.0.1",
        "build": "tsc -b && vite build",
        "preview": "vite preview --host 127.0.0.1",
    }
    check("ui/package.json 原有 scripts 未改动",
          all(pkg["scripts"].get(k) == v for k, v in original_scripts.items()))
    check("ui/package.json 原有 dependencies 未丢失",
          all(k in pkg["dependencies"] for k in ("react", "react-dom")))
    check("ui/package.json 原有 devDependencies 未丢失",
          all(k in pkg["devDependencies"] for k in
              ("@types/react", "@types/react-dom", "@vitejs/plugin-react", "typescript", "vite")))
    check("ui/package.json 新增 3 个 tauri scripts",
          all(pkg["scripts"].get(k) == v for k, v in
              {"tauri": "tauri", "tauri:dev": "tauri dev", "tauri:build": "tauri build"}.items()))
    check("ui/package.json 新增 @tauri-apps/cli ^2.0.0",
          pkg["devDependencies"].get("@tauri-apps/cli") == "^2.0.0")
except Exception as exc:  # noqa: BLE001
    check("ui/package.json 合并校验", False, str(exc))


# ---------------------------------------------------------------- 7. 图标
try:
    from PIL import Image

    expected = {
        "32x32.png": (32, 32),
        "128x128.png": (128, 128),
        "128x128@2x.png": (256, 256),
        "icon.png": (512, 512),
    }
    for name, size in expected.items():
        path = ROOT / "src-tauri" / "icons" / name
        with Image.open(path) as im:
            im.verify()  # 校验文件完整性
        with Image.open(path) as im:
            check(f"图标 {name} 尺寸 {size}", im.size == size, f"实际 {im.size}，格式 {im.format}")
    with Image.open(ROOT / "src-tauri" / "icons" / "icon.ico") as im:
        check("图标 icon.ico 可用", im.format == "ICO" and im.size[0] >= 16,
              f"格式 {im.format}，默认尺寸 {im.size}")
except ImportError as exc:
    check("PIL 可用（校验图标需要）", False, str(exc))
except Exception as exc:  # noqa: BLE001
    check("图标校验", False, str(exc))


# ---------------------------------------------------------------- 8. Rust 源码结构
try:
    rust = read_text("src-tauri/src/main.rs")
    tokens = [
        "fn main()",
        "tauri::Builder::default()",
        ".plugin(tauri_plugin_shell::init())",
        ".plugin(tauri_plugin_dialog::init())",
        ".manage(EngineState::default())",
        ".setup(",
        "TrayIconBuilder::new()",
        "show_menu_on_left_click(false)",
        "#[tauri::command]",
        "fn engine_status",
        "tauri::generate_handler!",
        "tauri::generate_context!()",
        "RunEvent::Exit",
        "TcpStream::connect_timeout",
        "Command::new",
        ".spawn()",
        "taskkill",
        "child.kill()",
        "Mutex<Option<Child>>",
    ]
    for token in tokens:
        check(f"Rust 源码含 {token}", token in rust)
    diff = rust.count("{") - rust.count("}")
    check("Rust 源码花括号配对", diff == 0, f"差值 {diff}")
    check("Rust 源码含中文注释", len(re.findall(r"[\u4e00-\u9fff]", rust)) > 20)
except Exception as exc:  # noqa: BLE001
    check("Rust 源码结构校验", False, str(exc))


# ---------------------------------------------------------------- 9. Python 语法
for rel in ("engine.spec", "engine_entry.py", "scripts/validate_desktop.py"):
    try:
        compile(read_text(rel), rel, "exec")
        check(f"Python 语法（compile）：{rel}", True)
    except SyntaxError as exc:
        check(f"Python 语法（compile）：{rel}", False, str(exc))

try:
    spec_src = read_text("engine.spec")
    for token in ("collect_submodules(\"engine\")", "hiddenimports", "datas", "COLLECT", "console=False"):
        check(f"engine.spec 含 {token}", token in spec_src)
except Exception as exc:  # noqa: BLE001
    check("engine.spec 内容", False, str(exc))


# ---------------------------------------------------------------- 10. PowerShell / bat
for rel in ("scripts/start_app.ps1", "scripts/build_desktop.ps1"):
    raw = (ROOT / rel).read_bytes()
    check(f"{rel} 为 UTF-8 BOM（PS 5.1 中文不乱码）", raw.startswith(b"\xef\xbb\xbf"))
    text = raw.decode("utf-8-sig")
    check(f"{rel} 含中文提示", len(re.findall(r"[\u4e00-\u9fff]", text)) > 20)

try:
    start = read_text("scripts/start_app.ps1")
    for token in ("Start-Process", "/api/health", "5173", "msedge.exe", "--app=",
                  "WindowStyle Hidden", "ReadKey", "taskkill", "engine.log"):
        check(f"start_app.ps1 含 {token}", token in start)
except Exception as exc:  # noqa: BLE001
    check("start_app.ps1 内容", False, str(exc))

try:
    build_ps = read_text("scripts/build_desktop.ps1")
    for token in ("rustup.rs", "PyInstaller", "npm.cmd run build", "npx.cmd tauri build",
                  "resources/engine", "bundle"):
        check(f"build_desktop.ps1 含 {token}", token in build_ps)
except Exception as exc:  # noqa: BLE001
    check("build_desktop.ps1 内容", False, str(exc))

try:
    bat = read_text("启动桌面版.bat")
    check("启动桌面版.bat 调用 start_app.ps1",
          "powershell" in bat and "start_app.ps1" in bat and "ExecutionPolicy Bypass" in bat)
except Exception as exc:  # noqa: BLE001
    check("启动桌面版.bat 内容", False, str(exc))


# ---------------------------------------------------------------- 汇总
print("=" * 72)
print(" SparrowWork 桌面化交付物 —— 静态校验结果")
print("=" * 72)
for name, ok, detail in results:
    flag = "通过" if ok else "失败"
    line = f"[{flag}] {name}"
    if detail:
        line += f"  —— {detail}"
    print(line)
print("-" * 72)
failed = [r for r in results if not r[1]]
print(f"共 {len(results)} 项：通过 {len(results) - len(failed)} 项，失败 {len(failed)} 项。")
if failed:
    print("失败明细：")
    for name, _, detail in failed:
        print(f"  - {name}：{detail}")
    print("注意：本次校验不包含 cargo / tauri / PyInstaller 编译。")
    sys.exit(1)
print("全部静态校验通过。")
print("注意：本机未安装 Rust / PyInstaller，未执行任何编译或 npm/pip install。")
sys.exit(0)
