"""全局配置：环境变量 + 本地 config.json 覆盖。

单用户本地工具，配置尽量简单；所有路径默认相对项目根目录。
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from contextvars import ContextVar
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if getattr(sys, "frozen", False):
    # PyInstaller 打包后 __file__ 落在 _internal 内部，数据目录改为 exe 旁边，
    # 保证安装版可写、升级不丢配置（engine.exe 同级的 data/）。
    ROOT = Path(sys.executable).resolve().parent
DATA_DIR = ROOT / "data"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "agent.db"
DOCS_DIR = DATA_DIR / "docs"
WORKSPACE_DIR = DATA_DIR / "workspace"
SESSIONS_DIR = DATA_DIR / "sessions"
CALIBRATION_PATH = DATA_DIR / "budget_calibration.json"
SPILLS_DIR = DATA_DIR / "spills"
API_TOKEN_PATH = DATA_DIR / "engine_token"

DEFAULTS: dict[str, Any] = {
    # 模型端点：llama.cpp server 默认地址，OpenAI 兼容协议
    "model": {
        "base_url": "http://127.0.0.1:8080/v1",
        "api_key": "local",
        "model_id": "qwen3.5-4b-Q4_K_M",
        "context_window": 32768,
        "provider": "llamacpp",  # llamacpp | ollama | openai_compatible
        "request_timeout": 600,
        # 推理模式：auto | off | on
        "reasoning": "off",
        # 双模式：auto | small | large
        "context_mode": "auto",
        # 小模型上下文预算（超过则触发裁剪/分步）
        "small_model_budget": 16000,
        # 判定为大模型的上下文窗口阈值
        "large_model_threshold": 65536,
    },
    "server": {"host": "127.0.0.1", "port": 8765},
    # 单次运行限制：model_timeout=0 表示跟随模型 request_timeout 并额外留 5 秒。
    # max_steps=0 表示单次任务不限制推理步数（仅受连续失败 3 次保护约束）。
    "runtime": {
        "model_timeout": 0,
        "tool_timeout": 60,
        "max_tokens": None,
        "max_steps": 0,
        # 超过该字符数的工具结果转存文件，模型与 SSE 只接收头尾预览。
        "tool_output_spill_chars": 24000,
    },
    "permission": {
        "preset": "workspace_write",  # readonly | workspace_write | full_access
        # 高风险操作（bash / 删除 / 工作区外写入）不再直接拒绝，而是弹交互式确认，
        # 用户批准后才真正执行。关闭则按旧行为自动放行（仅建议完全可信环境）。
        "confirm_high_risk": True,
        # 中风险写操作（write / edit）是否也弹确认；默认自动放行，避免频繁打扰。
        "confirm_medium_risk": False,
        # 等待用户确认的秒数，超时按「拒绝」处理，避免 SSE 流永久挂起。
        "confirm_timeout": 180,
        # per-tool 权限矩阵 + 通配符（OpenCode 同款）。按顺序匹配，首个命中生效；
        # 例：[{"tool":"mcp_*","decision":"ask"},{"tool":"bash","decision":"deny"}]
        # decision ∈ allow | ask | deny；deny 为硬规则，不可被用户批准覆盖。
        "rules": [],
    },
    # Windows OS 级沙箱：Job Object 限制内存/进程数并统一回收整棵子进程树；
    # restricted_token：Safer + CreateRestrictedToken 收权后以受限令牌启动命令。
    "sandbox": {
        "enabled": True,          # 非 Windows 自动降级
        "memory_mb": 512,         # 单进程内存上限
        "max_processes": 16,      # 同一次命令最多活动进程数
        "restricted_token": True, # 受限令牌（需 SeIncreaseQuotaPrivilege，缺失时自动降级并上报）
        "ui_restrict": True,      # Job UI 限制：禁剪贴板/全局原子/显示设置/关机（免特权）
    },
    # 工作区：Agent 的"项目根目录"，文件工具以此解析相对路径并做越界拦截。
    # 用户可在设置中心改成任意本机文件夹（如 D:\code\myproject）；留空则用默认 data/workspace。
    "workspace": {
        "dir": "",  # 空 = 使用默认 WORKSPACE_DIR
        "shell": "auto",  # auto | powershell | cmd | bash | sh
    },
    # 多模型配置档案：本地小模型 / 联网大模型可分别保存，一键切换。
    # 每个档案结构：{"name": str, "model": {...同 model 段...}}
    "model_profiles": {},
    "active_profile": "local",
    # 个人样式偏好（前端设置中心实时应用）
    "ui": {
        "theme": "light",           # light | dark | sepia
        "accent": "blue",           # blue | purple | green | orange
        "font_scale": 100,          # 90 - 120 (%)
        "density": "comfortable",   # compact | comfortable | spacious
        "sidebar_width": 248,
        "panel_width": 400,         # 右侧产物面板宽度（可拖动改宽，持久化）
        "send_with": "enter",       # enter | ctrl_enter
        "show_budget": True,
    },
    # 用户手动补充的个人画像（自动部分由 userprofile 从使用记录统计）
    "persona": {
        "name": "",
        "role": "",
        "domain": "",
        "tasks": "",
        "style": "",
        "notes": "",
        "avatar": "",  # 头像：emoji 字符串或 data:image/... base64
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    if CONFIG_PATH.exists():
        try:
            user_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            cfg = _deep_merge(cfg, user_cfg)
        except json.JSONDecodeError:
            # 配置损坏时保留现场备份，避免静默回退默认后用户无从排查
            try:
                CONFIG_PATH.with_suffix(".json.corrupt").write_bytes(CONFIG_PATH.read_bytes())
            except OSError:
                pass
        except OSError:
            pass
    # 环境变量覆盖
    if url := os.getenv("AGENT_BASE_URL"):
        cfg["model"]["base_url"] = url
    if key := os.getenv("AGENT_API_KEY"):
        cfg["model"]["api_key"] = key
    if mid := os.getenv("AGENT_MODEL_ID"):
        cfg["model"]["model_id"] = mid
    return cfg


# 当前请求绑定的任务工作区（R1）：chat 处理器按任务切换，
# 所有文件工具的 cwd / 路径 jail 自动跟随，无需逐个改调用点。
# ContextVar 保证并发请求互不串扰。
_active_workspace: ContextVar[str] = ContextVar("active_workspace", default="")


def set_active_workspace(value: str):
    """绑定本次请求的任务工作区，返回 token 供 reset_active_workspace 恢复。"""
    return _active_workspace.set(str(value or "").strip())


def reset_active_workspace(token) -> None:
    _active_workspace.reset(token)


def get_workspace_dir() -> Path:
    """当前工作区目录：任务级覆盖 > 配置 workspace.dir > 内置 data/workspace。"""
    override = _active_workspace.get().strip()
    if override:
        p = Path(override).expanduser()
        if p.is_absolute():
            try:
                return p.resolve()
            except OSError:
                return p
    configured = str((load_config().get("workspace") or {}).get("dir") or "").strip()
    if not configured:
        return WORKSPACE_DIR
    p = Path(configured).expanduser()
    if not p.is_absolute():
        p = ROOT / p
    try:
        p = p.resolve()
    except OSError:
        pass
    return p


def get_shell() -> str:
    """当前 shell 选择：auto 时按操作系统返回，否则返回配置指定值。"""
    choice = str((load_config().get("workspace") or {}).get("shell") or "auto").lower()
    if choice != "auto":
        return choice
    if os.name == "nt":
        return "powershell"
    return "bash"


def save_config(patch: dict[str, Any], replace: set[str] | None = None) -> dict[str, Any]:
    """合并写入配置。

    replace 中的顶层键使用「整体替换」而非深度合并——删除 model_profiles 里的档案时
    必须整体替换，否则被删掉的档案会被旧值合并回来。
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    current = load_config()
    replace = replace or set()
    # 所有键都先走深度合并（ui / persona / model_profiles 等 dict 设置依赖它）。
    current = _deep_merge(current, patch)
    # _deep_merge 对 dict 总会递归合并；replace 的键需在合并后强制整体覆盖，
    # 否则「删除档案」会被旧值合并回来。
    for k in replace:
        if k in patch:
            current[k] = patch[k]
    # 原子写：先写临时文件再 os.replace，避免写入中途崩溃/断电导致 config.json 损坏
    payload = json.dumps(current, ensure_ascii=False, indent=2)
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)
    return current


def get_api_token() -> str:
    """读取持久桌面令牌；首次使用时生成，重启后保持前端凭据有效。"""
    if not API_TOKEN_PATH.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(32)
        try:
            fd = os.open(API_TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(token)
        except FileExistsError:
            pass
    try:
        return API_TOKEN_PATH.read_text(encoding="ascii").strip()
    except OSError:
        return secrets.token_urlsafe(32)


def ensure_dirs() -> None:
    for d in (DATA_DIR, DOCS_DIR, WORKSPACE_DIR, SESSIONS_DIR, SPILLS_DIR):
        d.mkdir(parents=True, exist_ok=True)
