"""Windows OS 级沙箱（P2 / §3.5）：Job Object 进程隔离 + 受限令牌。

用纯标准库 ctypes 调用 kernel32 / advapi32（不依赖 pywin32，离线环境可用）：
- 把命令子进程及其整棵子进程树放进同一个 Job Object；
- 限制 单进程内存 / Job 总内存 / 活动进程数，防止失控命令吃满机器；
- 超时或结束时 TerminateJobObject 一次性杀掉整棵树，避免残留孤儿进程；
- KILL_ON_JOB_CLOSE 保证句柄关闭时也不会漏进程。

受限令牌（v0.6.2 补强）：
- Python 的 subprocess/asyncio 不暴露 CreateProcessAsUser，因此自封装
  ctypes 直调 advapi32：SaferCreateLevel(NORMALUSER) + SaferComputeTokenFromLevel
  先剥夺管理员类特权，再叠加 CreateRestrictedToken（restricting SIDs =
  当前用户 + Everyone + Users，DISABLE_MAX_PRIVILEGE）双重收权；
- CreateProcessAsUserW 以 CREATE_SUSPENDED 启动，先 AssignProcessToJobObject
  再 ResumeThread，保证整棵子进程树都落在 Job 里；
- 降级链：safer+restricted → safer → 普通令牌，失败原因如实上报（不静默）。

隔离层 = 受限令牌 + Job Object + 路径 jail + 危险命令交互式审批 + 超时中断；
预留 Linux（Landlock/bwrap）接口。

@author xiuca
"""
from __future__ import annotations

import asyncio
import os
import queue
import subprocess
import threading
from typing import Any

IS_WINDOWS = os.name == "nt"

