# SparrowWork —— 一键启动（降级方案，无需 Rust）
# 由根目录「启动桌面版.bat」调用，也可直接运行本脚本。
# 流程：检查虚拟环境 → 后台起引擎 → 后台起 Vite → Edge 应用窗口
#       → 等待按键 → 只清理本脚本自己启动的进程。
# 编码：UTF-8 with BOM（Windows PowerShell 5.1 读取中文脚本需要 BOM）。

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $root '.venv/Scripts/python.exe'
$uiDir = Join-Path $root 'ui'
$logDir = Join-Path $root 'data/logs'
$engineLog = Join-Path $logDir 'engine.log'
$engineErrLog = Join-Path $logDir 'engine.err.log'
$viteLog = Join-Path $logDir 'vite.log'

# 只记录「本脚本启动」的进程；端口原本就在监听的服务一律不动
$startedEngine = $null
$startedVite = $null

function Write-Step {
    param([string]$Message)
    Write-Host "[启动] $Message" -ForegroundColor Cyan
}

function Test-PortListening {
    param([int]$Port)
    # 用 .NET TcpClient 探测，不依赖 Get-NetTCPConnection（部分系统无此 cmdlet）
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        $task = $client.ConnectAsync('127.0.0.1', $Port)
        if ($task.Wait(300) -and $client.Connected) { return $true }
    } catch {
        return $false
    } finally {
        $client.Close()
    }
    return $false
}

function Wait-Health {
    param([string]$Url, [int]$Seconds)
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-RestMethod -Uri $Url -TimeoutSec 2 -ErrorAction Stop
            if ($resp.status -eq 'ok') { return $true }
        } catch {
            # 引擎尚未就绪，继续轮询
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Stop-OwnProcess {
    param($Proc)
    if ($null -eq $Proc) { return }
    if ($Proc.HasExited) { return }
    # /T 连带结束子进程树（Vite 的 cmd.exe 会派生 node 进程）
    & taskkill.exe /PID $Proc.Id /T /F 2>&1 | Out-Null
}

Write-Host '=============================================='
Write-Host ' SparrowWork —— 桌面版（降级启动，无需 Rust）'
Write-Host '=============================================='

# 1) 检查虚拟环境
if (-not (Test-Path $pythonExe)) {
    Write-Host "错误：未找到 Python 虚拟环境：$pythonExe" -ForegroundColor Red
    Write-Host '请先在项目根目录创建 .venv 并安装 engine/requirements.txt。' -ForegroundColor Yellow
    Read-Host '按回车键退出'
    exit 1
}
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# 2) 引擎：8765 未监听才启动，并轮询 /api/health 最多 30 秒
if (Test-PortListening -Port 8765) {
    Write-Step '8765 端口已有服务在运行，直接复用（本脚本不负责停止它）。'
} else {
    Write-Step '正在后台启动本地引擎…'
    $env:PYTHONPATH = $root
    $engineArgs = @('-m', 'uvicorn', 'engine.main:app', '--host', '127.0.0.1', '--port', '8765')
    try {
        $startedEngine = Start-Process -FilePath $pythonExe -ArgumentList $engineArgs `
            -WorkingDirectory $root -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $engineLog -RedirectStandardError $engineErrLog
    } catch {
        Write-Host "错误：引擎进程启动失败：$_" -ForegroundColor Red
        Read-Host '按回车键退出'
        exit 1
    }
}

if (-not (Wait-Health -Url 'http://127.0.0.1:8765/api/health' -Seconds 30)) {
    Write-Host '错误：引擎在 30 秒内未通过 /api/health 健康检查。' -ForegroundColor Red
    Write-Host "请查看日志：$engineLog 与 $engineErrLog" -ForegroundColor Yellow
    Stop-OwnProcess -Proc $startedEngine
    Read-Host '按回车键退出'
    exit 1
}
Write-Step '引擎已就绪：http://127.0.0.1:8765/api/health'

# 3) 前端：5173 未监听才在 ui 目录启动 npm run dev
if (Test-PortListening -Port 5173) {
    Write-Step '5173 端口已有前端服务，直接复用。'
} else {
    Write-Step '正在后台启动 Vite 前端（npm run dev）…'
    try {
        $startedVite = Start-Process -FilePath 'cmd.exe' `
            -ArgumentList '/c', "npm run dev > `"$viteLog`" 2>&1" `
            -WorkingDirectory $uiDir -WindowStyle Hidden -PassThru
    } catch {
        Write-Host "错误：前端启动失败：$_" -ForegroundColor Red
        Stop-OwnProcess -Proc $startedEngine
        Read-Host '按回车键退出'
        exit 1
    }
    $deadline = (Get-Date).AddSeconds(30)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        if (Test-PortListening -Port 5173) { $ready = $true; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) {
        Write-Host '错误：前端在 30 秒内未监听 5173 端口。' -ForegroundColor Red
        Write-Host "请查看日志：$viteLog（常见原因：ui/node_modules 缺失，需先 npm install）" -ForegroundColor Yellow
        Stop-OwnProcess -Proc $startedEngine
        Stop-OwnProcess -Proc $startedVite
        Read-Host '按回车键退出'
        exit 1
    }
}
Write-Step '前端已就绪：http://127.0.0.1:5173'

# 4) 用 Edge 应用模式打开独立窗口；找不到 Edge 时回退默认浏览器
$edgeCandidates = @(
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
    "${env:LOCALAPPDATA}\Microsoft\Edge\Application\msedge.exe"
)
$edge = $edgeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($edge) {
    Write-Step '正在以 Edge 应用模式打开独立窗口…'
    Start-Process -FilePath $edge -ArgumentList '--app=http://127.0.0.1:5173', '--window-size=1440,900' | Out-Null
} else {
    Write-Step '未找到 Edge，改用系统默认浏览器打开。'
    Start-Process 'http://127.0.0.1:5173' | Out-Null
}

Write-Host ''
Write-Host '----------------------------------------------'
Write-Host ' 已启动完成。' -ForegroundColor Green
Write-Host ' 前端：http://127.0.0.1:5173'
Write-Host ' 引擎：http://127.0.0.1:8765/api/health'
Write-Host " 日志：$logDir"
Write-Host ' 关闭浏览器窗口后，回到本窗口按任意键停止引擎并退出。'
Write-Host '----------------------------------------------'

# 5) 等待用户按键，然后只清理自己启动的进程
try {
    $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
} catch {
    Read-Host '按回车键停止服务并退出' | Out-Null
}

Write-Step '正在停止本次启动的服务…'
Stop-OwnProcess -Proc $startedVite
Stop-OwnProcess -Proc $startedEngine
Write-Step '已清理完成，再见。'
