# scripts/ 桌面化脚本说明

本目录提供两套东西：**现在就能用的降级启动**，以及**装好 Rust 后的一键完整构建**。
全部脚本面向 Windows，注释与提示均为简体中文。

---

## 一、当前阶段：双击启动（降级方案，无需 Rust）

本机没有 Rust / cargo，也没有 PyInstaller，因此**暂时打不出真正的安装包**。
但现在就可以获得接近桌面的体验：

1. 双击项目根目录的 **`启动桌面版.bat`**；
2. 它调用 `scripts/start_app.ps1`，依次完成：
   - 检查 `.venv/Scripts/python.exe` 是否存在；
   - 若 8765 端口没人监听，就用隐藏窗口后台启动 Python 引擎
     （`.venv/Scripts/python.exe -m uvicorn engine.main:app --host 127.0.0.1 --port 8765`），
     日志写到 `data/logs/engine.log` 与 `data/logs/engine.err.log`；
   - 轮询 `http://127.0.0.1:8765/api/health` 最多 30 秒，失败给中文错误并退出；
   - 若 5173 端口没人监听，就在 `ui/` 目录后台启动 `npm run dev`，日志 `data/logs/vite.log`；
   - 用 **Edge 应用模式**打开独立窗口
     `msedge.exe --app=http://127.0.0.1:5173 --window-size=1440,900`；
     找不到 Edge 时回退到系统默认浏览器打开该地址；
   - 屏幕打印中文状态，提示「关闭窗口后按任意键停止引擎」；
   - 按任意键后，用 `taskkill /PID <pid> /T /F` 清理**本脚本自己启动**的进程。
     原本就在监听 8765 / 5173 的服务不会被误杀。

前置条件只有两个：`.venv` 已按 `engine/requirements.txt` 装好依赖、`ui/node_modules` 已存在
（本项目两者都已具备）。**完全不需要 Rust、不需要联网、不需要管理员权限。**

> 说明：`start_app.ps1` 与 `build_desktop.ps1` 保存为 **UTF-8 with BOM**，
> 这是为了让 Windows PowerShell 5.1 正确显示中文；请勿用编辑器改回无 BOM。

---

## 二、装好 Rust 后：打出真正的安装包

1. 安装 Rust：访问 **https://rustup.rs** 下载 `rustup-init.exe`，安装 stable 工具链；
   Windows 还需要「Microsoft C++ 生成工具」（Visual Studio Build Tools，勾选 C++ 工作负载）。
   建议用较新的 stable（tauri-plugin-shell 2.x 新版本要求 Rust ≥ 1.90）。
2. 安装 PyInstaller（在已有虚拟环境里）：
   ```bash
   .venv/Scripts/python.exe -m pip install pyinstaller
   ```
3. 安装前端新增的 Tauri CLI 依赖（本次只改了 `ui/package.json`，尚未安装）：
   ```bash
   cd ui
   npm install
   ```
4. 运行完整构建脚本（会自动按顺序编排全部步骤）：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_desktop.ps1
   ```
   脚本顺序：检查 cargo/rustc → 检查 PyInstaller → `cd ui; npm run build`
   → `pyinstaller engine.spec` → 复制 `dist/engine/*` 到 `src-tauri/resources/engine/`
   → `cd ui; npx tauri build` → 打印安装包路径。每一步失败都有中文提示。

5. 产物位置：`src-tauri/target/release/bundle/`
   - NSIS：`bundle/nsis/*.exe`
   - WiX / MSI：`bundle/msi/*.msi`

也可以手工分步执行（便于排查）：

```powershell
cd ui
npm run build
cd ..
.venv\Scripts\python.exe -m PyInstaller engine.spec --noconfirm --distpath dist --workpath build\pyinstaller
# 复制 dist\engine\* 到 src-tauri\resources\engine\
cd ui
npx tauri build
```

> 若 Tauri CLI 提示找不到 `tauri.conf.json`：请确认从 `ui/` 目录运行时，
> CLI 已向上定位到同级的 `src-tauri/`；必要时可在 `ui/` 下用
> `npx tauri build --config ..\src-tauri\tauri.conf.json` 显式指定配置。
> 若 CLI 版本较老、不接受 `build.beforeDevCommand` / `beforeBuildCommand` 的
> `{ "script": ..., "cwd": "../ui" }` 对象写法，可把这两个字段改成字符串
> `"npm run dev"` / `"npm run build"`（脚本已单独执行 `npm run build`，不影响构建结果）。

---

## 三、WebView2 说明

Tauri 在 Windows 上使用系统自带的 **WebView2 Runtime**（基于 Edge Chromium）渲染界面，
因此**不把浏览器内核打进安装包**，安装包体积很小。

- Windows 11 与较新的 Windows 10 已自带 WebView2 Runtime，通常无需额外安装；
- 若目标机器缺少，Tauri 默认 `webviewInstallMode` 会在安装时静默下载引导程序
  （需要联网一次）；
- 完全离线部署时，可预先安装「WebView2 Runtime 独立安装程序（Evergreen Standalone Installer）」，
  或把 `bundle.windows.webviewInstallMode` 改为 `embedBootstrapper` / `offlineInstaller` 并随包分发。
- 降级方案用 Edge 应用模式，同样依赖机器上有 Edge；找不到时自动回退默认浏览器。

---

## 四、静态校验

本机不允许编译，交付前只做静态校验：

```bash
.venv/Scripts/python.exe scripts/validate_desktop.py
```

它会检查 JSON / TOML 语法、文件齐全、`ui/package.json` 原有字段未丢失、
图标尺寸、Rust 源码基本结构、PowerShell BOM 与中文提示等，并打印逐项结果。
**它不会执行 cargo / tauri / npm / pip，也不会联网。**