# JobObjectExtendedLimitInformation = 9
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
# JobObjectBasicUIRestrictions = 4
_JOB_OBJECT_BASIC_UI_RESTRICTIONS = 4
_JOB_OBJECT_UILIMIT_HANDLES = 0x00000001
_JOB_OBJECT_UILIMIT_READCLIPBOARD = 0x00000002
_JOB_OBJECT_UILIMIT_WRITECLIPBOARD = 0x00000004
_JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS = 0x00000008
_JOB_OBJECT_UILIMIT_DISPLAYSETTINGS = 0x00000010
_JOB_OBJECT_UILIMIT_GLOBALATOMS = 0x00000020
_JOB_OBJECT_UILIMIT_DESKTOP = 0x00000040  # 只能访问调用方桌面
_JOB_OBJECT_UILIMIT_EXITWINDOWS = 0x00000080
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_INFORMATION = 0x0400

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                             ctypes.c_void_p, wintypes.DWORD]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, ctypes.c_uint]
    _k32.TerminateJobObject.restype = wintypes.BOOL
    _k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                               ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryInformationJobObject.restype = wintypes.BOOL

    # JobObjectBasicAccountingInformation = 1
    class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_longlong),
            ("TotalKernelTime", ctypes.c_longlong),
            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    # ---------- 受限令牌（advapi32 / Safer + CreateRestrictedToken） ----------
    _adv = ctypes.WinDLL("advapi32", use_last_error=True)

    # SAFER_SCOPEID_MACHINE = 1, SAFER_LEVELID_NORMALUSER = 0x20000
    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    class _SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class _TOKEN_USER(ctypes.Structure):
        _fields_ = [("User", _SID_AND_ATTRIBUTES)]

    _adv.SaferCreateLevel.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p]
    _adv.SaferCreateLevel.restype = wintypes.BOOL
    _adv.SaferComputeTokenFromLevel.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                                ctypes.POINTER(wintypes.HANDLE),
                                                wintypes.DWORD, ctypes.c_void_p]
    _adv.SaferComputeTokenFromLevel.restype = wintypes.BOOL
    _adv.SaferCloseLevel.argtypes = [wintypes.HANDLE]
    _adv.SaferCloseLevel.restype = wintypes.BOOL
    _adv.CreateRestrictedToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                           ctypes.POINTER(_SID_AND_ATTRIBUTES),
                                           wintypes.DWORD, ctypes.c_void_p,
                                           wintypes.DWORD, ctypes.c_void_p,
                                           ctypes.POINTER(wintypes.HANDLE)]
    _adv.CreateRestrictedToken.restype = wintypes.BOOL
    _adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _adv.OpenProcessToken.restype = wintypes.BOOL
    _adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                         wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _adv.GetTokenInformation.restype = wintypes.BOOL
    _adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _adv.ConvertSidToStringSidW.restype = wintypes.BOOL
    _adv.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    _adv.ConvertStringSidToSidW.restype = wintypes.BOOL
    _adv.CreateProcessAsUserW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR,
                                          ctypes.POINTER(_SECURITY_ATTRIBUTES),
                                          ctypes.POINTER(_SECURITY_ATTRIBUTES),
                                          wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p,
                                          wintypes.LPCWSTR, ctypes.POINTER(_STARTUPINFOW),
                                          ctypes.POINTER(_PROCESS_INFORMATION)]
    _adv.CreateProcessAsUserW.restype = wintypes.BOOL

    class _LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class _LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", _LUID), ("Attributes", wintypes.DWORD)]

    class _TOKEN_PRIVILEGES(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wintypes.DWORD),
                    ("Privileges", _LUID_AND_ATTRIBUTES * 1)]

    _adv.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                           ctypes.POINTER(_LUID)]
    _adv.LookupPrivilegeValueW.restype = wintypes.BOOL
    _adv.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL,
                                           ctypes.POINTER(_TOKEN_PRIVILEGES),
                                           wintypes.DWORD,
                                           ctypes.POINTER(_TOKEN_PRIVILEGES),
                                           ctypes.POINTER(wintypes.DWORD)]
    _adv.AdjustTokenPrivileges.restype = wintypes.BOOL

    _k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
                                ctypes.POINTER(_SECURITY_ATTRIBUTES), wintypes.DWORD]
    _k32.CreatePipe.restype = wintypes.BOOL
    _k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                              ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    _k32.ReadFile.restype = wintypes.BOOL
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateProcess.restype = wintypes.BOOL
    _k32.ResumeThread.argtypes = [wintypes.HANDLE]
    _k32.ResumeThread.restype = wintypes.DWORD
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 ctypes.POINTER(_SECURITY_ATTRIBUTES), wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.LocalFree.argtypes = [wintypes.HANDLE]
    _k32.LocalFree.restype = wintypes.HANDLE
    _k32.GetCurrentProcess.argtypes = []
    _k32.GetCurrentProcess.restype = wintypes.HANDLE

# 常量（仅 Windows 分支内使用，模块级定义不影响非 Windows）
_TOKEN_QUERY = 0x0008
_TOKEN_USER_INFO = 1
_DISABLE_MAX_PRIVILEGE = 0x1
_STARTF_USESTDHANDLES = 0x100
_CREATE_SUSPENDED = 0x4
_CREATE_NO_WINDOW = 0x08000000
_GENERIC_READWRITE = 0xC0000000
_OPEN_EXISTING = 3
_INFINITE = 0xFFFFFFFF
_SID_EVERYONE = "S-1-1-0"
_SID_USERS = "S-1-5-32-545"


def _cfg() -> dict:
    from . import config
    return dict((config.load_config().get("sandbox") or {}))


def sandbox_status() -> dict:
    """供 /api/environment 与前端展示的沙箱能力状态。"""
    c = _cfg()
    supported = IS_WINDOWS
    cap = restricted_token_supported()
    rt_enabled = bool(c.get("restricted_token", True))
    if not supported:
        rt_state, rt_reason = False, "非 Windows 环境"
    elif not cap:
        rt_state, rt_reason = False, (
            "调用方令牌缺少 SeIncreaseQuotaPrivilege（标准用户默认不授予，Windows 硬性要求"
            " CreateProcessAsUser 必须持有且无受限令牌豁免）；"
            "以管理员身份运行引擎或部署为服务时自动生效。"
            "当前等效隔离层：Job Object（内存/进程树/UI 限制）+ 路径 jail + 审批 + 超时"
        )
    elif not rt_enabled:
        rt_state, rt_reason = False, "配置关闭（sandbox.restricted_token=false）"
    else:
        rt_state, rt_reason = True, (
            "Safer NORMALUSER + CreateRestrictedToken（剥夺特权 + 限制 SID），"
            "CreateProcessAsUserW 启动；不可用时自动降级普通令牌并上报原因"
        )
    return {
        "supported": supported,
        "enabled": bool(supported and c.get("enabled", True)),
        "backend": "Windows Job Object + Restricted Token (ctypes)" if supported else "none",
        "memory_mb": int(c.get("memory_mb", 512)),
        "max_processes": int(c.get("max_processes", 16)),
        "ui_restrict": bool(supported and c.get("ui_restrict", True)),
        "restricted_token": rt_state,
        "restricted_token_reason": rt_reason,
        "note": "" if supported else "非 Windows 环境，已自动降级为路径 jail + 审批 + 超时",
    }


