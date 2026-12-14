"""Desktop Python file operations coordinated with the immutable project revision."""

import ntpath
import os
from contextlib import ExitStack
from pathlib import Path

from . import project_files
from .analysis import PYTHON_SUFFIXES
from .context import redact_secrets
from .editor_workflow import (
    _check_text,
    _decode_python,
    _digest,
    _editor_program,
    _open_editor_source,
    _publish_new_file,
    _read_local,
    _undo_file_addition,
)
from .generation_workflow import _new_local_path, _undo_directory_addition
from .knowledge import _relative_path
from .project_sources import prepare_uploaded_sources
from .source_write_guard import SourceWriteGuard


def _name(value: str) -> str:
    path = _relative_path(value)
    parts = path.split('/')
    if (len(path) > 500 or len(parts) > 25 or any(
            len(part) > 255 or part.startswith('.') or part.casefold() == 'conda-meta' or ntpath.isreserved(part)
            or project_files._ignored(part) for part in parts)):
        raise ValueError('请避开隐藏、保留、缓存和环境目录，并检查路径长度。')
    if Path(path).suffix.lower() not in PYTHON_SUFFIXES:
        raise ValueError('Python 源文件名应以 .py 或 .pyw 结尾。')
    return path


def _destination(guard: SourceWriteGuard, root: Path, name: str, undo: ExitStack) -> Path:
    target = _new_local_path(root, name)
    parent = root
    for part in target.parent.relative_to(root).parts:
        folder = parent / part
        if not os.path.lexists(folder):
            folder.mkdir()
            undo.callback(_undo_directory_addition, folder, folder.lstat())
        # Check each component before creating anything beneath it, including nonstandard venv names.
        project_files._parents(guard, parent, folder, create=False)
        parent = folder
    return target


def submit_source_change(work, revision_id: str, action: str, path: str, target: str, content: str) -> str:
    """Prepare a single create/copy/move, rechecking the disk and revision before publication."""
    if action not in ('create', 'copy', 'move'):
        raise ValueError('不支持的 Python 文件操作。')
    path = _name(path)
    destination = path if action == 'create' else _name(target)
    if action == 'create':
        _check_text(content)
        if _decode_python(content.encode('utf-8'))[1] != content:
            raise ValueError('新建源码请使用 UTF-8 编码声明。')
        disk_hash = None
    else:
        disk_hash = work.open_editor(revision_id, path)['disk_sha256']

    def apply(job: str) -> dict:
        with work.lock:
            revision, project = work._editable_revision(revision_id)
            if revision['language'] != 'python' or work.execution_active():
                raise ValueError('请先停止运行并打开 Python 项目最新版本。')
            files = {item['path']: item['content'] for item in revision['sources']}
            project_files._check_sources(destination, tuple(files))
            files[destination] = content if action == 'create' else files[path]
            if action == 'move':
                del files[path]
            linked = bool(project['source_path'])
            if not linked and action == 'create' and redact_secrets(content) != content:
                raise ValueError('工作台副本会脱敏敏感信息，请先移除密钥。')
            sources, skipped = prepare_uploaded_sources([{'path': k, 'content': v} for k, v in files.items()])
            if skipped:
                raise ValueError('本次操作会遗漏源码，已取消。' + ' '.join(skipped))
            work.store.update_job(job, 'running', 25, '更新项目文件和代码结构')
            program = _editor_program(sources, revision['language'], [])
            root = project_files.root_for(work.directory, project['id'], project['source_path'])
            original = root / path if linked and action != 'create' else None
            guard = SourceWriteGuard(root, {original: action == 'move'} if original else {})
            # Release protected handles before rolling back newly created empty directories.
            with ExitStack() as folders, ExitStack() as protection, ExitStack() as undo:
                def publish() -> None:
                    protection.enter_context(guard)
                    project_files._project_root(root)
                    if linked:
                        for existing in revision['sources']:
                            _open_editor_source(revision_id, project, existing)
                    target_file = _destination(guard, root, destination, folders)
                    if not linked:
                        return  # Only materialize the workspace's Python files at run time.
                    raw = content.encode('utf-8')
                    if original:
                        project_files._parents(guard, root, original.parent, create=False)
                        project_files._existing(original)
                        raw = _read_local(original)[0]
                        if _digest(raw) != disk_hash:
                            raise ValueError('原文件已发生变化，请刷新后重试。')
                        if action == 'move':
                            if not guard.enabled:
                                raise ValueError('本机源码移动需要 Windows 文件保护。')
                            owned = guard.files[original]
                            owned.rename(target_file)
                            undo.callback(owned.rename, original)
                            return
                    identity = _publish_new_file(target_file, raw)
                    if not guard.enabled:
                        undo.callback(_undo_file_addition, target_file, identity, raw)

                result = work.knowledge.save_revision(
                    project['name'], sources, program, project_id=project['id'],
                    force_new=True, expected_revision_id=revision_id, before_commit=publish)
                guard.commit()
                undo.pop_all()
                folders.pop_all()
            work.previews.clear()
            return {**result, 'path': destination, 'save_target': 'file' if linked else 'workspace'}

    return work.submit('import', apply)
