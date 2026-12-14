"""One directory of local names for the project tree, separate from editor access."""

import os
import stat
from pathlib import Path

from reviewdesk import project_files
from reviewdesk.source_write_guard import SourceWriteGuard

LEVEL_LIMIT = 512
TREE_LIMIT = 4096


def list_level(root: Path, prefix: str) -> tuple[list[tuple[str, bool, bool]], bool]:
    """Inspect direct children only. The UI never turns these names into editor paths."""
    if prefix and (not prefix.endswith('/') or '\\' in prefix
                   or any(part in ('', '.', '..') or ':' in part for part in prefix[:-1].split('/'))):
        raise ValueError('目录必须位于当前项目中。')
    target = project_files._local(root) / prefix
    rows = []
    # Pin the complete parent chain on Windows before reading the first entry.
    with SourceWriteGuard(project_files._local(target), {}):
        project_files._directory(target)
        with os.scandir(target) as entries:
            for i, item in enumerate(entries):
                if i == LEVEL_LIMIT:
                    return rows, True
                if item.name.casefold().startswith('.reviewdesk-'):
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                    folder = stat.S_ISDIR(info.st_mode)
                    if not folder and info.st_nlink == 0:
                        info = os.lstat(item.path)
                    project_files._check(info, directory=folder)
                except (OSError, ValueError):
                    continue
                hidden = bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_HIDDEN)
                rows.append((item.name, folder, hidden))
    return rows, False
