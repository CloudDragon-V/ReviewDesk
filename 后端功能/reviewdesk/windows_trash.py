"""Move a local file to the Windows Recycle Bin through IFileOperation."""

import ctypes
import os
from pathlib import Path
from uuid import UUID


class _RecycleReceipt(ctypes.Structure):
    """IFileOperationProgressSink inspects the shell's per-file delete result."""

    _fields_ = [('table', ctypes.POINTER(ctypes.c_void_p))]

    def __init__(self):
        super().__init__()
        self.recycled = False
        self.refs = 1
        supported = {UUID(value).bytes_le for value in ('00000000-0000-0000-c000-000000000046',
                                                        '04b0f1a7-9490-44bc-96e1-4296a31252e2')}

        def query(this, iid, out):
            address = ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))
            if ctypes.string_at(iid, 16) not in supported:
                address[0] = None
                return -2147467262  # E_NOINTERFACE
            address[0] = this
            add_ref(this)
            return 0

        def add_ref(this):
            self.refs += 1
            return self.refs

        def release(this):
            self.refs -= 1
            return self.refs

        def before(this, flags, item):
            return 0 if (flags or 0) & 0x80 else -2147467260  # TSF_DELETE_RECYCLE_IF_POSSIBLE / E_ABORT

        def after(this, flags, item, status, recycled_item):
            self.recycled = bool(recycled_item) and ctypes.c_long(status or 0).value >= 0
            return 0

        # Argument counts in the SDK's IFileOperationProgressSink vtable, excluding 'this'.
        counts = (2, 0, 0, 0, 1, 3, 5, 4, 6, 4, 6, 2, 4, 3, 7, 2, 0, 0, 0)
        overrides = {0: query, 1: add_ref, 2: release, 11: before, 12: after}
        self.callbacks = [ctypes.WINFUNCTYPE(ctypes.c_long, *([ctypes.c_void_p] * (count + 1)))(
            overrides.get(index, lambda *args: 0)) for index, count in enumerate(counts)]
        self.table = (ctypes.c_void_p * len(counts))(*(ctypes.cast(f, ctypes.c_void_p) for f in self.callbacks))


def recycle_file(path: Path) -> None:
    if os.name != 'nt':
        raise ValueError('此系统未提供 Windows 回收站。')

    from ctypes import byref, c_long, c_ulong, c_void_p, c_wchar_p, wintypes

    def guid(value):
        return (ctypes.c_byte * 16).from_buffer_copy(UUID(value).bytes_le)

    def method(interface, index, *types):
        table = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(c_void_p))).contents
        return ctypes.WINFUNCTYPE(c_long, c_void_p, *types)(table[index])

    def check(status):
        if status < 0:
            raise OSError(f'Windows 回收站操作失败（0x{status & 0xffffffff:08X}）。')

    ole = ctypes.WinDLL('ole32')
    shell = ctypes.WinDLL('shell32')
    ole.CoCreateInstance.argtypes = [c_void_p, c_void_p, c_ulong, c_void_p, ctypes.POINTER(c_void_p)]
    shell.SHCreateItemFromParsingName.argtypes = [c_wchar_p, c_void_p, c_void_p, ctypes.POINTER(c_void_p)]
    operation = c_void_p()
    item = c_void_p()
    receipt = _RecycleReceipt()
    check(ole.CoInitializeEx(None, 2))  # COINIT_APARTMENTTHREADED
    try:
        check(ole.CoCreateInstance(guid('3ad05575-8857-4850-9277-11b85bdb8e09'), None, 1,
                                   guid('947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8'), byref(operation)))
        check(shell.SHCreateItemFromParsingName(str(path), None,
                                                guid('43826d1e-e718-42ee-bc55-a1e261c37bfe'), byref(item)))
        # SetOperationFlags: recycle, add an undo record, fail on an error, suppress shell dialogs.
        flags = 0x00080000 | 0x20000000 | 0x00100000 | 0x0004 | 0x0010 | 0x0400
        check(method(operation, 5, c_ulong)(operation, flags))
        check(method(operation, 18, c_void_p, c_void_p)(operation, item, byref(receipt)))  # DeleteItem
        check(method(operation, 21)(operation))  # PerformOperations
        aborted = wintypes.BOOL()
        check(method(operation, 22, ctypes.POINTER(wintypes.BOOL))(operation, byref(aborted)))
        if aborted.value or not receipt.recycled or path.exists():
            raise OSError('文件未移入 Windows 回收站。')
    finally:
        for interface in (item, operation):
            if interface:
                method(interface, 2)(interface)  # IUnknown::Release
        ole.CoUninitialize()