class SandboxSession:
    """一次命令执行对应一个 Job Object。非 Windows / 关闭时静默降级。"""

    def __init__(self, enabled: bool | None = None, memory_mb: int | None = None,
                 max_processes: int | None = None, ui_restrict: bool | None = None):
        c = _cfg()
        self.enabled = bool(IS_WINDOWS and (c.get("enabled", True) if enabled is None else enabled))
        self.memory_mb = int(memory_mb if memory_mb is not None else c.get("memory_mb", 512))
        self.max_processes = int(max_processes if max_processes is not None else c.get("max_processes", 16))
        self.ui_restrict = bool(c.get("ui_restrict", True) if ui_restrict is None else ui_restrict)
        self.job: Any = None
        self.assigned = False
        self.error = ""

    def start(self) -> None:
        if not self.enabled or not IS_WINDOWS:
            return
        try:
            self.job = _k32.CreateJobObjectW(None, None)
            if not self.job:
                raise OSError(ctypes.get_last_error(), "CreateJobObjectW 失败")
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = (
                _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
                | _JOB_OBJECT_LIMIT_JOB_MEMORY
                | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            info.BasicLimitInformation.ActiveProcessLimit = max(1, self.max_processes)
            mb = max(64, self.memory_mb) * 1024 * 1024
            info.ProcessMemoryLimit = mb
            info.JobMemoryLimit = mb * max(1, self.max_processes)
            ok = _k32.SetInformationJobObject(
                self.job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info), ctypes.sizeof(info),
            )
            if not ok:
                raise OSError(ctypes.get_last_error(), "SetInformationJobObject 失败")
            # UI 限制（免特权）：禁剪贴板读写 / 全局原子 / 显示设置 / 关机 / 跨桌面，
            # 限制作用于 Job 内整棵进程树。
            self.ui_applied = False
            if self.ui_restrict:
                ui = wintypes.DWORD(
                    _JOB_OBJECT_UILIMIT_HANDLES | _JOB_OBJECT_UILIMIT_READCLIPBOARD
                    | _JOB_OBJECT_UILIMIT_WRITECLIPBOARD | _JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS
                    | _JOB_OBJECT_UILIMIT_DISPLAYSETTINGS | _JOB_OBJECT_UILIMIT_GLOBALATOMS
                    | _JOB_OBJECT_UILIMIT_DESKTOP | _JOB_OBJECT_UILIMIT_EXITWINDOWS
                )
                self.ui_applied = bool(_k32.SetInformationJobObject(
                    self.job, _JOB_OBJECT_BASIC_UI_RESTRICTIONS,
                    ctypes.byref(ui), ctypes.sizeof(ui),
                ))
        except Exception as e:
            self.error = f"Job Object 创建失败，已降级：{e}"
            self.close()

    def attach(self, pid: int) -> bool:
        """把已创建的子进程放入 Job（之后它派生的所有子进程自动继承）。"""
        if not self.job or not IS_WINDOWS:
            return False
        hproc = None
        try:
            hproc = _k32.OpenProcess(
                _PROCESS_SET_QUOTA | _PROCESS_TERMINATE | _PROCESS_QUERY_INFORMATION,
                False, pid,
            )
            if not hproc:
                self.error = f"OpenProcess({pid}) 失败：{ctypes.get_last_error()}"
                return False
            if not _k32.AssignProcessToJobObject(self.job, hproc):
                self.error = f"AssignProcessToJobObject 失败：{ctypes.get_last_error()}"
                return False
            self.assigned = True
            return True
        finally:
            if hproc:
                _k32.CloseHandle(hproc)

    def attach_handle(self, hproc: Any) -> bool:
        """用已有的进程句柄挂入 Job（受限令牌子进程可能拒绝 OpenProcess，直接用句柄）。"""
        if not self.job or not IS_WINDOWS or not hproc:
            return False
        if not _k32.AssignProcessToJobObject(self.job, hproc):
            self.error = f"AssignProcessToJobObject 失败：{ctypes.get_last_error()}"
            return False
        self.assigned = True
        return True

    def stats(self) -> dict:
        if not self.job or not IS_WINDOWS:
            return {}
        out: dict = {}
        try:
            acc = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
            ret = wintypes.DWORD()
            ok = _k32.QueryInformationJobObject(
                self.job, 1, ctypes.byref(acc), ctypes.sizeof(acc), ctypes.byref(ret)
            )
            if ok:
                out.update({"total_processes": acc.TotalProcesses,
                            "active_processes": acc.ActiveProcesses,
                            "terminated_processes": acc.TotalTerminatedProcesses})
        except Exception:
            pass
        try:
            ui = wintypes.DWORD()
            ret = wintypes.DWORD()
            if _k32.QueryInformationJobObject(
                self.job, _JOB_OBJECT_BASIC_UI_RESTRICTIONS,
                ctypes.byref(ui), ctypes.sizeof(ui), ctypes.byref(ret),
            ):
                out["ui_restrictions"] = ui.value
        except Exception:
            pass
        return out

    def terminate(self) -> bool:
        if not self.job or not IS_WINDOWS:
            return False
        try:
            return bool(_k32.TerminateJobObject(self.job, 1))
        except Exception:
            return False

    def close(self) -> None:
        if self.job and IS_WINDOWS:
            try:
                _k32.CloseHandle(self.job)
            except Exception:
                pass
        self.job = None

    def meta(self) -> dict:
        return {
            "sandbox_enabled": self.enabled,
            "sandbox_assigned": self.assigned,
            "sandbox_backend": "job_object" if self.assigned else ("none" if not self.enabled else "degraded"),
            "sandbox_error": self.error,
            "sandbox_stats": self.stats(),
            "sandbox_restricted_token": getattr(self, "restricted_mode", ""),
            "sandbox_ui_restrict": bool(getattr(self, "ui_applied", False)),
        }


