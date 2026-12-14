"""Move a project folder in one rename, coordinating any Python paths with SQLite."""

import os
import stat
from contextlib import ExitStack
from pathlib import Path

from . import project_files
from .analysis import PYTHON_SUFFIXES
from .context import redact_secrets
from .editor_workflow import _digest, _editor_program, _read_local
from .knowledge import _relative_path
from .project_sources import prepare_uploaded_sources
from .source_operations import _destination, _name
from .source_write_guard import SourceWriteGuard, _OwnedFile


def _directory_name(name: str) -> str:
    path = project_files._relative(_relative_path(name), directory=True)
    if any(part.startswith('.') or part.casefold() == 'conda-meta' for part in path.split('/')):
        raise ValueError('不能移动隐藏目录或环境目录。')
    return path


def _inventory(folder: Path, target: str, expected: dict[str, str]) -> dict:
    """Verify both sides of the rename without following a link or decoding resource contents."""
    pending = [folder]
    entries = {}
    found = set()
    while pending:
        parent = pending.pop()
        project_files._directory(parent)
        if project_files._environment(parent):
            raise ValueError('目录内含 Python 环境，不能移动。')
        with os.scandir(parent) as children:
            for item in children:
                if len(entries) >= project_files.MAX_FILES:
                    raise ValueError('目录项过多，请分批移动子目录。')
                file = Path(item.path)
                info = file.lstat()
                directory = stat.S_ISDIR(info.st_mode)
                project_files._check(info, directory=directory)
                relative = file.relative_to(folder).as_posix()
                destination = target + '/' + relative
                digest = None
                if directory:
                    _directory_name(destination)
                    pending.append(file)
                elif file.suffix.lower() in PYTHON_SUFFIXES:
                    _name(destination)
                    if relative not in expected:
                        raise ValueError('存在未收录的 Python 源码，请重新扫描目录后重试。')
                    raw, content, _ = _read_local(file)
                    if _digest(redact_secrets(content).encode()) != expected[relative]:
                        raise ValueError('目录中有外部修改的源码，请先刷新。')
                    digest = _digest(raw)
                    found.add(relative)
                else:
                    project_files._relative(destination)
                entries[relative] = (info.st_ino, info.st_size, info.st_mtime_ns, digest)
    if found != expected.keys():
        raise ValueError('目录中有源码已移动或删除，请重新扫描。')
    return entries


def submit_folder_move(work, revision_id: str, path: str, target: str) -> str:
    """Rename a populated folder or virtual package. Never merge with another directory."""
    path, target = _directory_name(path), _directory_name(target)
    prefix = path + '/'
    if (target + '/').casefold().startswith(prefix.casefold()) or (
            prefix.casefold().startswith((target + '/').casefold())):
        raise ValueError('不能将目录移入自身、子目录或覆盖上级目录。')

    def apply(job: str) -> dict:
        with work.lock:
            revision, project = work._editable_revision(revision_id)
            if revision['language'] != 'python' or work.execution_active():
                raise ValueError('请停止运行并打开 Python 项目最新版本。')
            files = {item['path']: item for item in revision['sources']}
            project_files._check_sources(target, tuple(files))
            expected, updated = {}, []
            for name, item in files.items():
                if name.casefold().startswith(prefix.casefold()):
                    if not name.startswith(prefix):
                        raise ValueError('目录名称大小写与源码路径不一致。')
                    relative = name[len(prefix):]
                    expected[relative] = item['sha256']
                    item = dict(item, path=_name(target + '/' + relative))
                updated.append(item)
            work.store.update_job(job, 'running', 25, '核对目录内容和源码版本')
            root = project_files.root_for(work.directory, project['id'], project['source_path'])
            source = root / path
            linked = bool(project['source_path'])
            with ExitStack() as folders, ExitStack() as protection, ExitStack() as undo:
                def publish() -> None:
                    guard = protection.enter_context(SourceWriteGuard(root, {}))
                    project_files._project_root(root)
                    for parent in reversed(source.parents):
                        if parent != root and parent.is_relative_to(root) and os.path.lexists(parent):
                            project_files._parents(guard, parent.parent, parent, create=False)
                    destination = _destination(guard, root, target, folders)
                    if not os.path.lexists(source):
                        if not linked and expected:
                            return  # The package exists only in the immutable source snapshot.
                        raise ValueError('未找到目录，请刷新工作区。')
                    if not guard.enabled:
                        raise ValueError('本机目录移动需要 Windows 文件保护。')
                    owner = _OwnedFile(source, directory=True, editable=True)
                    protection.callback(owner.close)
                    project_files._directory(source)
                    if source.resolve(strict=True) != source:
                        raise ValueError('无法移动目录别名。')
                    disk_files = expected if linked else {}
                    before = _inventory(source, target, disk_files)
                    owner.rename(destination)
                    undo.callback(owner.rename, source)
                    if before != _inventory(destination, target, disk_files):
                        raise ValueError('移动期间目录发生变化，已取消。')

                if expected:
                    sources, skipped = prepare_uploaded_sources(updated)
                    if skipped:
                        raise ValueError('移动后将遗漏源码，已取消。' + ' '.join(skipped))
                    result = work.knowledge.save_revision(
                        project['name'], sources, _editor_program(sources, 'python', []),
                        project_id=project['id'], force_new=True, expected_revision_id=revision_id,
                        before_commit=publish)
                else:
                    publish()
                    result = {'project_id': project['id'], 'revision_id': revision_id}
                undo.pop_all()
                folders.pop_all()
            work.previews.clear()
            return {**result, 'path': target}

    return work.submit('import', apply)
