"""Own a child process tree; this controls lifetime, not filesystem permissions."""
import ctypes
from contextlib import ExitStack
import os
import signal
import subprocess
import sys
import threading

_DLL_LAUNCH_LOCK = threading.Lock()
CREATE_SUSPENDED = 0x00000004


def _resume_initial_thread(process: subprocess.Popen) -> None:
    """Resume the one initial thread only after its process belongs to our job."""
    from ctypes import wintypes

    class ThreadEntry(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD),
                    ('thread_id', wintypes.DWORD), ('owner_pid', wintypes.DWORD),
                    ('base_priority', wintypes.LONG), ('delta_priority', wintypes.LONG),
                    ('flags', wintypes.DWORD)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for name in ('Thread32First', 'Thread32Next'):
        function = getattr(kernel, name)
        function.argtypes = (wintypes.HANDLE, ctypes.POINTER(ThreadEntry))
        function.restype = wintypes.BOOL
    kernel.OpenThread.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenThread.restype = wintypes.HANDLE
    kernel.ResumeThread.argtypes = (wintypes.HANDLE,)
    kernel.ResumeThread.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    snapshot = kernel.CreateToolhelp32Snapshot(0x4, 0)  # TH32CS_SNAPTHREAD
    if snapshot == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), '无法读取运行进程的初始线程。')
    thread_ids = []
    try:
        entry = ThreadEntry()
        entry.size = ctypes.sizeof(entry)
        success = kernel.Thread32First(snapshot, ctypes.byref(entry))
        while success:
            if entry.owner_pid == process.pid:
                thread_ids.append(entry.thread_id)
            entry.size = ctypes.sizeof(entry)
            success = kernel.Thread32Next(snapshot, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise OSError(ctypes.get_last_error(), '无法完整读取运行进程线程。')
    finally:
        kernel.CloseHandle(snapshot)
    if len(thread_ids) != 1:
        raise OSError('无法确认唯一的挂起初始线程，运行未开始。')
    handle = kernel.OpenThread(0x2, False, thread_ids[0])  # THREAD_SUSPEND_RESUME
    if not handle:
        raise OSError(ctypes.get_last_error(), '无法打开运行进程的初始线程。')
    try:
        if kernel.ResumeThread(handle) != 1:
            raise OSError(ctypes.get_last_error(), '无法恢复运行进程的初始线程。')
    finally:
        kernel.CloseHandle(handle)


class ProcessTree:
    """Attach before sending the bootstrap handshake; never run without ownership."""

    def __init__(self, process: subprocess.Popen, *, limited: bool = False):
        self.process = process
        self._lock = threading.Lock()
        self._handle = None
        self._kernel = None
        if os.name != 'nt':
            return
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                        ('flags', wintypes.DWORD), ('minimum_working_set', ctypes.c_size_t),
                        ('maximum_working_set', ctypes.c_size_t), ('active_processes', wintypes.DWORD),
                        ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                        ('scheduling', wintypes.DWORD)]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ('read_operations', 'write_operations', 'other_operations',
                         'read_bytes', 'write_bytes', 'other_bytes')]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [('basic', BasicLimits), ('io', IoCounters),
                        ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                        ('peak_process_memory', ctypes.c_size_t), ('peak_job_memory', ctypes.c_size_t)]

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        kernel.SetInformationJobObject.restype = wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel.TerminateJobObject.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), '无法创建运行进程组。')
        try:
            limits = ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if limited:
                # Limit the entire disposable check, including any descendants it starts.
                limits.basic.flags |= 0x0008 | 0x0200  # ACTIVE_PROCESS | JOB_MEMORY
                limits.basic.active_processes = 8
                limits.job_memory = 512 * 1024 * 1024
            if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise OSError(ctypes.get_last_error(), '无法设置运行进程组。')
            if not kernel.AssignProcessToJobObject(handle, wintypes.HANDLE(int(process._handle))):
                raise OSError(ctypes.get_last_error(), '无法接管运行进程组。')
        except BaseException:
            kernel.CloseHandle(handle)
            raise
        self._handle, self._kernel = handle, kernel

    def terminate(self) -> None:
        """Terminate this tree, including descendants that outlive the entry script."""
        with self._lock:
            if os.name == 'nt':
                if self._handle and not self._kernel.TerminateJobObject(self._handle, 1):
                    # Closing the last owned handle also kills all associated processes.
                    handle, self._handle = self._handle, None
                    if not self._kernel.CloseHandle(handle):
                        raise OSError(ctypes.get_last_error(), '无法停止运行进程组。')
            else:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def close(self) -> None:
        """Release ownership only after terminating remaining descendants."""
        if os.name != 'nt':
            self.terminate()
            return
        with self._lock:
            if self._handle:
                handle, self._handle = self._handle, None
                if not self._kernel.CloseHandle(handle):
                    raise OSError(ctypes.get_last_error(), '无法释放运行进程组。')


def spawn_owned(command: list[str], *, cwd: str, env: dict[str, str],
                limited: bool = False) -> tuple[subprocess.Popen, ProcessTree]:
    """The command must wait for a stdin handshake before executing user code."""
    # PyInstaller changes the process-wide DLL directory. Do not make an
    # independently installed interpreter load ReviewDesk's bundled DLLs.
    process, tree = None, None
    try:
        with _DLL_LAUNCH_LOCK:
            kernel, previous = None, None
            if os.name == 'nt' and getattr(sys, 'frozen', False):
                from ctypes import wintypes
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.GetDllDirectoryW.argtypes = (wintypes.DWORD, wintypes.LPWSTR)
                kernel.GetDllDirectoryW.restype = wintypes.DWORD
                kernel.SetDllDirectoryW.argtypes = (wintypes.LPCWSTR,)
                kernel.SetDllDirectoryW.restype = wintypes.BOOL
                buffer = ctypes.create_unicode_buffer(32768)
                length = kernel.GetDllDirectoryW(len(buffer), buffer)
                if length >= len(buffer):
                    raise OSError('系统 DLL 搜索目录过长，无法启动解释器。')
                previous = buffer.value if length else None
                if not kernel.SetDllDirectoryW(None):
                    raise OSError(ctypes.get_last_error(), '无法准备解释器 DLL 搜索路径。')
            try:
                process = subprocess.Popen(command, cwd=cwd, env=env, shell=False, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                           creationflags=(subprocess.CREATE_NO_WINDOW | CREATE_SUSPENDED) if os.name == 'nt' else 0,
                                           start_new_session=os.name != 'nt')
            finally:
                if kernel and not kernel.SetDllDirectoryW(previous):
                    raise OSError(ctypes.get_last_error(), '无法恢复应用 DLL 搜索路径。')
        tree = ProcessTree(process, limited=True) if limited else ProcessTree(process)
        if os.name == 'nt':
            _resume_initial_thread(process)
        return process, tree
    except BaseException:
        # Attempt every cleanup even if releasing a preceding resource fails.
        with ExitStack() as cleanup:
            if process is not None:
                for stream in (process.stdin, process.stdout, process.stderr):
                    if stream:
                        cleanup.callback(stream.close)
                cleanup.callback(process.wait, timeout=5)
                cleanup.callback(process.kill)
            if tree is not None:
                cleanup.callback(tree.close)
        raise