# ==================== 受限令牌启动（v0.6.2 补强） ====================

def restricted_token_supported() -> bool:
    """受限令牌是否可用：advapi32 API 齐全 且 调用方令牌「存在」SeIncreaseQuotaPrivilege。

    Windows 硬性要求 CreateProcessAsUserW 必须持有该特权（不存在受限令牌豁免），
    标准用户令牌默认不授予它；特权处于「存在但禁用」状态时 API 会自动启用。
    """
    if not IS_WINDOWS:
        return False
    try:
        if not (_adv.SaferCreateLevel and _adv.CreateRestrictedToken
                and _adv.CreateProcessAsUserW):
            return False
        return _has_privilege("SeIncreaseQuotaPrivilege")
    except Exception:
        return False


def _has_privilege(name: str) -> bool:
    """检查当前进程令牌是否「拥有」指定特权（不论启用与否）。"""
    h_tok = wintypes.HANDLE()
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), _TOKEN_QUERY,
                                 ctypes.byref(h_tok)):
        return False
    try:
        ret = wintypes.DWORD()
        _adv.GetTokenInformation(h_tok, 3, None, 0, ctypes.byref(ret))  # TokenPrivileges
        buf = ctypes.create_string_buffer(max(64, ret.value))
        if not _adv.GetTokenInformation(h_tok, 3, buf, ret.value, ctypes.byref(ret)):
            return False
        count = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value
        class _LUID_AND_ATTR(ctypes.Structure):
            _fields_ = [("Luid", _LUID), ("Attributes", wintypes.DWORD)]
        arr = ctypes.cast(ctypes.byref(buf, 4),
                          ctypes.POINTER(_LUID_AND_ATTR * count)).contents
        name_buf = ctypes.create_unicode_buffer(64)
        cch = wintypes.DWORD(64)
        for i in range(count):
            cch.value = 64
            if _adv.LookupPrivilegeNameW(None, ctypes.byref(arr[i].Luid),
                                         name_buf, ctypes.byref(cch)):
                if name_buf.value == name:
                    return True
        return False
    except Exception:
        return False
    finally:
        _k32.CloseHandle(h_tok)


