# SparrowWork —— 完整桌面安装包构建脚本
# 前置条件：Windows + Rust 工具链（rustup）+ PyInstaller + Node/npm（依赖已安装）
# 顺序：检查工具链 → 检查 PyInstaller → 构建前端 → 打包引擎 → 复制资源 → Tauri 构建
# 每一步失败都会给出中文提示并退出，不会留下半吊子产物。
# 编码：UTF-8 with BOM（Windows PowerShell 5.1 读取中文脚本需要 BOM）。

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$uiDir = Join-Path $root 'ui'
$pythonExe = Join-Path $root '.venv/Scripts/python.exe'
$engineDist = Join-Path $root 'dist/engine'
$tauriResources = Join-Path $root 'src-tauri/resources/engine'
$bundleDir = Join-Path $root 'src-tauri/target/release/bundle'

function Write-Step {
    param([string]$Message)
    Write-Host "`n>>> $Message" -ForegroundColor Cyan
}

function Stop-WithError {
    param([string]$Message)
    Write-Host "`n错误：$Message" -ForegroundColor Red
    exit 1
}

Write-Host '=============================================='
Write-Host ' SparrowWork —— 桌面安装包完整构建'
Write-Host '=============================================='

# 1) Rust 工具链
Write-Step '1/6 检查 Rust 工具链（cargo / rustc）'
$cargo = Get-Command cargo -ErrorAction SilentlyContinue
$rustc = Get-Command rustc -ErrorAction SilentlyContinue
if (-not $cargo -or -not $rustc) {
    Write-Host '未检测到 cargo / rustc，Tauri 2 桌面壳必须依赖 Rust 工具链。' -ForegroundColor Yellow
    Write-Host '安装步骤：' -ForegroundColor Yellow
    Write-Host '  1) 访问 https://rustup.rs 下载 rustup-init.exe，安装 stable 工具链；' -ForegroundColor Yellow
    Write-Host '  2) Windows 另需安装「Microsoft C++ 生成工具」（Visual Studio Build Tools，勾选 C++ 工作负载）；' -ForegroundColor Yellow
    Write-Host '  3) 重新打开终端，确认 cargo --version 与 rustc --version 正常；' -ForegroundColor Yellow
    Write-Host '  4) 再重新运行本脚本。' -ForegroundColor Yellow
    Write-Host '（如果只是想先体验应用，可直接双击根目录「启动桌面版.bat」，无需 Rust。）' -ForegroundColor Yellow
    Stop-WithError '缺少 Rust 工具链，已中止构建。'
}
& cargo --version
& rustc --version

# 2) PyInstaller
Write-Step '2/6 检查 PyInstaller'
if (-not (Test-Path $pythonExe)) {
    Stop-WithError "未找到虚拟环境：$pythonExe"
}
& $pythonExe -c 'import PyInstaller' 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host '未检测到 PyInstaller，请在虚拟环境中执行：' -ForegroundColor Yellow
    Write-Host "  $pythonExe -m pip install pyinstaller" -ForegroundColor Yellow
    Stop-WithError '缺少 PyInstaller，已中止构建。'
}
Write-Host '  PyInstaller 已就绪。'

# 3) 构建前端
Write-Step '3/6 构建前端（cd ui; npm run build => ui/dist）'
Push-Location $uiDir
& npm.cmd run build
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) {
    Write-Host '若报「找不到模块」，请先在 ui 目录执行 npm install（含新增的 @tauri-apps/cli）。' -ForegroundColor Yellow
    Stop-WithError "前端构建失败（退出码 $code）。"
}

# 4) 打包 Python 引擎
Write-Step '4/6 打包 Python 引擎（engine.spec => dist/engine/）'
Push-Location $root
& $pythonExe -m PyInstaller engine.spec --noconfirm --distpath dist --workpath build/pyinstaller
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) {
    Write-Host '排查建议：把 engine.spec 中 console 改为 True 后重试，可看到 uvicorn 的报错输出。' -ForegroundColor Yellow
    Stop-WithError "PyInstaller 打包失败（退出码 $code）。"
}
if (-not (Test-Path (Join-Path $engineDist 'engine.exe'))) {
    Stop-WithError "未在 $engineDist 找到 engine.exe，请检查 PyInstaller 输出。"
}

# 5) 复制引擎产物到 Tauri 资源目录（tauri.conf.json 的 bundle.resources 指向这里）
Write-Step '5/6 复制引擎产物到 src-tauri/resources/engine/'
if (Test-Path $tauriResources) {
    Remove-Item -Path $tauriResources -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $tauriResources | Out-Null
Copy-Item -Path (Join-Path $engineDist '*') -Destination $tauriResources -Recurse -Force
Write-Host "  资源目录：$tauriResources"

# 6) Tauri 构建
Write-Step '6/6 构建 Tauri 安装包（cd ui; npx tauri build）'
if (-not (Test-Path (Join-Path $root 'src-tauri/tauri.conf.json'))) {
    Stop-WithError '未找到 src-tauri/tauri.conf.json。'
}
Push-Location $uiDir
& npx.cmd tauri build
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) {
    Write-Host '常见原因：WebView2 / C++ 生成工具缺失，或 ui/node_modules 缺少 @tauri-apps/cli。' -ForegroundColor Yellow
    Write-Host '若提示找不到 tauri.conf.json，请确认 Tauri CLI 已从 ui 目录向上定位到 src-tauri。' -ForegroundColor Yellow
    Stop-WithError "Tauri 构建失败（退出码 $code）。"
}

Write-Host "`n==============================================" -ForegroundColor Green
Write-Host ' 构建完成！安装包输出目录：' -ForegroundColor Green
Write-Host " $bundleDir" -ForegroundColor Green
if (Test-Path $bundleDir) {
    Get-ChildItem -Path $bundleDir -Recurse -File -Include *.msi, *.exe -ErrorAction SilentlyContinue |
        ForEach-Object { Write-Host "  - $($_.FullName)" -ForegroundColor Green }
}
Write-Host ' NSIS 安装包：bundle/nsis/*.exe；WiX 安装包：bundle/msi/*.msi' -ForegroundColor Green
Write-Host '==============================================' -ForegroundColor Green
