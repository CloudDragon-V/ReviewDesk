"""极端测试的 Windows Job Object 资源上限；创建挂起进程，先限额再执行。

只负责资源限制，不替代业务源码审计、文件/网络隔离。
"""
import ctypes
from ctypes import wintypes
import os
import subprocess
import time


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong), ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", BASIC_LIMIT), ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG), ("dwFlags", wintypes.DWORD)]


def _kernel():
    if os.name != "nt":
        raise RuntimeError("此资源执行器只验证过Windows；不能静默降级为无限制执行")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
        "SetInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        "QueryInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p], wintypes.BOOL),
        "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
        "CreateToolhelp32Snapshot": ([wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE),
        "Thread32First": ([wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)], wintypes.BOOL),
        "Thread32Next": ([wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)], wintypes.BOOL),
        "OpenThread": ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        "ResumeThread": ([wintypes.HANDLE], wintypes.DWORD),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = arguments, result
    return kernel


def _check(ok, action):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error(), action)


def _resume_initial_thread(kernel, pid):
    snapshot = kernel.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD
    _check(snapshot and snapshot != ctypes.c_void_p(-1).value, "thread snapshot")
    try:
        entry = THREADENTRY32()
        entry.dwSize = ctypes.sizeof(entry)
        found = kernel.Thread32First(snapshot, ctypes.byref(entry))
        while found:
            if entry.th32OwnerProcessID == pid:
                thread = kernel.OpenThread(2, False, entry.th32ThreadID)  # THREAD_SUSPEND_RESUME
                _check(thread, "open suspended thread")
                try:
                    previous = kernel.ResumeThread(thread)
                    _check(previous != 0xFFFFFFFF and previous >= 1, "resume constrained thread")
                    return
                finally:
                    kernel.CloseHandle(thread)
            found = kernel.Thread32Next(snapshot, ctypes.byref(entry))
        raise RuntimeError("没有找到挂起进程的初始线程；未执行探针")
    finally:
        kernel.CloseHandle(snapshot)


def bounded_run(args, *, cwd=None, env=None, timeout=8, memory_mb=256,
                capture_output=True, text=True, encoding="utf-8", errors="replace"):
    """返回CompletedProcess附加resource_limits，超时抛TimeoutExpired并杀死整个job。

    最多两个进程（兼容Windows venv启动器）、全job提交内存有统一上限；限额失败拒绝运行。
    调用方需限制正常输出量；本项目业务检查器已有16KiB stdout/stderr上限。
    """
    if not 1 <= timeout <= 30 or not 64 <= memory_mb <= 512 or not capture_output:
        raise ValueError("极端探针要求1–30秒、64–512MiB并捕获输出")
    kernel = _kernel()
    job = kernel.CreateJobObjectW(None, None)
    _check(job, "create resource job")
    process = None
    started = time.monotonic()
    try:
        limits = EXTENDED_LIMIT()
        # PROCESS_TIME | ACTIVE_PROCESS | PROCESS_MEMORY | JOB_MEMORY | KILL_ON_JOB_CLOSE
        limits.BasicLimitInformation.LimitFlags = 0x2 | 0x8 | 0x100 | 0x200 | 0x2000
        limits.BasicLimitInformation.PerProcessUserTimeLimit = int(timeout * 10_000_000)
        limits.BasicLimitInformation.ActiveProcessLimit = 2
        limits.ProcessMemoryLimit = limits.JobMemoryLimit = memory_mb * 1024 * 1024
        _check(kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)), "set job limits")
        process = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=text, encoding=encoding, errors=errors,
            creationflags=subprocess.CREATE_NO_WINDOW | 0x4)  # CREATE_SUSPENDED
        _check(kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(process._handle))), "assign suspended child to job")
        _resume_initial_thread(kernel, process.pid)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kernel.TerminateJobObject(job, 0xEE01)
            stdout, stderr = process.communicate(timeout=5)
            raise subprocess.TimeoutExpired(args, timeout, output=stdout, stderr=stderr) from None
        measured = EXTENDED_LIMIT()
        _check(kernel.QueryInformationJobObject(job, 9, ctypes.byref(measured), ctypes.sizeof(measured), None), "query job usage")
        result = subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        result.resource_limits = {"enforced": True, "method": "Windows Job Object before thread resume",
            "memory_limit_mb": memory_mb, "wall_timeout_seconds": timeout, "active_process_limit": 2,
            "peak_committed_bytes": measured.PeakJobMemoryUsed, "wall_seconds": round(time.monotonic()-started, 6)}
        return result
    finally:
        if process is not None and process.poll() is None:
            kernel.TerminateJobObject(job, 0xEE02)
            process.kill()  # also covers failure before job assignment
            process.wait(timeout=5)
        kernel.CloseHandle(job)


def run_checks_limited(files, checks, timeout=8, memory_mb=256):
    """复用既有AST/审计hook，额外施加内核资源上限；不改其业务判定。

    只能串行调用；线程内不并发使用这个临时替换。
    """
    import run_generation_business_checks as business
    from unittest.mock import patch
    resources = []

    def constrained(*args, **kwargs):
        result = bounded_run(*args, **kwargs, memory_mb=memory_mb)
        resources.append(result.resource_limits)
        return result

    with patch.object(business.subprocess, "run", constrained):
        result = business.run_checks(files, checks, timeout=timeout)
    result["resource_limits"] = {"method": "Windows Job Object", "memory_limit_mb": memory_mb,
        "wall_timeout_seconds": timeout, "active_process_limit": 2, "completed_processes": resources}
    return result