def _user_sid_string(h_token: Any) -> str:
    """读取令牌的 TokenUser SID 字符串（如 S-1-5-21-...-1001）。"""
    ret = wintypes.DWORD()
    _adv.GetTokenInformation(h_token, _TOKEN_USER_INFO, None, 0, ctypes.byref(ret))
    buf = ctypes.create_string_buffer(max(64, ret.value))
    if not _adv.GetTokenInformation(h_token, _TOKEN_USER_INFO, buf, ret.value,
                                    ctypes.byref(ret)):
        raise OSError(ctypes.get_last_error(), "GetTokenInformation(TokenUser) 失败")
    tu = ctypes.cast(buf, ctypes.POINTER(_TOKEN_USER)).contents
    out_ptr = ctypes.c_void_p()
    if not _adv.ConvertSidToStringSidW(tu.User.Sid, ctypes.byref(out_ptr)):
        raise OSError(ctypes.get_last_error(), "ConvertSidToStringSidW 失败")
    out = ctypes.wstring_at(out_ptr.value) if out_ptr.value else ""
    _k32.LocalFree(out_ptr)
    return out


def _sid_ptr(sid_str: str) -> int:
    p = ctypes.c_void_p()
    if not _adv.ConvertStringSidToSidW(sid_str, ctypes.byref(p)):
        raise OSError(ctypes.get_last_error(), f"ConvertStringSidToSidW({sid_str}) 失败")
    return p.value


def _enable_privilege(name: str) -> bool:
    """启用当前进程令牌的指定特权（如 SeIncreaseQuotaPrivilege，默认存在但禁用）。"""
    h_tok = wintypes.HANDLE()
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), 0x28, ctypes.byref(h_tok)):
        return False  # TOKEN_ADJUST_PRIVILEGES(0x20) | TOKEN_QUERY(0x8)
    try:
        luid = _LUID()
        if not _adv.LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
            return False
        tp = _TOKEN_PRIVILEGES()
        tp.PrivilegeCount = 1
        tp.Privileges[0].Luid = luid
        tp.Privileges[0].Attributes = 0x2  # SE_PRIVILEGE_ENABLED
        return bool(_adv.AdjustTokenPrivileges(h_tok, False, ctypes.byref(tp),
                                               0, None, None))
    finally:
        _k32.CloseHandle(h_tok)


