# SparrowWork —— 免管理员「GNU 路线」完整构建脚本
# 适用场景：Windows 上没有 VS Build Tools（MSVC link.exe），无法静默安装（需 UAC）。
# 原理：
#   1) 使用 Rust 的 GNU host 工具链，让 build scripts / proc-macro 也用 gcc 链接；
#   2) 用 winlibs MinGW-w64 提供 gcc / dlltool；
#   3) 把 cargo 的 target 目录放到纯 ASCII 路径，绕开 dlltool 无法处理中文路径的问题；
#   4) 从【项目根目录】运行 Tauri CLI（CLI 只在子目录里找 tauri.conf.json）；
#   5) 同时出 NSIS 与 MSI；MSI 依赖 tauri.conf.json 中
#      bundle.windows.wix.language = "zh-CN"（否则 WiX 1252 代码页不支持中文产品名）。
# 前置：Rust(rustup) + GNU host 工具链 + .build-tools/mingw64 + PyInstaller + npm 依赖。
# 编码：UTF-8 with BOM（Windows PowerShell 5.1 读取中文脚本需要 BOM）。

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$uiDir = Join-Path $root 'ui'
$pythonExe = Join-Path $root '.venv/Scripts/python.exe'
$engineDist = Join-Path $root 'dist/engine'
$tauriResources = Join-Path $root 'src-tauri/resources/engine'
$mingwBin = Join-Path $root '.build-tools/mingw64/bin'
$cargoBin = Join-Path $env:USERPROFILE '.cargo/bin'
$gnuTarget = 'x86_64-pc-windows-gnu'
# target 目录必须全 ASCII：项目父目录（如 D:\code）通常是 ASCII，拼一个 sma-target
$asciiTarget = Join-Path (Split-Path -Parent $root) 'sma-target'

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
Write-Host ' SparrowWork —— 桌面安装包构建（GNU / 免管理员）'
Write-Host '=============================================='

# 1) Rust GNU host 工具链 + MinGW-w64
Write-Step '1/6 检查 Rust GNU 工具链与 MinGW-w64'
if (-not (Test-Path (Join-Path $mingwBin 'gcc.exe'))) {
    Write-Host '缺少 MinGW-w64。请下载 winlibs x86_64 UCRT 版，解压到 .build-tools/mingw64' -ForegroundColor Yellow
    Stop-WithError "未找到 $mingwBin\gcc.exe"
}
$env:PATH = "$cargoBin;$mingwBin;$env:PATH"
$env:RUSTUP_TOOLCHAIN = "stable-$gnuTarget"
$env:CARGO_TARGET_DIR = $asciiTarget
& rustc --version
& rustc -vV | Select-String 'host'
& gcc --version | Select-Object -First 1
Write-Host "  cargo target 目录（纯 ASCII）：$asciiTarget"

# 2) 版本号单源化：从 tauri.conf.json 读版本写入 engine/_version.py，
#    引擎 /api/config 的 engine_version 由此自动同步，杜绝壳/引擎版本漂移。
Write-Step '2/6 同步引擎版本号（tauri.conf.json -> engine/_version.py）'
if (-not (Test-Path $pythonExe)) { Stop-WithError "未找到虚拟环境：$pythonExe" }
& $pythonExe -c 'import PyInstaller' 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Stop-WithError "缺少 PyInstaller，请先执行：$pythonExe -m pip install pyinstaller"
}
$verConf = Join-Path $root 'src-tauri/tauri.conf.json'
$verObj = Get-Content -LiteralPath $verConf -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $verObj.version) { Stop-WithError '无法从 tauri.conf.json 读取 version' }
Set-Content -LiteralPath (Join-Path $root 'engine/_version.py') `
    -Value ('ENGINE_VERSION = ' + '"' + $verObj.version + '"' + "`n") -Encoding ascii
Write-Host "  引擎版本号已同步：$($verObj.version)"
Write-Host '  PyInstaller 已就绪。'

# 3) 前端
Write-Step '3/6 构建前端（npm run build => ui/dist）'
Push-Location $uiDir
& npm.cmd run build
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) { Stop-WithError "前端构建失败（退出码 $code）" }

