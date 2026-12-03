@echo off
REM SparrowWork —— 一键启动（降级方案，无需 Rust）
REM 本文件只保留 ASCII 命令，中文提示全部由 PowerShell 脚本输出，避免 cmd 代码页乱码。
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_app.ps1"