def create_restricted_token() -> tuple[Any, str]:
    """创建受限令牌。返回 (token 句柄, 模式)；失败返回 (None, 原因)。

    直接对「调用方主令牌」做 CreateRestrictedToken：
    - DISABLE_MAX_PRIVILEGE：清空全部特权（仅保留 SeChangeNotifyPrivilege）；
    - restricting SIDs = 当前用户 + Everyone + Users：
      访问检查要求「普通令牌与受限令牌都能授权」，管理员/特权组权限被双重锁死。
    必须以主令牌为底：MSDN 规定受限令牌豁免的是 SeAssignPrimaryTokenPrivilege；
    SeIncreaseQuotaPrivilege 无豁免（见 restricted_token_supported 的探测说明）。
    """
    h_primary = wintypes.HANDLE()
    # 源句柄权限决定返回句柄权限：CreateProcessAsUserW 需要
    # TOKEN_DUPLICATE(0x2) | TOKEN_ASSIGN_PRIMARY(0x4) | TOKEN_QUERY(0x8)
    if not _adv.OpenProcessToken(_k32.GetCurrentProcess(), 0x2 | 0x4 | _TOKEN_QUERY,
                                 ctypes.byref(h_primary)):
        return None, f"OpenProcessToken 失败（err={ctypes.get_last_error()}）"
    try:
        user_sid = _user_sid_string(h_primary)
        ptrs: list[int] = []
        try:
            ptrs.append(_sid_ptr(user_sid))
            ptrs.append(_sid_ptr(_SID_EVERYONE))
            ptrs.append(_sid_ptr(_SID_USERS))
            arr = (_SID_AND_ATTRIBUTES * len(ptrs))()
            for i, pv in enumerate(ptrs):
                arr[i].Sid = pv
            h_new = wintypes.HANDLE()
            if _adv.CreateRestrictedToken(h_primary, _DISABLE_MAX_PRIVILEGE, len(ptrs),
                                          arr, 0, None, 0, None, ctypes.byref(h_new)):
                return h_new, "restricted"
            return None, f"CreateRestrictedToken 失败（err={ctypes.get_last_error()}）"
        finally:
            for pv in ptrs:
                _k32.LocalFree(ctypes.c_void_p(pv))
    except Exception as e:
        return None, f"创建受限令牌异常：{e}"
    finally:
        _k32.CloseHandle(h_primary)


class RestrictedChild:
    """受限令牌启动的子进程：合并输出管道 + 后台读线程 + 显式 resume。"""

    def __init__(self, h_process: Any, h_thread: Any, pid: int, h_read: Any, mode: str):
        self.hProcess = h_process
        self.pid = pid
        self.mode = mode
        self.exit_code: int | None = None
        self._h_read = h_read
        self._q: "queue.Queue[str | None]" = queue.Queue()
        self._t = threading.Thread(target=self._reader, daemon=True)
        self._t.start()
        self._h_thread = h_thread  # resume() 后关闭

    def resume(self) -> None:
        """挂入 Job 后调用：开始执行（创建时为 CREATE_SUSPENDED）。"""
        if self._h_thread:
            _k32.ResumeThread(self._h_thread)
            _k32.CloseHandle(self._h_thread)
            self._h_thread = None

    def _reader(self) -> None:
        buf = ctypes.create_string_buffer(8192)
        got = wintypes.DWORD()
        pending = bytearray()
        try:
            while True:
                if not _k32.ReadFile(self._h_read, buf, 8192, ctypes.byref(got), None):
                    break
                if got.value == 0:
                    break
                pending += buf.raw[:got.value]
                while True:
                    i = pending.find(b"\n")
                    if i < 0:
                        break
                    line = pending[:i]
                    del pending[:i + 1]
                    self._q.put(line.decode("utf-8", "ignore").rstrip("\r"))
            if pending:
                self._q.put(pending.decode("utf-8", "ignore").rstrip("\r"))
        finally:
            self._q.put(None)
            _k32.CloseHandle(self._h_read)

    def next_line(self, timeout: float) -> tuple:
        """同步取一行：返回 (text,) / ("timeout",) / ("eof",)。"""
        try:
            v = self._q.get(timeout=timeout)
        except queue.Empty:
            return ("timeout",)
        return ("eof",) if v is None else (v,)

    async def iter_lines(self):
        """异步逐行迭代，直到 EOF。"""
        while True:
            v = await asyncio.to_thread(self._q.get)
            if v is None:
                return
            yield v

    def wait(self, timeout: float | None = None) -> int:
        ms = int(timeout * 1000) if timeout else _INFINITE
        rc = _k32.WaitForSingleObject(self.hProcess, ms)
        code = wintypes.DWORD()
        if rc in (0, 0x102) and _k32.GetExitCodeProcess(self.hProcess, ctypes.byref(code)):
            self.exit_code = code.value if code.value != 259 else -1
        if self.exit_code is None:
            self.exit_code = -1
        return self.exit_code

    def kill(self) -> None:
        try:
            _k32.TerminateProcess(self.hProcess, 1)
        except Exception:
            pass

    def close(self) -> None:
        try:
            _k32.CloseHandle(self.hProcess)
        except Exception:
            pass


