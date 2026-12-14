"""Windows handle ownership during editor and generation writes through SQLite commit.

Existing files cannot be written or removed by another normal file handle while
owned here. Rename through our own DELETE-capable handle keeps that protection;
publishing never replaces a destination claimed by somebody else. This is not a
power-loss transaction or a lock on creation of arbitrary new directory entries.
"""

from contextvars import ContextVar
import ctypes
import os
from pathlib import Path
import stat
import uuid


_active = ContextVar('source_write_guard', default=None)


def current_guard():
    """Return the guard belonging to this worker, never another request/thread."""
    return _active.get()


def open_source_fd(path: Path, flags: int) -> int:
    """Duplicate an owned read handle without reopening its protected pathname."""
    guard = current_guard()
    owned = guard.files.get(Path(path).absolute()) if guard else None
    if owned is None:
        return os.open(path, flags)
    duplicate = os.dup(owned.fd)
    try:
        os.lseek(duplicate, 0, os.SEEK_SET)
    except BaseException:
        os.close(duplicate)
        raise
    return duplicate


class _OwnedFile:
    def __init__(self, path: Path, *, editable=False, create=False, directory=False):
        import msvcrt
        self.path = path
        self.fd = None
        self.handle = None
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong,
                                      ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                      ctypes.c_void_p, ctypes.c_ulong]
        self.kernel = kernel
        access = 0x80000000  # GENERIC_READ also makes directory no-delete sharing effective
        if editable or create:
            access |= 0x10000  # DELETE, for rename/disposition through this handle
        if create:
            access |= 0x40000000  # GENERIC_WRITE
        flags = 0x00200000 | (0x02000000 if directory else 0x80)  # OPEN_REPARSE_POINT / BACKUP_SEMANTICS
        handle = kernel.CreateFileW(str(path), access, 3 if directory else 1,
                                    None, 1 if create else 3, flags, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handle = handle
        if not directory:
            try:
                self.fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDWR if create else os.O_RDONLY))
            except BaseException:
                self.close()
                raise

    def rename(self, path: Path) -> None:
        """Rename the held object, refusing an already occupied destination."""
        class RenameInfo(ctypes.Structure):
            _fields_ = [('flags', ctypes.c_ulong), ('root', ctypes.c_void_p),
                        ('length', ctypes.c_ulong), ('name', ctypes.c_wchar * 1)]
        encoded = str(path).encode('utf-16-le')
        buffer = ctypes.create_string_buffer(ctypes.sizeof(RenameInfo) + len(encoded))
        info = RenameInfo.from_buffer(buffer)
        info.length = len(encoded)
        ctypes.memmove(ctypes.addressof(buffer) + RenameInfo.name.offset, encoded, len(encoded))
        if not self.kernel.SetFileInformationByHandle(self.handle, 3, buffer, len(buffer)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.path = path

    def discard(self) -> None:
        """Mark only this held file for deletion, never a replacement pathname."""
        delete = ctypes.c_ubyte(1)
        if not self.kernel.SetFileInformationByHandle(self.handle, 4, ctypes.byref(delete), 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
            self.handle = None
        elif self.handle is not None:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class SourceWriteGuard:
    """Own source files and their parent paths until commit or rollback finishes."""

    def __init__(self, root: Path | None, paths: dict[Path, bool]):
        self.enabled = os.name == 'nt' and root is not None
        self.root = root
        self.paths = paths
        self.files = {}
        self.directories = {}
        self.owned = []
        self.changes = []
        self.committed = False
        self.token = None

    def __enter__(self):
        if not self.enabled:
            return self
        try:
            directories = {parent for path in self.paths for parent in path.parents}
            directories.update((self.root, *self.root.parents))
            for directory in sorted(directories, key=lambda p: (len(p.parts), str(p).casefold())):
                self.lock_directory(directory)
            for path, editable in sorted(self.paths.items(), key=lambda item: str(item[0]).casefold()):
                owned = _OwnedFile(path, editable=editable)
                self.owned.append(owned)
                info = os.fstat(owned.fd)
                if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                    raise ValueError('源码路径已变为链接或特殊文件，请重新扫描。')
                if editable and getattr(info, 'st_file_attributes', 0) & 1:
                    raise ValueError('待修改源码为只读文件，请解除只读后重试。')
                self.files[path] = owned
            self.token = _active.set(self)
            return self
        except BaseException as exc:
            self._close()
            if isinstance(exc, OSError):
                raise ValueError('源码正被其他程序写入、移动或占用，请保存并关闭该文件后重新扫描。') from None
            raise

    def lock_directory(self, directory: Path) -> None:
        """Pin an existing/new parent against rename while allowing child creation."""
        if not self.enabled or directory in self.directories:
            return
        owned = _OwnedFile(directory, directory=True)
        self.owned.append(owned)
        self.directories[directory] = owned
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('源码目录包含链接或目录联接，请重新扫描。')

    def _stage(self, target: Path, data: bytes, mode: int) -> _OwnedFile:
        stage = _OwnedFile(target.with_name('.reviewdesk-edit-' + uuid.uuid4().hex), create=True)
        self.owned.append(stage)
        try:
            with os.fdopen(os.dup(stage.fd), 'wb') as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(stage.path, stat.S_IMODE(mode))
            return stage
        except BaseException:
            stage.discard()
            stage.close()
            raise

    def replace(self, target: Path, data: bytes, mode: int) -> None:
        """Keep both old and new objects owned across a no-clobber publication."""
        old = self.files[target]
        stage = self._stage(target, data, mode)
        backup = target.with_name('.reviewdesk-backup-' + uuid.uuid4().hex)
        try:
            old.rename(backup)
        except BaseException:
            stage.discard()
            stage.close()
            raise
        # Register before the next I/O, so a failed publication restores the old object.
        self.changes.append((target, old, stage))
        stage.rename(target)
        self.files[target] = stage

    def publish(self, target: Path, data: bytes):
        """Publish a protected new source, failing if any process claimed its name."""
        stage = self._stage(target, data, 0o666)
        self.changes.append((target, None, stage))
        stage.rename(target)
        self.files[target] = stage
        return os.fstat(stage.fd)

    def commit(self) -> None:
        """Call only after SQLite has actually committed the new revision."""
        self.committed = True

    def _close(self):
        for owned in reversed(self.owned):
            owned.close()
        if self.token is not None:
            _active.reset(self.token)
            self.token = None

    def __exit__(self, exc_type, exc, tb):
        errors = []
        try:
            for target, old, new in reversed(self.changes):
                try:
                    if self.committed:
                        if old:
                            old.discard()
                    else:
                        new.discard()
                        new.close()
                        if old:
                            old.rename(target)
                            self.files[target] = old
                        else:
                            self.files.pop(target, None)
                except OSError:
                    errors.append(target.name)
        finally:
            self._close()
        if errors and not self.committed:
            raise RuntimeError('文件保存失败且无法完整回滚；外部文件未被覆盖，原件保留在项目内的 .reviewdesk-backup- 文件中，请保留现场并重新扫描。') from exc
        # A committed revision stays successful if backup cleanup alone fails.
        # Its protected original is left on disk rather than risking source loss.
        return False
