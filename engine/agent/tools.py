"""基础工具集：文件系统 + 搜索 + Shell + 文档工具（跨平台自适应）。

权限模型：每个工具有 risk 等级，权限预设决定是否自动放行。
Shell：先检测操作系统，再选对应解释器；Windows 默认 PowerShell 并翻译常见 Unix 命令，
避免小模型习惯性生成 `ls d:\\` 在 Windows 上报错。
"""
from __future__ import annotations

import asyncio
import glob
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from .. import config
from ..docs.ir import DocumentIR
from ..permission import is_dangerous

# Windows 下父进程（打包后的 engine.exe）没有控制台时，子进程会新建一个
# 可见的 CMD 窗口；统一加 CREATE_NO_WINDOW 抑制闪窗。非 Windows 平台为空参。
if os.name == "nt":
    _SUBPROCESS_FLAGS: dict = {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
else:
    _SUBPROCESS_FLAGS = {}


class ToolResult:
    def __init__(self, content: str, ok: bool = True, meta: dict | None = None,
                 code: str = ""):
        self.content = content
        self.ok = ok
        self.meta = meta or {}
        self.code = "ok" if ok else (code or "tool_error")

    def to_dict(self) -> dict:
        return {"content": self.content, "ok": self.ok, "meta": self.meta,
                "code": self.code}


def _atomic_write_text(path: Path, content: str) -> None:
    """同目录临时文件 + os.replace，避免进程中断留下半写入文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def validate_tool_args(name: str, args: Any, schema: dict | None = None) -> str | None:
    """校验工具参数中使用的 JSON Schema 子集，返回可读错误或 None。"""
    spec = schema or (TOOL_DEFS.get(name) or {}).get("parameters")
    if not spec:
        return None
    if not isinstance(args, dict):
        return "参数必须是 JSON 对象"
    expected = spec.get("type")
    if expected and expected != "object":
        return f"参数类型应为 {expected}"
    required = spec.get("required") or []
    for key in required:
        if key not in args:
            return f"缺少必填参数：{key}"
    properties = spec.get("properties") or {}
    if spec.get("additionalProperties") is False:
        extra = sorted(set(args) - set(properties))
        if extra:
            return f"不支持的参数：{', '.join(extra)}"

    def check(value: Any, rule: dict, label: str) -> str | None:
        typ = rule.get("type")
        valid = {
            "object": isinstance(value, dict),
            "array": isinstance(value, list),
            "string": isinstance(value, str),
            "integer": isinstance(value, int) and not isinstance(value, bool),
            "number": isinstance(value, (int, float)) and not isinstance(value, bool),
            "boolean": isinstance(value, bool),
            "null": value is None,
        }
        if typ in valid and not valid[typ]:
            return f"参数 {label} 类型应为 {typ}"
        if "enum" in rule and value not in rule["enum"]:
            return f"参数 {label} 必须是 {rule['enum']} 之一"
        if isinstance(value, dict):
            nested = rule.get("properties") or {}
            for key in rule.get("required") or []:
                if key not in value:
                    return f"参数 {label} 缺少必填字段：{key}"
            if rule.get("additionalProperties") is False:
                extra = sorted(set(value) - set(nested))
                if extra:
                    return f"参数 {label} 含不支持的字段：{', '.join(extra)}"
            for key, item in value.items():
                if key in nested:
                    error = check(item, nested[key], f"{label}.{key}")
                    if error:
                        return error
        if isinstance(value, list) and isinstance(rule.get("items"), dict):
            for index, item in enumerate(value):
                error = check(item, rule["items"], f"{label}[{index}]")
                if error:
                    return error
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in rule and value < rule["minimum"]:
                return f"参数 {label} 不能小于 {rule['minimum']}"
            if "maximum" in rule and value > rule["maximum"]:
                return f"参数 {label} 不能大于 {rule['maximum']}"
        return None

    for key, value in args.items():
        if key in properties:
            error = check(value, properties[key], key)
            if error:
                return error
    return None


# 工具定义：name -> {description, parameters, risk, handler}
TOOL_DEFS: dict[str, dict[str, Any]] = {}


def register(name: str, description: str, params: dict, risk: str):
    def deco(fn: Callable):
        TOOL_DEFS[name] = {
            "name": name,
            "description": description,
            "parameters": params,
            "risk": risk,
            "handler": fn,
        }
        return fn
    return deco


# ---------- 系统 / Shell 环境 ----------
def system_info() -> dict[str, str]:
    """返回当前运行环境，供系统提示与工具使用。"""
    return {
        "os": platform.system(),            # Windows / Linux / Darwin
        "os_version": platform.version(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "shell": config.get_shell(),
        "workspace": str(config.get_workspace_dir()),
    }


# Unix 命令 -> PowerShell 等价命令（小模型常生成 Unix 命令，需自动翻译）。
# 参数复杂的命令（rm -rf / cp -r / head / tail / grep / find / sed / export / curl / wget / which / mv）
# 由 _translate_one 做参数级翻译，此处只保留无参数歧义的兜底映射。
_UNIX_TO_PS: dict[str, str] = {
    "ls": "Get-ChildItem", "dir": "Get-ChildItem", "ll": "Get-ChildItem -Force",
    "cat": "Get-Content", "type": "Get-Content", "pwd": "Get-Location",
    "touch": "New-Item -ItemType File -Force",
    "echo": "Write-Output", "ps": "Get-Process", "kill": "Stop-Process",
    "clear": "Clear-Host", "env": "Get-ChildItem Env:",
}

# 危险命令黑名单（P0 简化版，P2 做完整沙箱）
_BLOCKED = ["rm -rf /", "format ", "mkfs", ":(){ :|:& };:", "del /f /s /q c:\\",
            "remove-item -recurse -force c:\\", "shutdown /s"]


def _strip_flags(rest: str) -> tuple[str, str]:
    """拆掉命令开头连续的短参数（如 -rf -p），返回 (参数串, 余下内容)。"""
    m = re.match(r"^((?:-\w+\s+)*)(.*)$", rest.strip(), re.S)
    return (m.group(1).strip(), m.group(2).strip()) if m else ("", rest.strip())


def _translate_one(key: str, rest: str) -> str | None:
    """参数级 Unix->PowerShell 翻译。返回完整翻译命令；无法处理返回 None 走兜底表。"""
    r = rest.strip()
    if key == "rm":
        flags, targets = _strip_flags(r)
        ps = ("Remove-Item " + targets) if targets else "Remove-Item"
        if re.search(r"r|R", flags):
            ps += " -Recurse"
        if "f" in flags:
            ps += " -Force"
        return ps
    if key == "cp":
        flags, targets = _strip_flags(r)
        ps = ("Copy-Item " + targets) if targets else "Copy-Item"
        if re.search(r"[rR]", flags):
            ps += " -Recurse"
        return ps
    if key == "mv":
        return ("Move-Item " + r) if r else "Move-Item"
    if key == "mkdir":
        _, targets = _strip_flags(r)  # -p 语义由 -Force 覆盖
        return ("New-Item -ItemType Directory -Force " + targets) if targets \
            else "New-Item -ItemType Directory -Force"
    if key in ("head", "tail"):
        # head [-n N|-N] file → Get-Content file -TotalCount N / Get-Content file -Tail N
        n = "10"
        m = re.match(r"^(?:-n\s+(\d+)|-(\d+))\s*(.*)$", r, re.S)
        if m:
            n = m.group(1) or m.group(2) or "10"
            r = m.group(3).strip()
        if not r:
            return f"Select-Object -First {n}" if key == "head" else f"Select-Object -Last {n}"
        return (f"Get-Content {r} -TotalCount {n}" if key == "head"
                else f"Get-Content {r} -Tail {n}")
    if key == "grep":
        # grep [-v] PATTERN FILES → Select-String [-NotMatch] PATTERN FILES
        flags, targets = _strip_flags(r)
        inv = "-NotMatch " if "v" in flags else ""
        return ("Select-String " + inv + targets) if targets else "Select-String"
    if key == "find":
        # find [path] -name "*.log" → Get-ChildItem [path] -Recurse -Filter *.log
        name = ""
        rr = r
        m = re.search(r"-name\s+(?:'([^']*)'|\"([^\"]*)\"|(\S+))", rr)
        if m:
            name = m.group(1) or m.group(2) or m.group(3) or ""
            rr = (rr[:m.start()] + rr[m.end():]).strip()
        rr = rr.strip(". ").strip()
        ps = ("Get-ChildItem " + rr + " -Recurse") if rr else "Get-ChildItem -Recurse"
        if name:
            ps += f" -Filter {name}"
        return ps
    if key == "sed":
        # sed [-i] 's/old/new/[g]' file → (Get-Content file) -replace 'old','new' | Set-Content file
        m = re.match(
            r"^(?:-\w+\s+)*['\"]s([/#])((?:(?!\1).)*)\1((?:(?!\1).)*)\1([gi]*)['\"]\s*(.*)$",
            r)
        if m:
            old, new, filepart = m.group(2), m.group(3), m.group(5).strip()
            esc = lambda s: s.replace("'", "''")
            if filepart:
                return (f"(Get-Content {filepart}) -replace '{esc(old)}', '{esc(new)}'"
                        f" | Set-Content {filepart}")
            return f"$_ -replace '{esc(old)}', '{esc(new)}'"
        return None  # 复杂 sed 表达式不翻译，交由模型自行写 PowerShell
    if key == "export":
        # export VAR=value → $env:VAR = "value"
        m = re.match(r"^(\w+)=(.*)$", r)
        if m:
            return f'$env:{m.group(1)} = "{m.group(2).strip().strip(chr(39)).strip(chr(34))}"'
        return None
    if key == "curl":
        # PowerShell 里裸 curl 是 Invoke-WebRequest 别名；Windows 自带真 curl.exe
        return ("curl.exe " + r) if r else "curl.exe"
    if key == "wget":
        # Windows 无内置 wget，映射为 curl.exe -O（保留远程文件名下载）
        return ("curl.exe -O " + r) if r else "curl.exe"
    if key == "which":
        return ("Get-Command " + r) if r else "Get-Command"
    return None


def _translate_to_powershell(command: str) -> str:
    """把常见 Unix 命令翻译成 PowerShell 等价命令。

    覆盖三类：① 参数级翻译（rm -rf / cp -r / head / tail / grep / find / sed / export /
    curl / wget / mkdir -p 等）；② 无歧义首 token 兜底（ls/cat/pwd 等）；
    ③ 链式连接符：PowerShell 5.1 不支持 && / ||，转换为 `; if ($?) { … }` 结构。
    """
    cmd = command.strip()
    if not cmd:
        return cmd
    # 逐条简单命令翻译（按 | || && ; 切分，偶数位是命令、奇数位是连接符）
    parts = re.split(r"(\|\||&&|\||;)", cmd)
    for i in range(0, len(parts), 2):
        seg = parts[i]
        m = re.match(r"^(\s*)([A-Za-z_][\w\-.]*)(\s*)(.*)$", seg, re.S)
        if not m:
            continue
        lead, token, _gap, rest = m.groups()
        key = token.lower()
        translated = _translate_one(key, rest)
        if translated is None and key in _UNIX_TO_PS:
            # ls 的高频参数 -la/-l/-a → -Force
            if key in ("ls", "dir", "ll"):
                rest = re.sub(r"^\s*-(la|al|a|l)\b", " -Force", rest).lstrip()
            translated = _UNIX_TO_PS[key] + ((" " + rest) if rest else "")
        if translated is not None:
            parts[i] = lead + translated
    # 重组 && / ||（右结合）：cmd1 && cmd2 → cmd1; if ($?) { cmd2 }
    def _combine(idx: int) -> str:
        result = parts[idx]
        if idx + 1 >= len(parts):
            return result
        op = parts[idx + 1]
        nxt = _combine(idx + 2)
        if op == "&&":
            return f"{result}; if ($?) {{ {nxt} }}"
        if op == "||":
            return f"{result}; if (-not $?) {{ {nxt} }}"
        if op in ("|", ";"):
            return f"{result}{op} {nxt.lstrip()}"
        return result + op + nxt

    return _combine(0)


def _safe_path(p: str, *, read_only: bool = False) -> Path:
    """路径解析：相对路径基于当前工作区，阻止越界（简化版路径 jail）。

    full_access 预设下允许任意绝对路径（便于编码时访问工作区外的项目/依赖）；
    readonly / workspace_write 预设下写入类操作限制在工作区内。
    read_only=True（read/grep 等纯读取工具）不设边界：读取任意本机文件没有破坏性，
    「读取工程目录外的文件」是正常需求；写入/修改仍受权限矩阵与审批管控。
    """
    ws = config.get_workspace_dir().resolve()
    path = Path(p).expanduser()
    if not path.is_absolute():
        path = ws / path
    path = path.resolve()
    if read_only:
        return path
    preset = str((config.load_config().get("permission") or {}).get("preset") or "workspace_write")
    if preset == "full_access":
        return path
    if ws not in path.parents and path != ws:
        raise PermissionError(f"路径越界：{p} 不在工作区 {ws} 内（可在设置中心修改工作区或切换为完全访问）")
    return path


@register("system_info", "查看当前操作系统、Shell、Python 版本和工作区路径。执行 Shell 命令前应先调用本工具确认环境。", {
    "type": "object", "properties": {},
}, risk="low")
def tool_system_info() -> ToolResult:
    info = system_info()
    lines = [
        f"操作系统：{info['os']} {info['os_version']} ({info['machine']})",
        f"默认 Shell：{info['shell']}",
        f"Python：{info['python']}",
        f"工作区：{info['workspace']}",
    ]
    if info["os"] == "Windows":
        lines.append("提示：Windows 下请用 PowerShell 命令（如 Get-ChildItem D:\\），Shell 工具会自动翻译常见的 Unix 命令。")
    else:
        lines.append("提示：可使用 Unix 命令（ls / cat / grep 等）。")
    return ToolResult("\n".join(lines), meta=info)


@register("list_dir", "列出目录内容（跨平台，无需 Shell）。path 省略时列出工作区根目录；可传绝对路径查看任意本机目录（如 D:\\）。", {
    "type": "object",
    "properties": {
        "path": {"type": "string", "default": "."},
        "recursive": {"type": "boolean", "default": False},
    },
}, risk="low")
def tool_list_dir(path: str = ".", recursive: bool = False) -> ToolResult:
    try:
        ws = config.get_workspace_dir().resolve()
        # list_dir 允许绝对路径浏览本机目录（只读，用于"查看 D 盘文件"这类需求）
        target = Path(path).expanduser()
        if not target.is_absolute():
            target = ws / target
        target = target.resolve()
        if not target.exists():
            return ToolResult(f"目录不存在：{target}", ok=False)
        if not target.is_dir():
            return ToolResult(f"不是目录：{target}", ok=False)
        entries = []
        iterator = target.rglob("*") if recursive else target.glob("*")
        for p in iterator:
            try:
                is_dir = p.is_dir()
                size = "" if is_dir else f"  {p.stat().st_size}B"
                rel = p.relative_to(target)
                entries.append(f"{'[DIR] ' if is_dir else '      '}{rel}{size}")
            except OSError:
                continue
            if len(entries) >= 300:
                entries.append("... (已截断到 300 条)")
                break
        header = f"目录：{target}\n共 {len(entries)} 项\n"
        return ToolResult(header + "\n".join(entries), meta={"path": str(target), "count": len(entries)})
    except Exception as e:
        return ToolResult(f"列出目录失败：{e}", ok=False)


# ---------- R5：文件读取降级链（python内置 → 系统python → nodejs → powershell） ----------
_OFFICE_EXTS = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xlsm", ".xls"}


def _read_builtin(p: Path) -> tuple[str | None, str]:
    """引擎内置 Python：文本多编码直读；Office/PDF 走 Document IR 解析。"""
    if p.suffix.lower() in _OFFICE_EXTS:
        try:
            from ..docs.parser import parse_document
            ir = parse_document(p)
            parts: list[str] = []
            for b in ir.blocks[:300]:
                head = f"[{b.title}]\n" if b.title else ""
                parts.append(head + b.content)
            if not parts:
                return None, "IR 解析无文本块"
            return "\n\n".join(parts), ""
        except Exception as e:
            return None, f"IR 解析失败：{e}"
    for enc in ("utf-8", "gbk", "utf-16"):
        try:
            return p.read_text(encoding=enc), ""
        except UnicodeDecodeError:
            continue
        except OSError as e:
            return None, str(e)
    return None, "无法按 utf-8/gbk/utf-16 解码（可能为二进制）"


def _read_sys_python(p: Path) -> tuple[str | None, str]:
    """系统 Python 兜底：PATH 上的 python/python3/py 替代解码。"""
    exe = None
    for cand in ("python", "python3", "py"):
        exe = shutil.which(cand)
        if exe:
            break
    if not exe:
        return None, "系统 PATH 上没有 python"
    script = (
        "import sys\n"
        "b = open(sys.argv[1], 'rb').read()\n"
        "for enc in ('utf-8', 'gbk', 'utf-16'):\n"
        "    try:\n"
        "        t = b.decode(enc); break\n"
        "    except UnicodeDecodeError:\n"
        "        continue\n"
        "else:\n"
        "    t = b[:20000].decode('latin-1')\n"
        "sys.stdout.reconfigure(encoding='utf-8', errors='replace')\n"
        "print(t[:50000])\n"
    )
    try:
        r = subprocess.run([exe, "-c", script, str(p)], capture_output=True,
                           text=True, encoding="utf-8", errors="ignore", timeout=30,
                           **_SUBPROCESS_FLAGS)
    except Exception as e:
        return None, f"调用失败：{e}"
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout, ""
    return None, (r.stderr or "").strip()[-200:] or "退出码非 0"


def _read_nodejs(p: Path) -> tuple[str | None, str]:
    """Node.js 兜底：utf8 读取（含 BOM 处理），二进制给出提示。"""
    exe = shutil.which("node")
    if not exe:
        return None, "系统 PATH 上没有 nodejs"
    script = (
        "const fs = require('fs');\n"
        "const b = fs.readFileSync(process.argv[1]);\n"
        "let t = b.toString('utf8');\n"
        "if (t.charCodeAt(0) === 0xFEFF) t = t.slice(1);\n"
        "if (/\\uFFFD/.test(t.slice(0, 4000))) {\n"
        "  const latin = b.toString('latin1');\n"
        "  if (!/\\u0000/.test(latin.slice(0, 4000))) t = latin;\n"
        "  else console.log('[binary file, ' + b.length + ' bytes]');\n"
        "}\n"
        "process.stdout.write(t.slice(0, 50000));\n"
    )
    try:
        r = subprocess.run([exe, "-e", script, str(p)], capture_output=True,
                           text=True, encoding="utf-8", errors="ignore", timeout=30,
                           **_SUBPROCESS_FLAGS)
    except Exception as e:
        return None, f"调用失败：{e}"
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout, ""
    return None, (r.stderr or "").strip()[-200:] or "退出码非 0"


def _read_powershell(p: Path) -> tuple[str | None, str]:
    """PowerShell 终极兜底：文本 Get-Content；Office 文档走 COM 提取文本。"""
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return None, "系统 PATH 上没有 PowerShell"
    ext = p.suffix.lower()
    # PowerShell 单引号字符串里 '' 才是字面单引号；不转义时路径含 ' 会破坏脚本（甚至注入命令）
    ps_path = str(p).replace("'", "''")
    if ext in (".doc", ".docx"):
        ps = (f"$w=New-Object -ComObject Word.Application;$w.Visible=$false;"
              f"$d=$w.Documents.Open('{ps_path}', $false, $true);"
              f"$t=$d.Content.Text;$d.Close($false);$w.Quit();"
              f"[Console]::OutputEncoding=[Text.Encoding]::UTF8;Write-Output $t")
    elif ext in (".xls", ".xlsx", ".xlsm"):
        ps = (f"$e=New-Object -ComObject Excel.Application;$e.Visible=$false;"
              f"$b=$e.Workbooks.Open('{ps_path}', 0, $true);$t='';"
              f"foreach($s in $b.Worksheets){{foreach($u in $s.UsedRange.Rows)"
              f"{{$t += (($u.Value2 | ForEach-Object {{\"$_\"}}) -join \"`t\") + \"`n\"}}}};"
              f"$b.Close($false);$e.Quit();"
              f"[Console]::OutputEncoding=[Text.Encoding]::UTF8;Write-Output $t")
    else:
        ps = (f"[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
              f"$b=[IO.File]::ReadAllBytes('{ps_path}');"
              f"try{{Write-Output ([Text.Encoding]::UTF8.GetString($b))}}"
              f"catch{{Write-Output ([Text.Encoding]::GetEncoding(936).GetString($b))}}")
    try:
        r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="ignore", timeout=60, **_SUBPROCESS_FLAGS)
    except Exception as e:
        return None, f"调用失败：{e}"
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout, ""
    return None, (r.stderr or "").strip()[-200:] or "COM/读取失败"


@register("read", "读取文件内容（自动降级：内置Python→系统Python→Node.js→PowerShell）", {
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]
}, risk="low")
def tool_read(path: str) -> ToolResult:
    """读取文件，多级降级（R5）：

    1) 引擎内置 Python：文本多编码直读；Office/PDF 复用 Document IR 解析器；
    2) 系统 Python（PATH 上的 python/python3/py）：替代解码 + 结构化兜底；
    3) Node.js（PATH 上的 node）：utf8/latin1 读取；
    4) PowerShell：文本 Get-Content；Office 文档走 COM（Word/Excel）提取文本。
    每级失败原因记录在 meta.read_fallback 中，成功级标注在 meta.read_via。
    """
    try:
        # 只读工具不设路径边界：工作区外的文件也应可读
        p = _safe_path(path, read_only=True)
    except Exception as e:
        return ToolResult(f"读取失败：{e}", ok=False)
    if not p.exists():
        return ToolResult(f"文件不存在：{p}", ok=False)
    if p.is_dir():
        entries = sorted(p.iterdir(), key=lambda x: x.name)[:200]
        lines = [f"[目录] {p}"] + [
            f"{'d' if e.is_dir() else '-'} {e.name}" for e in entries
        ]
        return ToolResult("\n".join(lines), meta={"path": str(p), "kind": "dir"})

    tried: list[str] = []
    for fn, label in ((_read_builtin, "python-builtin"),
                      (_read_sys_python, "python"),
                      (_read_nodejs, "nodejs"),
                      (_read_powershell, "powershell")):
        try:
            text, err = fn(p)
        except Exception as e:  # 降级链自身不能抛
            text, err = None, f"{label} 异常：{e}"
        if text is not None and text.strip():
            return ToolResult(text[:50000], meta={
                "path": str(p), "read_via": label,
                "read_fallback": tried,
            })
        tried.append(f"{label}: {err or '无输出'}")
    return ToolResult("所有读取方式均失败：\n" + "\n".join(tried), ok=False,
                      meta={"path": str(p), "read_fallback": tried})


@register("write", "写入文件（覆盖）", {
    "type": "object",
    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
    "required": ["path", "content"],
}, risk="medium")
def tool_write(path: str, content: str) -> ToolResult:
    try:
        p = _safe_path(path)
        _atomic_write_text(p, content)
        return ToolResult(f"已写入 {p}（{len(content)} 字符）", meta={"path": str(p)})
    except Exception as e:
        return ToolResult(f"写入失败：{e}", ok=False, code="write_failed")


@register("edit", "精确字符串替换修改文件", {
    "type": "object",
    "properties": {
        "path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"},
    },
    "required": ["path", "old", "new"],
}, risk="medium")
def tool_edit(path: str, old: str, new: str) -> ToolResult:
    try:
        p = _safe_path(path)
        if not old:
            return ToolResult("old 不能为空，未做修改", ok=False, code="invalid_arguments")
        text = p.read_text(encoding="utf-8")
        matches = text.count(old)
        if matches == 0:
            return ToolResult("未找到匹配字符串，未做修改", ok=False, code="not_found")
        if matches > 1:
            return ToolResult(f"匹配字符串出现 {matches} 次，请提供更长且唯一的 old，未做修改",
                             ok=False, code="ambiguous_match")
        _atomic_write_text(p, text.replace(old, new, 1))
        return ToolResult(f"已修改 {p}", meta={"path": str(p), "matches": 1})
    except Exception as e:
        return ToolResult(f"修改失败：{e}", ok=False, code="edit_failed")


@register("grep", "在文件中搜索（ripgrep 优先）", {
    "type": "object",
    "properties": {
        "pattern": {"type": "string"}, "path": {"type": "string", "default": "."},
    },
    "required": ["pattern"],
}, risk="low")
def tool_grep(pattern: str, path: str = ".") -> ToolResult:
    try:
        root = _safe_path(path, read_only=True)
        cmd = ["rg", "-n", "--max-count", "50", pattern, str(root)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, encoding="utf-8", errors="ignore", **_SUBPROCESS_FLAGS)
            if proc.returncode in (0, 1):
                return ToolResult(proc.stdout[:20000] or "无匹配", meta={"engine": "ripgrep"})
        except FileNotFoundError:
            pass
        # 降级：Python 遍历
        hits = []
        rx = re.compile(pattern)
        for f in root.rglob("*"):
            if f.is_file() and f.stat().st_size < 2_000_000:
                for i, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{f}:{i}:{line[:200]}")
                        if len(hits) >= 50:
                            break
            if len(hits) >= 50:
                break
        return ToolResult("\n".join(hits) or "无匹配", meta={"engine": "python"})
    except Exception as e:
        return ToolResult(f"搜索失败：{e}", ok=False)


@register("glob", "按模式查找文件", {
    "type": "object", "properties": {"pattern": {"type": "string", "default": "*"}},
}, risk="low")
def tool_glob(pattern: str = "*") -> ToolResult:
    try:
        ws = config.get_workspace_dir()
        files = [str(p.relative_to(ws)) for p in ws.rglob(pattern) if p.is_file()]
        return ToolResult("\n".join(files[:200]) or "无文件", meta={"count": len(files)})
    except Exception as e:
        return ToolResult(f"查找失败：{e}", ok=False)


# ---------- 原生文件操作快速通道（不走 shell，保证删除/复制/移动/建目录成功） ----------
# 小模型写 PowerShell 语法错误率高；rm/cp/mv/mkdir/touch 这类高频文件操作
# 只要有明确的路径参数，直接用 Python os/shutil 执行，不依赖模型写出正确语法。
_NATIVE_FLAGS: dict[str, set[str]] = {
    "rm": {"r", "f", "i", "v"},
    "cp": {"r", "f", "i", "u", "v"},
    "mv": {"f", "i", "n", "v"},
    "mkdir": {"p", "m"},
    "touch": set(),
}
_NATIVE_MIN_ARGS = {"rm": 1, "cp": 2, "mv": 2, "mkdir": 1, "touch": 1}


def _strip_quotes(tok: str) -> str:
    if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
        return tok[1:-1]
    return tok


def _expand_arg(pattern: str, cwd: str) -> list[Path]:
    """把参数解析为实际路径列表：支持相对路径、引号路径与通配符。"""
    p = Path(pattern)
    full = p if p.is_absolute() else Path(cwd) / p
    hits = [Path(h) for h in glob.glob(str(full))]
    if not hits and full.exists():
        hits = [full]
    return hits


def try_native_file_op(command: str, cwd: str) -> tuple[list[str], bool, dict] | None:
    """识别纯文件操作命令并用 Python 原生执行。

    仅接管：无管道/命令链/重定向/替换，参数为普通路径（支持引号与通配符）的
    rm / cp / mv / mkdir / touch。返回 (输出行, 是否成功, meta)；不匹配返回 None
    （交回 shell 按原流程执行）。
    """
    raw = command.strip()
    if not raw or re.search(r"[|;&<>`$()]", raw):
        return None
    try:
        tokens = [_strip_quotes(t) for t in shlex.split(raw, posix=False)]
    except ValueError:
        return None
    if not tokens:
        return None
    op = tokens[0].lower()
    if op not in _NATIVE_FLAGS:
        return None
    args: list[str] = []
    flags: set[str] = set()
    for t in tokens[1:]:
        if t.startswith("--"):
            return None
        if re.fullmatch(r"-\w{1,4}", t):
            if any(ch not in _NATIVE_FLAGS[op] for ch in t[1:]):
                return None
            flags.update(t[1:])
        else:
            args.append(t)
    if len(args) < _NATIVE_MIN_ARGS[op]:
        return None

    meta = {"shell": "native", "op": op, "cwd": cwd}

    # 路径 jail：与 write/edit 的 _safe_path 同一规则（full_access 预设外仅限工作区）。
    # 原生快速通道在引擎进程内直接执行，若不加校验，`bash rm -rf D:\...` 会以引擎
    # 权限删除工作区外任意目录且完全绕过沙箱与 shell 拦截，必须先校验后执行。
    preset = str((config.load_config().get("permission") or {}).get("preset") or "workspace_write")
    if preset != "full_access":
        ws = config.get_workspace_dir().resolve()
        checked: list[Path] = []
        if op in ("rm",):
            checked.extend(h for a in args for h in _expand_arg(a, cwd))
        elif op in ("cp", "mv"):
            for a in args[:-1]:
                checked.extend(_expand_arg(a, cwd))
            dst0 = _expand_arg(args[-1], cwd)
            checked.append(dst0[0] if dst0 else Path(cwd) / args[-1])
        else:  # mkdir / touch：目标是待创建路径，无需展开
            for a in args:
                checked.append(Path(cwd) / a if not Path(a).is_absolute() else Path(a))
        offenders: list[str] = []
        for tp in checked:
            rp = tp.resolve()
            if ws not in rp.parents and rp != ws:
                offenders.append(str(rp))
        if offenders:
            return (
                ["安全拦截：native 文件操作仅允许工作区内路径，以下路径越界已拒绝执行：",
                 *offenders,
                 f"当前工作区：{ws}",
                 "如确需操作工作区外路径，请在设置中心切换为完全访问预设；"
                 "或改用受沙箱管控的 shell 命令（仍会经审批）。"],
                False,
                {**meta, "code": 1, "jail_blocked": offenders},
            )

    lines: list[str] = []
    ok = True
    try:
        if op == "rm":
            targets = [h for a in args for h in _expand_arg(a, cwd)]
            if not targets:
                if "f" in flags:
                    return ["(rm: 无匹配文件，视作已完成)"], True, meta
                return ["rm: 未找到匹配文件：" + ", ".join(args)
                        + "（先用 list_dir 确认路径，或加 -f 忽略不存在的文件）"], False, meta
            for tp in targets:
                if tp.is_dir() and not tp.is_symlink():
                    if "r" not in flags:
                        ok = False
                        lines.append(f"无法删除目录 {tp.name}：这是目录，需要加 -r 参数")
                        continue
                    count = sum(1 for _ in tp.rglob("*"))
                    shutil.rmtree(tp)
                    lines.append(f"已删除目录 {tp.name}（含 {count} 项）")
                else:
                    tp.unlink()
                    lines.append(f"已删除文件 {tp.name}")
        elif op in ("cp", "mv"):
            recursive = "r" in flags
            dst = _expand_arg(args[-1], cwd)
            dst = dst[0] if dst else Path(cwd) / args[-1]
            dst_is_dir = dst.is_dir() or args[-1].endswith(("/", "\\"))
            moved = 0
            for a in args[:-1]:
                for sp in _expand_arg(a, cwd):
                    if sp.is_dir() and not sp.is_symlink():
                        if not recursive:
                            ok = False
                            lines.append(f"无法处理目录 {sp.name}：需要加 -r 参数")
                            continue
                        target = dst / sp.name if dst_is_dir else dst
                        if op == "cp":
                            shutil.copytree(sp, target, dirs_exist_ok=True)
                        else:
                            shutil.move(str(sp), str(target))
                        lines.append(f"已{'复制' if op == 'cp' else '移动'}目录 {sp.name} → {target}")
                    else:
                        target = dst / sp.name if dst_is_dir else dst
                        if op == "cp":
                            shutil.copy2(sp, target)
                        else:
                            shutil.move(str(sp), str(target))
                        lines.append(f"已{'复制' if op == 'cp' else '移动'}文件 {sp.name} → {target}")
                    moved += 1
            if moved == 0 and ok:
                return [f"{op}: 未找到源文件：" + ", ".join(args[:-1])
                        + "（先用 list_dir 确认路径）"], False, meta
        elif op == "mkdir":
            for a in args:
                tp = Path(cwd) / a if not Path(a).is_absolute() else Path(a)
                existed = tp.exists()
                os.makedirs(tp, exist_ok=True)
                lines.append(("目录已存在 " if existed else "已创建目录 ") + tp.name)
        elif op == "touch":
            for a in args:
                tp = Path(cwd) / a if not Path(a).is_absolute() else Path(a)
                tp.parent.mkdir(parents=True, exist_ok=True)
                existed = tp.exists()
                tp.touch()
                lines.append(("已更新时间戳 " if existed else "已创建文件 ") + tp.name)
    except Exception as e:  # 原生执行兜底：错误信息直接反馈给模型
        return lines + [f"{op} 执行失败：{e}"], False, meta
    return lines or ["(完成)"], ok, meta


# ---------- PowerShell 5.1 失败原因提示（小模型排错辅助） ----------
_PS_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"is not recognized|无法将.*识别为|不是内部或外部命令|is not an internal", re.I),
     "PowerShell 5.1 没有该命令。文件操作可写 Unix 风格（rm/cp/mv/mkdir）由工具自动处理；"
     "查看用 Get-ChildItem，读文件用 Get-Content；python/git/npm/pip 等跨平台命令可直接用。"),
    (re.compile(r"cannot find path|找不到路径|找不到文件|does not exist|no such file", re.I),
     "路径不存在。先用 list_dir 查看目录结构确认实际路径；相对路径基于当前工作目录。"),
    (re.compile(r"unauthorizedaccess|拒绝访问|access denied|being used by another process", re.I),
     "文件被占用或权限不足；关闭占用该文件的程序后重试。"),
    (re.compile(r"missing.*argument|缺少.*参数|positional argument|cannot bind", re.I),
     "参数缺失或引号不配对；路径含空格时用双引号包裹整个路径。"),
    (re.compile(r"not a valid|not recognized as a name of a cmdlet|无法识别", re.I),
     "命令或路径格式非法；检查是否混用了 Unix 与 Windows 的路径分隔符。"),
]


def ps_failure_hint(output: str) -> str:
    """命令失败时附加一条可操作的排错提示，帮小模型自我纠正。"""
    if not output:
        return ""
    for pat, tip in _PS_HINTS:
        if pat.search(output):
            return f"\n[排错提示] {tip}"
    return ""


def _bash_command(command: str) -> tuple[list[str], dict]:
    """构造实际执行的 Shell 命令与元信息（同步执行和流式执行共用）。"""
    shell = config.get_shell()
    is_windows = os.name == "nt"
    if is_windows and shell in ("powershell", "auto"):
        translated = _translate_to_powershell(command)
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", translated]
        meta = {"shell": "powershell", "translated": translated if translated != command else None}
    elif is_windows and shell == "cmd":
        cmd = ["cmd", "/c", command]
        meta = {"shell": "cmd"}
    elif shell in ("bash", "sh"):
        cmd = [shell, "-lc", command]
        meta = {"shell": shell}
    else:
        translated = _translate_to_powershell(command)
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command", translated]
        meta = {"shell": "powershell", "translated": translated if translated != command else None}
    return cmd, meta


@register("bash", "执行 Shell 命令。Windows 下自动适配：rm/cp/mv/mkdir/touch 等简单文件操作由引擎原生执行（删除/复制/移动保证成功，支持 -r/-f/-p 与通配符）；其余常见 Unix 命令自动翻译为 PowerShell（grep→Select-String、head→Get-Content -TotalCount、sed 替换→Get-Content -replace、&&→if ($?)、curl→curl.exe）。跨平台命令（python / pip / npm / node / git / cargo / pytest / tar）直接可用。优先写 Unix 风格命令即可。", {
    "type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]
}, risk="high")
def tool_bash(command: str, timeout: float = 60,
              cancel_event: threading.Event | None = None) -> ToolResult:
    """一次性同步执行；轮询超时与线程取消事件，供异步降级路径使用。"""
    low = command.lower()
    if any(b in low for b in _BLOCKED):
        return ToolResult(f"命令被安全策略拦截：{command}", ok=False,
                          code="blocked_command")
    if cancel_event and cancel_event.is_set():
        return ToolResult("生成已取消，命令未执行", ok=False, code="run_cancelled")
    cwd0 = str(config.get_workspace_dir())
    # 原生文件操作快速通道：rm/cp/mv/mkdir/touch 简单路径不走 shell，保证成功
    native = try_native_file_op(command, cwd0)
    if native is not None:
        lines_n, ok_n, meta_n = native
        return ToolResult("\n".join(lines_n),
                          ok=ok_n,
                          code="ok" if ok_n else "command_failed",
                          meta={**meta_n, "code": 0 if ok_n else 1})
    cmd, meta = _bash_command(command)
    cwd = cwd0
    meta = {**meta, "cwd": cwd}
    t0 = time.monotonic()
    timeout = max(0.1, float(timeout))
    from ..sandbox import SandboxSession, resume_suspended_process, try_spawn_restricted
    sb = SandboxSession()
    sb.start()
    # fail-closed：沙箱已启用但 Job Object 初始化失败时拒绝执行，
    # 不再降级为无沙箱裸跑（沙箱是 rm/cp 等命令的主要破坏力防线）。
    if sb.enabled and sb.job is None and sb.error:
        return ToolResult(f"沙箱初始化失败，已拒绝执行（fail-closed）：{sb.error}",
                          ok=False, code="sandbox_init_failed",
                          meta={**meta, "code": -1, **sb.meta()})

    def finish(output: str, code: int, extra: str = "",
               code_name: str = "") -> ToolResult:
        notices = []
        if meta.get("translated"):
            notices.append(f"[已自动翻译命令] {meta['translated']}")
        if sb.error:
            notices.append(f"[沙箱降级] {sb.error}")
        if meta.get("restricted_token_fallback"):
            notices.append(f"[受限令牌降级] {meta['restricted_token_fallback']}")
        out = "\n".join(notices + ([output] if output else []))
        if extra:
            out = f"{out}\n{extra}" if out else extra
        if code != 0:  # 失败时附加排错提示，帮小模型自我纠正
            out += ps_failure_hint(out)
        return ToolResult(out or "(命令无输出)", ok=code == 0,
                          code=code_name or ("ok" if code == 0 else "command_failed"),
                          meta={**meta, "code": code,
                                "duration_ms": int((time.monotonic() - t0) * 1000),
                                "lines": len(out.splitlines()), **sb.meta()})

    child, rt_notice = try_spawn_restricted(cmd, cwd)
    if child is not None:
        meta = {**meta, "restricted_token": rt_notice}
        # fail-closed：受限令牌子进程以挂起态创建，挂 Job 失败则直接终止不放行
        if not sb.attach_handle(child.hProcess):
            child.kill()
            child.close()
            sb.close()
            return ToolResult(f"沙箱挂接失败，已拒绝执行（fail-closed）：{sb.error}",
                              ok=False, code="sandbox_attach_failed",
                              meta={**meta, "code": -1, **sb.meta()})
        child.resume()
        lines: list[str] = []
        deadline = time.monotonic() + timeout
        reason = ""
        try:
            while True:
                if cancel_event and cancel_event.is_set():
                    reason = "生成已取消，命令已终止"
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    reason = f"命令超时（{int(timeout)}s）已强制中断"
                    break
                kind = child.next_line(min(remaining, 0.2))
                if kind == ("timeout",):
                    continue
                if kind == ("eof",):
                    break
                lines.append(kind[0])
            if reason:
                sb.terminate()
                child.kill()
                return finish("\n".join(lines), -1, reason,
                              "run_cancelled" if cancel_event and cancel_event.is_set()
                              else "tool_timeout")
            code = child.wait(timeout=2)
            return finish("\n".join(lines), code,
                          code_name="ok" if code == 0 else "command_failed")
        finally:
            sb.terminate()
            child.kill()
            child.close()
            sb.close()

    if rt_notice:
        meta = {**meta, "restricted_token_fallback": rt_notice}
    proc: subprocess.Popen | None = None
    try:
        # fail-closed 排序：沙箱启用时用 CREATE_SUSPENDED 启动，挂 Job 成功后才放行；
        # 挂接失败立即终止进程，杜绝"先启动再挂、挂失败照样执行"的窗口。
        spawn_kwargs = dict(_SUBPROCESS_FLAGS)
        suspended = False
        if os.name == "nt" and sb.job is not None:
            spawn_kwargs["creationflags"] = spawn_kwargs.get("creationflags", 0) | 0x4  # CREATE_SUSPENDED
            suspended = True
        proc = subprocess.Popen(
            cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="ignore", **spawn_kwargs,
        )
        if suspended:
            if not sb.attach(proc.pid):
                proc.kill()
                proc.wait(timeout=2)
                return finish("", -1, f"沙箱挂接失败，已拒绝执行（fail-closed）：{sb.error}",
                              code_name="sandbox_attach_failed")
            if not resume_suspended_process(proc.pid):
                sb.terminate()
                proc.kill()
                proc.wait(timeout=2)
                return finish("", -1, "沙箱放行失败（无法恢复挂起进程），已拒绝执行（fail-closed）",
                              code_name="sandbox_attach_failed")
        else:
            sb.attach(proc.pid)
        deadline = time.monotonic() + timeout
        reason = ""
        out = ""
        while True:
            if cancel_event and cancel_event.is_set():
                reason = "生成已取消，命令已终止"
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reason = f"命令超时（{int(timeout)}s）已强制中断"
                break
            try:
                out, _ = proc.communicate(timeout=max(0.01, min(remaining, 0.25)))
                break
            except subprocess.TimeoutExpired:
                continue
        if reason:
            sb.terminate()
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                out, _ = proc.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                if proc.stdout:
                    proc.stdout.close()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            return finish(out or "", -1, reason,
                          "run_cancelled" if cancel_event and cancel_event.is_set()
                          else "tool_timeout")
        return finish(out or "", proc.returncode,
                      code_name="ok" if proc.returncode == 0 else "command_failed")
    except FileNotFoundError as e:
        return ToolResult(f"Shell 不存在：{e}", ok=False, code="shell_not_found", meta=meta)
    except Exception as e:
        return ToolResult(f"执行失败：{e}", ok=False, code="execution_failed", meta=meta)
    finally:
        if proc is not None and proc.poll() is None:
            sb.terminate()
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        sb.terminate()
        sb.close()


async def stream_bash(command: str, timeout: float = 60,
                       cancel_event: asyncio.Event | None = None) -> AsyncIterator[tuple[str, Any]]:
    """逐行流式执行 Shell 命令；超时、显式取消或消费者关闭都会清理子进程树。"""
    low = command.lower()
    if any(b in low for b in _BLOCKED):
        yield ("line", f"命令被安全策略拦截：{command}")
        yield ("end", ToolResult(f"命令被安全策略拦截：{command}", ok=False,
                                 code="blocked_command"))
        return

    # 原生文件操作快速通道：rm/cp/mv/mkdir/touch 简单路径不走 shell，保证成功
    _cwd0 = str(config.get_workspace_dir())
    native = try_native_file_op(command, _cwd0)
    if native is not None:
        lines_n, ok_n, meta_n = native
        for ln in lines_n:
            yield ("line", ln)
        yield ("end", ToolResult("\n".join(lines_n), ok=ok_n,
                                 code="ok" if ok_n else "command_failed",
                                 meta={**meta_n, "code": 0 if ok_n else 1}))
        return

    cmd, meta = _bash_command(command)
    cwd = _cwd0
    meta = {**meta, "cwd": cwd}
    t0 = time.monotonic()
    from ..sandbox import SandboxSession
    sb = SandboxSession()
    sb.start()

    def cancelled() -> bool:
        return bool(cancel_event and cancel_event.is_set())

    def finish(lines: list[str], code: int, ok: bool, extra: str = "",
               code_name: str = "") -> ToolResult:
        out = "\n".join(lines)
        if extra:
            out = f"{out}\n{extra}" if out else extra
        if not ok:  # 失败时附加排错提示，帮小模型自我纠正
            out += ps_failure_hint(out)
        return ToolResult(out or "(命令无输出)", ok=ok, code=code_name, meta={
            **meta, "code": code, "duration_ms": int((time.monotonic() - t0) * 1000),
            "lines": len(lines), **sb.meta(),
        })

    if meta.get("translated"):
        yield ("line", f"[已自动翻译为 PowerShell] {meta['translated']}")
    if sb.enabled and sb.job is None and sb.error:
        # fail-closed：沙箱初始化失败拒绝执行，不降级裸跑
        yield ("line", f"沙箱初始化失败，已拒绝执行（fail-closed）：{sb.error}")
        yield ("end", ToolResult(f"沙箱初始化失败，已拒绝执行（fail-closed）：{sb.error}",
                                 ok=False, code="sandbox_init_failed",
                                 meta={**meta, "code": -1, **sb.meta()}))
        return
    if sb.error:
        yield ("line", f"[沙箱降级] {sb.error}")
    if cancelled():
        sb.close()
        yield ("end", ToolResult("生成已取消，命令未执行", ok=False, code="run_cancelled"))
        return

    loop = asyncio.get_running_loop()
    from ..sandbox import resume_suspended_process, try_spawn_restricted
    child, rt_notice = try_spawn_restricted(cmd, cwd)
    if child is not None:
        meta = {**meta, "restricted_token": rt_notice}
        # fail-closed：受限令牌子进程以挂起态创建，挂 Job 失败则直接终止不放行
        if not sb.attach_handle(child.hProcess):
            child.kill()
            child.close()
            sb.close()
            yield ("line", f"沙箱挂接失败，已拒绝执行（fail-closed）：{sb.error}")
            yield ("end", ToolResult(f"沙箱挂接失败，已拒绝执行（fail-closed）：{sb.error}",
                                     ok=False, code="sandbox_attach_failed",
                                     meta={**meta, "code": -1, **sb.meta()}))
            return
        child.resume()
        yield ("line", f"[受限令牌沙箱] {rt_notice}（Job Object：{'已挂接' if sb.assigned else '未挂接'}）")
        lines: list[str] = []
        deadline = loop.time() + timeout
        reason = ""
        try:
            while not cancelled():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    reason = f"命令超时（{int(timeout)}s）已强制中断"
                    break
                kind = await asyncio.to_thread(child.next_line, min(remaining, 0.2))
                if kind == ("timeout",):
                    continue
                if kind == ("eof",):
                    break
                lines.append(kind[0])
                yield ("line", kind[0])
            if cancelled():
                reason = "生成已取消，命令已终止"
            if not reason:
                code = await asyncio.to_thread(child.wait, 2)
                res = finish(lines, code, code == 0,
                             code_name="ok" if code == 0 else "command_failed")
            else:
                sb.terminate()
                child.kill()
                res = finish(lines, -1, False, reason,
                             "run_cancelled" if cancelled() else "tool_timeout")
            yield ("line", reason or "命令执行完成")
            yield ("end", res)
        finally:
            # 消费者提前关闭 / 任务被取消时也必须终止进程树。
            sb.terminate()
            child.kill()
            child.close()
            sb.close()
        return

    if rt_notice:
        meta = {**meta, "restricted_token_fallback": rt_notice}
        yield ("line", f"[受限令牌降级] {rt_notice}")

    try:
        # fail-closed 排序（与 tool_bash 同步路径一致）：挂起态启动 → 挂 Job → 放行
        spawn_flags = 0x08000000  # CREATE_NO_WINDOW
        suspended = bool(os.name == "nt" and sb.job is not None)
        if suspended:
            spawn_flags |= 0x4  # CREATE_SUSPENDED
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=cwd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **({"creationflags": spawn_flags} if os.name == "nt" else {}),
        )
        if suspended:
            if not sb.attach(proc.pid):
                proc.kill()
                await asyncio.gather(proc.wait(), return_exceptions=True)
                yield ("line", f"沙箱挂接失败，已拒绝执行（fail-closed）：{sb.error}")
                yield ("end", ToolResult(f"沙箱挂接失败，已拒绝执行（fail-closed）：{sb.error}",
                                         ok=False, code="sandbox_attach_failed",
                                         meta={**meta, "code": -1, **sb.meta()}))
                return
            if not await asyncio.to_thread(resume_suspended_process, proc.pid):
                sb.terminate()
                proc.kill()
                await asyncio.gather(proc.wait(), return_exceptions=True)
                yield ("line", "沙箱放行失败（无法恢复挂起进程），已拒绝执行（fail-closed）")
                yield ("end", ToolResult("沙箱放行失败（无法恢复挂起进程），已拒绝执行（fail-closed）",
                                         ok=False, code="sandbox_attach_failed",
                                         meta={**meta, "code": -1, **sb.meta()}))
                return
        else:
            sb.attach(proc.pid)
    except (NotImplementedError, RuntimeError, OSError):
        sb.close()
        # 某些事件循环不支持异步子进程；同步线程用独立事件轮询取消，
        # 不能再固定等待 60 秒或让 to_thread 脱离调用方取消。
        stop_event = threading.Event()
        worker = asyncio.create_task(
            asyncio.to_thread(tool_bash, command, timeout, stop_event),
        )
        cancel_wait = asyncio.create_task(cancel_event.wait()) if cancel_event else None
        try:
            waits = {worker}
            if cancel_wait:
                waits.add(cancel_wait)
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            if cancel_wait and cancel_wait.done() and cancel_event.is_set():
                stop_event.set()
            res = await worker
            for line in (res.content or "").splitlines():
                yield ("line", line)
            yield ("end", res)
        finally:
            stop_event.set()
            if cancel_wait:
                cancel_wait.cancel()
            waiters = [worker] + ([cancel_wait] if cancel_wait else [])
            await asyncio.gather(*waiters, return_exceptions=True)
        return

    lines: list[str] = []
    deadline = loop.time() + timeout
    reason = ""
    cancel_wait = asyncio.create_task(cancel_event.wait()) if cancel_event else None
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                reason = f"命令超时（{int(timeout)}s）已强制中断"
                break
            if cancelled():
                reason = "生成已取消，命令已终止"
                break
            read_task = asyncio.create_task(proc.stdout.readline())
            waits = {read_task}
            if cancel_wait:
                waits.add(cancel_wait)
            done, _ = await asyncio.wait(waits, timeout=min(remaining, 5.0),
                                         return_when=asyncio.FIRST_COMPLETED)
            if cancel_wait and cancel_wait in done:
                read_task.cancel()
                await asyncio.gather(read_task, return_exceptions=True)
                reason = "生成已取消，命令已终止"
                break
            if read_task not in done:
                continue
            raw = await read_task
            if not raw:
                break
            text = raw.decode("utf-8", "ignore").rstrip("\r\n")
            lines.append(text)
            yield ("line", text)
        if not reason:
            code = await proc.wait()
            res = finish(lines, code, code == 0,
                         code_name="ok" if code == 0 else "command_failed")
        else:
            sb.terminate()
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await asyncio.gather(proc.wait(), return_exceptions=True)
            res = finish(lines, -1, False, reason,
                         "run_cancelled" if cancelled() else "tool_timeout")
        yield ("line", reason or "命令执行完成")
        yield ("end", res)
    finally:
        if cancel_wait:
            cancel_wait.cancel()
            await asyncio.gather(cancel_wait, return_exceptions=True)
        # 消费者提前关闭 / 任务被取消时也必须终止进程树。
        if proc.returncode is None:
            sb.terminate()
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await asyncio.gather(proc.wait(), return_exceptions=True)
        sb.close()


def _doc_display_name(doc_id: str) -> str:
    """把内部 doc_id（doc_xxx）换算成用户上传时的原始文件名，便于展示与提示。"""
    try:
        from ..store import db as _db
        row = _db.get_document(doc_id)
        if row and row["name"]:
            return str(row["name"])
    except Exception:
        pass
    return doc_id


def tool_display(name: str, args: dict) -> dict:
    """生成前端「执行窗口」所需的可读描述：标题、命令行、补充信息、是否不可逆。"""
    cmd, title, detail = "", name, ""
    if name == "bash":
        cmd = str(args.get("command") or "").strip()
        title = "执行 Shell 命令"
    elif name in ("read", "write", "edit"):
        cmd = f"{name} {args.get('path', '')}"
        title = {"read": "读取文件", "write": "写入文件", "edit": "修改文件"}[name]
        if name == "edit":
            detail = f"替换 {str(args.get('old', ''))[:50]} → {str(args.get('new', ''))[:50]}"
        elif name == "write":
            detail = f"写入 {len(str(args.get('content', '')))} 字符"
    elif name == "list_dir":
        cmd = f"list_dir {args.get('path', '.')}" + (" --recursive" if args.get("recursive") else "")
        title = "列出目录"
    elif name == "grep":
        cmd = f"grep {args.get('pattern', '')} {args.get('path', '.')}"
        title = "搜索文件内容"
    elif name == "glob":
        cmd = f"glob {args.get('pattern', '*')}"
        title = "按模式查找文件"
    elif name == "doc_search":
        # 展示原始文件名而不是内部 doc_id（doc_xxx 对用户毫无意义）
        kw = str(args.get("keyword") or "")
        cmd = f"检索《{_doc_display_name(str(args.get('doc_id', '')))}》" + (f" 关键词「{kw}」" if kw else "（浏览大纲）")
        title = "检索文档"
    elif name == "system_info":
        cmd = "system_info"
        title = "查看运行环境"
    elif name == "ask_user":
        cmd = f"询问用户：{str(args.get('question', ''))[:60]}"
        title = "向用户提问"
        opts = args.get("options") or []
        if isinstance(opts, list) and opts:
            detail = "选项：" + " / ".join(str(o)[:20] for o in opts[:6])
    else:
        cmd = f"{name} " + " ".join(f"{k}={v}" for k, v in list(args.items())[:4])
        title = f"调用工具 {name}"
    return {
        "command": cmd, "title": title, "detail": detail,
        "danger": is_dangerous(cmd), "args": args,
    }


@register("pip_manage", "检查并安装 Python 模块。执行需要第三方模块的任务前，先用本工具确认模块可用；缺失时自动用 pip 下载安装（action=install，已安装则直接返回版本，不重复安装）。module 填 import 用的名称，pip 包名不同时用 pip_name 指定（如 module=yaml, pip_name=pyyaml）。", {
    "type": "object",
    "properties": {
        "module": {"type": "string", "description": "模块名（import 名称，如 requests / yaml）"},
        "pip_name": {"type": "string", "description": "可选：pip 包名（默认与 module 相同）"},
        "action": {"type": "string", "enum": ["check", "install"], "description": "check=仅检查是否已安装；install=缺失时安装（默认）"},
    },
    "required": ["module"],
}, risk="medium")
def tool_pip_manage(module: str, pip_name: str = "", action: str = "install",
                    cancel_event: threading.Event | None = None) -> ToolResult:
    """先检查模块是否可导入，缺失时 pip 安装。避免小模型反复用 bash 试错。"""
    module = str(module).strip()
    if not module or not re.fullmatch(r"[\w.\-]+", module):
        return ToolResult("模块名非法", ok=False, code="invalid_arguments")
    if action not in ("check", "install"):
        action = "install"
    import importlib.util
    spec = importlib.util.find_spec(module)
    if spec is not None:
        try:
            mod = __import__(module)
            ver = str(getattr(mod, "__version__", ""))
        except Exception:
            ver = ""
        return ToolResult(f"模块 {module} 已安装" + (f"（版本 {ver}）" if ver else "") +
                          "，可直接使用。", ok=True, code="ok",
                          meta={"module": module, "installed": True, "version": ver})
    if action == "check":
        return ToolResult(f"模块 {module} 未安装。需要使用时请再次调用本工具并传 action=install。",
                          ok=False, code="module_missing",
                          meta={"module": module, "installed": False})
    pip_pkg = (pip_name or module).strip() or module
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", pip_pkg]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="ignore", timeout=300, **_SUBPROCESS_FLAGS)
    except subprocess.TimeoutExpired:
        return ToolResult(f"pip 安装 {pip_pkg} 超时（300s）", ok=False, code="tool_timeout")
    out = (r.stdout or "") + (r.stderr or "")
    tail = "\n".join(out.splitlines()[-8:])
    # 安装后复查
    spec2 = importlib.util.find_spec(module)
    if r.returncode == 0 and spec2 is not None:
        return ToolResult(f"模块 {module}（pip 包 {pip_pkg}）安装成功，可直接使用。\n{tail}",
                          ok=True, code="ok",
                          meta={"module": module, "installed": True, "pip_output": tail})
    return ToolResult(f"pip 安装 {pip_pkg} 失败（exit {r.returncode}）：\n{tail}\n"
                      f"提示：检查包名是否正确（module={module} 需要不同的 pip 包名时传 pip_name），"
                      f"或网络是否可达内网 pip 源。",
                      ok=False, code="command_failed",
                      meta={"module": module, "installed": False, "pip_output": tail})


@register("web_fetch", "只读抓取公开网页或内网 HTTP 接口内容（GET，15s 超时，自动截断）。内网环境可直接访问内部服务。", {
    "type": "object",
    "properties": {"url": {"type": "string"}, "max_chars": {"type": "integer", "default": 8000}},
    "required": ["url"],
}, risk="medium")
def tool_web_fetch(url: str, max_chars: int = 8000) -> ToolResult:
    import httpx
    u = (url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        return ToolResult("仅支持 http/https URL（不支持 file:// 等协议）", ok=False)
    try:
        r = httpx.get(u, timeout=15, follow_redirects=True,
                      headers={"User-Agent": "SmallModelAgent/0.6"})
        limit = max(500, min(50000, int(max_chars)))
        body = (r.text or "")[:limit]
        return ToolResult(f"HTTP {r.status_code}\n{body}", ok=r.status_code < 400,
                          meta={"status": r.status_code, "url": u, "chars": len(body)})
    except Exception as e:
        return ToolResult(f"抓取失败：{e}", ok=False, meta={"url": u})


@register("web_search", "用 DuckDuckGo 轻量端点检索网页标题与摘要（需能访问外网；内网不通时会明确报错）。", {
    "type": "object",
    "properties": {"query": {"type": "string"}, "top_k": {"type": "integer", "default": 5}},
    "required": ["query"],
}, risk="medium")
def tool_web_search(query: str, top_k: int = 5) -> ToolResult:
    import html
    import re
    import httpx
    q = (query or "").strip()
    if not q:
        return ToolResult("检索词不能为空", ok=False)
    try:
        r = httpx.get("https://html.duckduckgo.com/html/", params={"q": q}, timeout=15,
                      headers={"User-Agent": "Mozilla/5.0 SmallModelAgent/0.6"})
        if r.status_code >= 400:
            return ToolResult(f"搜索端点返回 HTTP {r.status_code}（内网可能无法访问外网）", ok=False)
        titles = re.findall(r'class="result__a"[^>]*>(.*?)</a>', r.text, re.S)
        snips = re.findall(r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>', r.text, re.S)
        clean = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
        items = []
        for i, t in enumerate(titles[:max(1, min(10, int(top_k)))]):
            items.append(f"{i + 1}. {clean(t)}\n   {clean(snips[i]) if i < len(snips) else ''}")
        if not items:
            return ToolResult("未解析到搜索结果（页面结构可能已变化）", ok=False)
        return ToolResult("\n".join(items), meta={"query": q, "hits": len(items)})
    except Exception as e:
        return ToolResult(f"联网检索失败：{e}（请检查网络或改用 web_fetch 直接抓取已知地址）", ok=False)


@register("doc_search", "在已加载文档中检索内容。keyword 支持多个关键词（空格分隔）；keyword 留空时返回文档大纲与内容概览，便于先浏览再精检索。当用户问题涉及文档内容时必须优先使用本工具，不要用 glob/read/bash 查找文档文件。", {
    "type": "object",
    "properties": {
        "doc_id": {"type": "string"}, "keyword": {"type": "string", "default": ""}, "top_k": {"type": "integer", "default": 5},
    },
    "required": ["doc_id"],
}, risk="low")
def tool_doc_search(doc_id: str, keyword: str = "", top_k: int = 5, registry: dict | None = None) -> ToolResult:
    registry = registry or {}
    ir: DocumentIR | None = registry.get(doc_id)
    if not ir:
        return ToolResult(f"文档 {doc_id} 未加载", ok=False)
    doc_name = _doc_display_name(doc_id)
    # 浏览模式：keyword 为空时给大纲 + 分块概览，让模型先建立全局认知再精检索
    if not str(keyword).strip():
        outline = "\n".join(f"- {o.title}" for o in ir.outline[:30])
        preview = "\n".join(
            f"[{b.ref}] ({b.type}) {b.content[:80].replace(chr(10), ' ')}"
            for b in ir.blocks[:20]
        )
        text = (
            f"《{doc_name}》共 {len(ir.blocks)} 块、约 {ir.total_tokens} token。\n"
            f"大纲：\n{outline or '（无结构化大纲）'}\n\n内容概览（前 20 块）：\n{preview}\n\n"
            "如需细节，请带上具体关键词再次调用 doc_search（多个关键词用空格分隔）。"
        )
        return ToolResult(text, meta={"doc_id": doc_id, "mode": "overview"})
    blocks = ir.search(keyword, top_k)
    if not blocks:
        return ToolResult(
            f"《{doc_name}》中未命中「{keyword}」。可换用同义词、拆分关键词（空格分隔多词），"
            "或 keyword 留空先浏览文档大纲。",
            meta={"doc_id": doc_id, "hits": 0},
        )
    # 每块截断，防止单个超大块撑爆检索结果
    parts = []
    for b in blocks:
        c = b.content if len(b.content) <= 1000 else b.content[:1000] + "…（本块已截断）"
        parts.append(f"[{b.ref}] {c}")
    return ToolResult("\n\n".join(parts), meta={"doc_id": doc_id, "hits": len(blocks)})


@register("ask_user", "向用户提问并等待答复（交互卡）。当需要用户做选择、确认是否采用某段内容、或补充无法从上下文推断的信息时使用。会把问题与选项展示在界面上，模型暂停直到用户答复。风险低，无需权限审批。", {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "要问用户的问题（简洁明确）"},
        "options": {"type": "array", "items": {"type": "string"},
                    "description": "预设选项文本（可为空数组 = 纯自由输入）"},
        "allow_input": {"type": "boolean", "description": "是否允许用户自由输入（默认 true）"},
        "context": {"type": "string", "description": "展示给用户的依据/原文片段（如知识库命中内容）"},
    },
    "required": ["question"],
}, risk="low")
def tool_ask_user(question: str, options: list | None = None,
                  allow_input: bool = True, context: str = "") -> ToolResult:
    """占位实现：真正的挂起-回传在 AgentLoop 内处理（需要 await 用户答复）。

    直接调用本函数说明运行环境没有交互通道，此时应明确告知模型不要假装问过用户。
    """
    return ToolResult("当前运行环境没有交互通道，ask_user 不可用；请直接给出你的方案。",
                      ok=False, code="interaction_unavailable")


# ---- Browser Agent：启动时注册 11 个 browser_* 工具 ----
try:
    from ..browser.tools import register_browser_tools
    register_browser_tools()
except Exception:
    # playwright 未安装/不可用时静默降级：模型自然不会看到 browser 工具
    pass


def get_tool_schemas(names: list[str] | None = None) -> list[dict]:
    """生成 OpenAI tools schema。"""
    result = []
    for name, spec in TOOL_DEFS.items():
        if names and name not in names:
            continue
        result.append({
            "type": "function",
            "function": {
                "name": name,
                "description": spec["description"],
                "parameters": spec["parameters"],
            },
        })
    return result


def execute_tool(name: str, args: dict, registry: dict | None = None) -> ToolResult:
    spec = TOOL_DEFS.get(name)
    if not spec:
        return ToolResult(f"未知工具：{name}", ok=False, code="unknown_tool")
    error = validate_tool_args(name, args, spec.get("parameters"))
    if error:
        return ToolResult(f"参数错误：{error}", ok=False, code="invalid_arguments")
    try:
        if name == "doc_search":
            return spec["handler"](registry=registry, **args)
        return spec["handler"](**args)
    except TypeError as e:
        return ToolResult(f"参数错误：{e}", ok=False, code="invalid_arguments")
    except Exception as e:
        return ToolResult(f"工具执行异常：{e}", ok=False, code="tool_error")


def tool_risk(name: str) -> str:
    return TOOL_DEFS.get(name, {}).get("risk", "unknown")