# 4) Python 引擎
Write-Step '4/6 PyInstaller 打包引擎（engine.spec => dist/engine）'
Push-Location $root
& $pythonExe -m PyInstaller engine.spec --noconfirm --distpath dist --workpath build/pyinstaller
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) { Stop-WithError "PyInstaller 打包失败（退出码 $code）" }
if (-not (Test-Path (Join-Path $engineDist 'engine.exe'))) {
    Stop-WithError "未找到 $engineDist\engine.exe"
}

# 5) 复制引擎资源（必须整目录递归，_internal 里有全部 Python 运行时依赖）
Write-Step '5/6 复制引擎产物到 src-tauri/resources/engine/'
if (Test-Path $tauriResources) { Remove-Item -Path $tauriResources -Recurse -Force }
New-Item -ItemType Directory -Force -Path $tauriResources | Out-Null
Copy-Item -Path (Join-Path $engineDist '*') -Destination $tauriResources -Recurse -Force
Write-Host "  资源目录：$tauriResources"
# 预置模型档案：随包带上项目 data/config.json，安装后开箱即有模型配置（含 API Key，仅本机使用）
$projConfig = Join-Path $root 'data/config.json'
if (Test-Path $projConfig) {
    New-Item -ItemType Directory -Force -Path (Join-Path $tauriResources 'data') | Out-Null
    Copy-Item -Path $projConfig -Destination (Join-Path $tauriResources 'data/config.json') -Force
    Write-Host '  已预置模型配置 data/config.json'
}

# 6) Tauri 构建（注意：从项目根运行，CLI 会在子目录里定位 src-tauri/tauri.conf.json）
Write-Step '6/6 构建 NSIS + MSI 安装包（tauri build --target x86_64-pc-windows-gnu --bundles nsis,msi）'
Push-Location $root
& "$uiDir\node_modules\.bin\tauri.cmd" build --target $gnuTarget --bundles nsis,msi
$code = $LASTEXITCODE
Pop-Location
if ($code -ne 0) { Stop-WithError "Tauri 构建失败（退出码 $code）" }

$bundleDir = Join-Path $asciiTarget "$gnuTarget\release\bundle"
$dest = Join-Path $root 'dist'
# 只保留当前版本：从 tauri.conf.json 读版本号，仅复制本版本安装包，
# 并清掉 dist 里历史版本（含旧productName「小模型 Agent」），dist 不堆所有版本。
$confPath = Join-Path $root 'src-tauri/tauri.conf.json'
$conf = Get-Content -LiteralPath $confPath -Raw -Encoding UTF8 | ConvertFrom-Json
$version = $conf.version
if (-not $version) { Stop-WithError '无法从 tauri.conf.json 读取 version' }

# 版本单源化（A-12）：Cargo.toml 的包版本同步 tauri.conf.json（壳 app_version / 关于页来源）
$cargoPath = Join-Path $root 'src-tauri/Cargo.toml'
$cargo = Get-Content -LiteralPath $cargoPath -Raw -Encoding UTF8
$patched = [regex]::Replace($cargo, '(?m)^version\s*=\s*"[^"]*"', ('version = "' + $version + '"'))
if ($patched -ne $cargo) {
    Set-Content -LiteralPath $cargoPath -Value $patched -Encoding UTF8 -NoNewline
    Write-Host "Cargo.toml 版本已同步为 $version"
}
# 先清理 dist 中的历史版本安装包（只动安装包文件，不碰 engine/ 等目录）
Get-ChildItem -LiteralPath $dest -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -in '.exe', '.msi' -and $_.Name -notlike "*_$version*" } |
    ForEach-Object {
        Remove-Item -LiteralPath $_.FullName -Force
        Write-Host "已清理历史版本：$($_.Name)"
    }
Get-ChildItem -Path $bundleDir -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -in '.exe', '.msi' -and $_.Name -like "*_$version*" } |
    ForEach-Object {
        Copy-Item -Path $_.FullName -Destination $dest -Force
        Write-Host "`n安装包：$($_.FullName)" -ForegroundColor Green
        Write-Host "已复制到：$dest\$($_.Name)" -ForegroundColor Green
    }
Write-Host "`n当前版本 $version 安装包已就绪（dist 仅保留最新版）" -ForegroundColor Green
Write-Host '==============================================' -ForegroundColor Green
