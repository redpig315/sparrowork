"""扫描件 OCR 降级（§3.4 / P3）：离线检测 + 明确失败提示，绝不静默丢内容。

优先级：Tesseract 二进制 → pytesseract 包 → PaddleOCR 包；都不可用时不猜测、
不假装成功，返回中文原因供上层在上传响应里提示用户。

@author SparrowWork Contributors
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .. import config


def ocr_status() -> dict:
    exe = shutil.which("tesseract")
    engine, reason = "tesseract", ""
    if not exe:
        try:
            import pytesseract  # noqa: F401
            exe = str(getattr(pytesseract.pytesseract, "tesseract_cmd", "") or "")
        except Exception:
            exe = ""
    if not exe:
        try:
            import paddleocr  # noqa: F401
            engine, exe = "paddleocr", "paddleocr"
        except Exception:
            pass
    if not exe:
        reason = ("未检测到 OCR 引擎（Tesseract / pytesseract / PaddleOCR 均未安装）。"
                  "扫描件 PDF 与图片将只登记不识别；安装 Tesseract 并配置中文语言包后可自动启用。")
    return {"available": bool(exe), "engine": engine if exe else None,
            "path": exe or None, "message": reason}


def ocr_image_bytes(png_bytes: bytes, lang: str = "chi_sim+eng") -> tuple[str, str]:
    """对 PNG 字节做 OCR，返回 (文本, 错误原因)。不可用/失败时文本为空且原因明确。"""
    st = ocr_status()
    if not st["available"]:
        return "", st["message"]
    if st["engine"] != "tesseract":
        return "", f"已检测到 {st['engine']}，但当前仅接通 Tesseract 执行路径，请改用 Tesseract。"
    tmpdir = Path(tempfile.mkdtemp(prefix="ocr_", dir=str(config.DOCS_DIR)))
    img = tmpdir / "page.png"
    try:
        img.write_bytes(png_bytes)
        last_err = ""
        for language in (lang, "eng"):  # 中文包缺失时降级英文
            try:
                p = subprocess.run(
                    [st["path"], str(img), "stdout", "-l", language, "--psm", "3"],
                    capture_output=True, text=True, timeout=60,
                    encoding="utf-8", errors="ignore",
                    **({"creationflags": 0x08000000} if os.name == "nt" else {}),  # CREATE_NO_WINDOW
                )
                if p.returncode == 0 and (p.stdout or "").strip():
                    return p.stdout.strip(), ""
                last_err = (p.stderr or "").strip()[:200] or f"退出码 {p.returncode}，无识别结果"
            except FileNotFoundError:
                last_err = "Tesseract 可执行文件不可用"
                break
            except subprocess.TimeoutExpired:
                last_err = "OCR 超时（60s）"
                break
        return "", f"OCR 未产出文本：{last_err}"
    finally:
        try:
            img.unlink(missing_ok=True)
            tmpdir.rmdir()
        except OSError:
            pass
