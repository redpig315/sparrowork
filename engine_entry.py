# -*- coding: utf-8 -*-
"""PyInstaller 引擎入口：启动本地 FastAPI 服务。

开发时通常直接用（无需本文件）：
    .venv/Scripts/python.exe -m uvicorn engine.main:app --host 127.0.0.1 --port 8765

打包后由 engine.spec 作为 Analysis 入口，随包可执行文件支持参数：
    dist/engine/engine.exe --host 127.0.0.1 --port 8765
"""
from __future__ import annotations

import argparse
import os
import sys


def _ensure_std_streams() -> None:
    """engine.spec 用 console=False 打包时 sys.stdout/stderr 为 None，uvicorn 日志会报错，这里兜底。"""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="启动SparrowWork 本地引擎")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765")
    args = parser.parse_args()

    _ensure_std_streams()

    import uvicorn
    from engine.main import app

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
