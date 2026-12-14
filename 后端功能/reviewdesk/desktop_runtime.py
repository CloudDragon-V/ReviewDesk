"""Use a private project directory for data, borrowing only the snapshot's source paths."""

import os
from pathlib import Path

from .editor_workflow import _check_local_chain
from .project_files import root_for
from .source_write_guard import SourceWriteGuard, open_source_fd


class DesktopSources:
    """Stage Python only. Never recursively remove a working directory containing user outputs."""

    def __init__(self, library: Path, project: str, files: dict[str, bytes]):
        self.root = root_for(library, project, None)
        self.name = str(self.root)
        self.created = {}
        with SourceWriteGuard(self.root, {}) as guard:
            try:
                for relative, data in files.items():
                    target = self.root / relative
                    folder = self.root
                    for part in target.parent.relative_to(self.root).parts:
                        folder /= part
                        folder.mkdir(exist_ok=True)
                        guard.lock_directory(folder)
                        _check_local_chain(folder)
                    if target.exists() or target.is_symlink():
                        raise ValueError(f'运行目录已有同名文件 {relative}，请先在资源目录中备份并移走它。')
                    if guard.enabled:
                        info = guard.publish(target, data)
                    else:
                        with target.open('xb') as handle:
                            handle.write(data)
                            info = os.fstat(handle.fileno())
                    self.created[target] = info, data
                guard.commit()
            except BaseException:
                if not guard.enabled:
                    self.cleanup()
                raise

    def cleanup(self) -> None:
        """Remove just our unchanged Python copies, pinned by identity and verified contents."""
        failed = False
        for path, (created, data) in self.created.items():
            try:
                if not path.exists():
                    continue
                _check_local_chain(path)
                with SourceWriteGuard(self.root, {path: True}) as guard:
                    with os.fdopen(open_source_fd(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0)), 'rb') as f:
                        if not os.path.samestat(created, os.fstat(f.fileno())) or f.read(len(data) + 1) != data:
                            failed = True
                            continue
                    if guard.enabled:
                        guard.files[path].discard()
                    else:
                        path.unlink()
                    guard.commit()
            except (OSError, RuntimeError, ValueError):
                failed = True
        self.created.clear()
        if failed:
            raise OSError('运行副本有改动或被占用，已保留在工作目录。')