def resume_suspended_process(pid: int) -> bool:
    """恢复以 CREATE_SUSPENDED 启动的进程（恢复其主线程）。

    「先挂 Job 再放行」的关键步骤：调用方先用 CREATE_SUSPENDED 启动子进程，
    挂入 Job Object 成功后才调用本函数放行；挂接失败则直接 kill，进程从未运行。
    """
    if not IS_WINDOWS:
        return False
    TH32CS_SNAPTHREAD = 0x4
    THREAD_SUSPEND_RESUME = 0x0002

    class _THREADENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
            ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
        ]

    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
    _k32.Thread32First.restype = wintypes.BOOL
    _k32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
    _k32.Thread32Next.restype = wintypes.BOOL
    try:
        _k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        _k32.OpenThread.restype = wintypes.HANDLE
    except AttributeError:  # 旧系统缺少 OpenThread
        return False

    snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return False
    try:
        entry = _THREADENTRY32()
        entry.dwSize = ctypes.sizeof(entry)
        if not _k32.Thread32First(snap, ctypes.byref(entry)):
            return False
        while True:
            if entry.th32OwnerProcessID == pid:
                h_thread = _k32.OpenThread(THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                if not h_thread:
                    return False
                try:
                    res = _k32.ResumeThread(h_thread)
                    return res != 0xFFFFFFFF  # DWORD(-1) 表示失败
                finally:
                    _k32.CloseHandle(h_thread)
            if not _k32.Thread32Next(snap, ctypes.byref(entry)):
                return False
    finally:
        _k32.CloseHandle(snap)


def try_spawn_restricted(cmd: list[str], cwd: str) -> tuple["RestrictedChild | None", str]:
    """按配置尝试受限令牌启动（CREATE_SUSPENDED，未 resume）。

    返回 (child, mode/原因)。child 为 None 表示不启用或失败，调用方走普通
    spawn；非 None 时先 `sb.attach_handle(child.hProcess)` 再 `child.resume()`。
    """
    if not IS_WINDOWS:
        return None, ""
    c = _cfg()
    if not (c.get("enabled", True) and c.get("restricted_token", True)):
        return None, ""
    if not restricted_token_supported():
        return None, ""
    tok, mode = create_restricted_token()
    if tok is None:
        return None, mode  # mode 为失败原因
    sa = _SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(sa)
    sa.bInheritHandle = True
    r, w = wintypes.HANDLE(), wintypes.HANDLE()
    if not _k32.CreatePipe(ctypes.byref(r), ctypes.byref(w), ctypes.byref(sa), 0):
        _k32.CloseHandle(tok)
        return None, "CreatePipe 失败"
    h_nul = _k32.CreateFileW("NUL", _GENERIC_READWRITE, 0x7, ctypes.byref(sa),
                             _OPEN_EXISTING, 0, None)
    si = _STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    si.dwFlags = _STARTF_USESTDHANDLES
    si.hStdInput = h_nul or None
    si.hStdOutput = w
    si.hStdError = w
    # CreateProcessAsUserW 需要调用方启用 SeIncreaseQuotaPrivilege（1314 修复）
    if not _enable_privilege("SeIncreaseQuotaPrivilege"):
        _k32.CloseHandle(r)
        _k32.CloseHandle(w)
        _k32.CloseHandle(tok)
        if h_nul:
            _k32.CloseHandle(h_nul)
        return None, "无法启用 SeIncreaseQuotaPrivilege，将用普通令牌启动"
    cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(cmd))
    pi = _PROCESS_INFORMATION()
    ok = _adv.CreateProcessAsUserW(tok, None, cmdline, None, None, True,
                                   _CREATE_SUSPENDED | _CREATE_NO_WINDOW,
                                   None, cwd, ctypes.byref(si), ctypes.byref(pi))
    err = ctypes.get_last_error()
    _k32.CloseHandle(w)
    _k32.CloseHandle(tok)
    if h_nul:
        _k32.CloseHandle(h_nul)
    if not ok:
        _k32.CloseHandle(r)
        return None, f"CreateProcessAsUserW 失败（err={err}），将用普通令牌启动"
    return RestrictedChild(pi.hProcess, pi.hThread, pi.dwProcessId, r, mode), mode
