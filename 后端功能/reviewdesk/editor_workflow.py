"""Explicit source editing with immutable review snapshots and local-file saves."""

import base64
import hashlib
import io
import ntpath
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import tokenize
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path

from .analysis import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TOTAL_BYTES,
    PYTHON_SUFFIXES,
    analyze_sources,
)
from .context import redact_secrets
from .knowledge import _relative_path
from .languages import get_adapter
from .models import SourceFile
from .project_sources import prepare_uploaded_sources
from .review_workflow import REVIEW_ENGINE_VERSION
from .ruff_adapter import ruff_executable
from .source_write_guard import SourceWriteGuard, current_guard, open_source_fd
from .windows_trash import recycle_file


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _check_text(content: str) -> None:
    if not isinstance(content, str) or '\x00' in content:
        raise ValueError('代码必须是文本，不能包含空字节。')
    try:
        size = len(content.encode('utf-8'))
    except UnicodeError:
        raise ValueError('代码包含无效字符，请检查文本编码。') from None
    if size > MAX_FILE_BYTES:
        raise ValueError('单个代码文件最多为 256 KiB。')


def _check_local_chain(target: Path) -> None:
    """Reject replaced directories and file links along a local workbench path."""
    try:
        for item in (target, *target.parents):
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('文件路径包含链接或目录联接，请打开原始项目目录。')
    except OSError:
        raise ValueError('无法访问原文件，请确认项目目录和文件仍然存在。') from None


def _local_path(directory: str, relative: str) -> Path:
    root = Path(directory).absolute()
    target = root.joinpath(*relative.split('/'))
    _check_local_chain(target)
    if not target.resolve().is_relative_to(root.resolve()) or not target.is_file():
        raise ValueError('只能保存已导入项目内的现有 Python 文件。')
    return target


def _verify_scanned_paths(directory: str, paths) -> None:
    """Recheck the scanned inventory without resolving the same root for every file."""
    root = Path(directory).absolute()
    resolved = root.resolve(strict=True)
    verified = set()
    for relative in paths:
        target = root.joinpath(*relative.split('/'))
        parent = target.parent
        if parent not in verified:
            _check_local_chain(parent)
            if not parent.resolve(strict=True).is_relative_to(resolved):
                raise ValueError('只能打开项目目录内的 Python 文件。')
            verified.add(parent)
        info = target.lstat()
        if (not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
                or not target.resolve(strict=True).is_relative_to(resolved)):
            raise ValueError('本机项目的源码清单已变化，请重新扫描。')


def _decode_python(raw: bytes) -> tuple[bytes, str, str]:
    if len(raw) > MAX_FILE_BYTES or b'\x00' in raw:
        raise ValueError('文件超过 256 KiB 或不是 Python 文本。')
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        return raw, raw.decode(encoding), encoding
    except (LookupError, SyntaxError, UnicodeError):
        raise ValueError('无法读取文件编码，请在外部编辑器中确认 Python 编码声明。') from None


def _read_local(target: Path) -> tuple[bytes, str, str]:
    try:
        with os.fdopen(open_source_fd(target, os.O_RDONLY | getattr(os, 'O_BINARY', 0)), 'rb') as handle:
            return _decode_python(handle.read(MAX_FILE_BYTES + 1))
    except OSError:
        raise ValueError('无法读取原文件，请确认文件存在且可读取。') from None


def _require_latest(revision_id: str, project: dict) -> None:
    if project['latest_revision_id'] != revision_id:
        raise ValueError('这是历史版本，请打开项目最新版本后编辑。')


def _require_python_source(source: dict | None) -> dict:
    if source is None or Path(source['path']).suffix.lower() not in PYTHON_SUFFIXES:
        raise ValueError('只能编辑当前项目已导入的 Python 文件。')
    return source


def _open_editor_source(revision_id: str, project: dict, source: dict, *,
                        scanned: SourceFile | None = None) -> dict:
    """Read one validated snapshot entry without querying the whole revision again."""
    content, disk_sha = source['content'], None
    if project['source_path']:
        if scanned is None:
            target = _local_path(project['source_path'], source['path'])
            raw, content, _ = _read_local(target)
            disk_sha = _digest(raw)
        else:
            # scan_project checks file identity on the handle and hashes the original
            # bytes, including BOM. Never substitute the sanitized database digest.
            if scanned.path != source['path'] or not scanned.sha256:
                raise ValueError('本机源码扫描结果不一致，请重新扫描项目。')
            content, disk_sha = scanned.content, scanned.sha256
        if _digest(redact_secrets(content).encode('utf-8')) != source['sha256']:
            raise ValueError('磁盘文件已在外部修改，请重新扫描项目后编辑。')
    return {'revision_id': revision_id, 'path': source['path'], 'content': content,
            'expected_sha256': source['sha256'], 'disk_sha256': disk_sha,
            'save_target': 'file' if project['source_path'] else 'workspace'}


def _publish_new_file(target: Path, data: bytes) -> os.stat_result:
    """Publish a completed sibling without replacing an existing destination."""
    _check_local_chain(target.parent)
    guard = current_guard()
    if guard:
        return guard.publish(target, data)
    staging = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.reviewdesk-add-', delete=False) as stream:
            staging = Path(stream.name)
            stream.write(data)
            stream.flush()
            identity = os.fstat(stream.fileno())
        if os.name == 'nt':
            os.rename(staging, target)  # On Windows a pre-existing destination always fails.
        else:
            os.link(staging, target)
        return identity
    except FileExistsError:
        raise ValueError(f'项目目录中已有 {target.name}，请选择其他名称或重新扫描项目。') from None
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def _undo_file_addition(target: Path, identity: os.stat_result, data: bytes) -> None:
    _check_local_chain(target.parent)
    if target.exists() and os.path.samestat(target.lstat(), identity):
        with target.open('rb') as handle:
            unchanged = handle.read(len(data) + 1) == data
        if unchanged:
            target.unlink()


def _restore_recycled_file(target: Path, raw: bytes, info: os.stat_result) -> None:
    _check_local_chain(target.parent)
    if not os.path.lexists(target):
        _publish_new_file(target, raw)
        target.chmod(stat.S_IMODE(info.st_mode))
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))


def _editor_program(sources: list[SourceFile], language: str, limitations: list[str], *,
                    review_version: str = REVIEW_ENGINE_VERSION, check=analyze_sources) -> dict:
    """Build the same complete index on import, edit and generated writes."""
    from .understanding import PythonAdapter
    adapter = get_adapter(language)
    trees = {}
    program = (adapter.analyze(sources, _trees=trees) if type(adapter) is PythonAdapter
               else adapter.analyze(sources))
    program['review_engine_version'] = review_version
    # The structural adapter already owns the saved call graph. Only a review
    # needs the separate lightweight graph for ordering model context.
    analysis = check(sources, _trees=trees, include_graph=False) if language == 'python' else None
    trees.clear()
    program['findings'] = [asdict(item) for item in analysis.findings] if analysis else []
    notes = program.get('limitations', []) + limitations + (analysis.limitations if analysis else [])
    program['limitations'] = list(dict.fromkeys(notes))
    if language == 'python':
        from .intent_precompile import annotate_program
        annotate_program(program, sources)
    return program


def _encode_edit(content: str, original: str, encoding: str) -> tuple[bytes, str]:
    ending = re.search(r'\r\n|\n|\r', original)
    normalized = content.replace('\r\n', '\n').replace('\r', '\n')
    text = normalized.replace('\n', ending.group() if ending else '\n')
    try:
        raw = text.encode(encoding)
        declared, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        if raw.decode(declared) != text:
            raise ValueError('编码声明与当前文件编码不一致。')
    except (UnicodeError, LookupError, SyntaxError):
        raise ValueError('编辑内容与原文件编码不兼容，请保持编码声明或另存为 UTF-8 文件。') from None
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError('保存后文件超过 256 KiB。')
    return raw, text


def _replace_file(target: Path, data: bytes, mode: int) -> None:
    """Replace one file with a fully written sibling, retaining its permissions."""
    guard = current_guard()
    if guard:
        guard.replace(target, data, mode)
        return
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.reviewdesk-edit-', delete=False) as output:
            name = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(name, stat.S_IMODE(mode))
        os.replace(name, target)
    finally:
        if name is not None:
            name.unlink(missing_ok=True)


def _restore_edit(target: Path, old_raw: bytes, new_raw: bytes, mode: int) -> None:
    """On platforms without handle protection, only undo an unchanged replacement."""
    try:
        _check_local_chain(target)
        if _read_local(target)[0] != new_raw:
            raise ValueError('file changed')
        _replace_file(target, old_raw, mode)
    except (OSError, ValueError):
        raise RuntimeError('文件已写入，但版本索引失败，请重新扫描项目。') from None


def format_python(content: str) -> str:
    """Format editor text using the packaged Ruff binary without loading project config."""
    _check_text(content)
    executable = ruff_executable()
    if executable is None:
        raise ValueError('当前安装缺少 Ruff 格式化工具。')
    try:
        completed = subprocess.run(
            [str(executable), 'format', '--isolated', '--no-cache', '--target-version', 'py314',
             '--stdin-filename', 'editor.py', '-'], input=content.encode('utf-8'),
            capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError('格式化未完成，请稍后重试。') from None
    if completed.returncode != 0:
        raise ValueError('代码存在语法错误，请修正后再格式化。')
    try:
        result = completed.stdout.decode('utf-8')
    except UnicodeError:
        raise ValueError('格式化工具返回了无效文本。') from None
    _check_text(result)
    return result


class EditorWorkflow:
    """Mixin for Workbench; editing is an explicit action separate from reviewing."""

    def _editable_revision(self, revision_id: str, *, sources_only: bool = False) -> tuple[dict, dict]:
        revision = (self.knowledge.get_revision(revision_id, include_program=False) if sources_only
                    else self.get_revision(revision_id))
        project = self.knowledge.get_project(revision['project_id'])
        _require_latest(revision_id, project)
        return revision, project

    def _editable_source(self, revision_id: str, path: str) -> tuple[dict, dict, dict]:
        path = _relative_path(path)
        revision, project = self._editable_revision(revision_id, sources_only=True)
        source = next((item for item in revision['sources'] if item['path'] == path), None)
        return revision, project, _require_python_source(source)

    def append_files(self, revision_id: str, files: list[dict]) -> str:
        """Add root-level files as a single new revision of the open project."""
        raw_files = {}
        decoded = []
        for file in files:
            name = _relative_path(file['path'])
            if '/' in name or ntpath.isreserved(name) or Path(name).suffix.lower() not in PYTHON_SUFFIXES:
                raise ValueError('请输入有效的 Python 文件名，例如 module.py 或 main.pyw。')
            try:
                raw = base64.b64decode(file['content_base64'], validate=True)
            except (ValueError, TypeError):
                raise ValueError('文件数据无法解码，请重新选择文件。') from None
            _, content, _ = _decode_python(raw)
            raw_files[name] = raw
            decoded.append({'path': name, 'content': content})
        additions, skipped = prepare_uploaded_sources(decoded)
        if skipped:
            raise ValueError(' '.join(skipped))

        def append(job: str) -> dict:
            with self.lock:
                revision, project = self._editable_revision(revision_id)
                sources = [SourceFile(item['path'], item['content'], item['sha256']) for item in revision['sources']]
                used = {item.path.split('/')[0].casefold() for item in sources}
                for name in raw_files:
                    if name.casefold() in used:
                        raise ValueError(f'项目中已有 {name}，请选择其他文件名。')
                if len(sources) + len(additions) > MAX_FILES:
                    raise ValueError(f'每个项目最多可导入 {MAX_FILES} 个 Python 文件。')
                total = sum(len(item.content.encode('utf-8')) for item in sources)
                if total + sum(len(item['content'].encode('utf-8')) for item in decoded) > MAX_TOTAL_BYTES:
                    raise ValueError('添加后项目源码超过 8 MiB。')
                sources.extend(additions)
                self.store.update_job(job, 'running', 25, '更新代码结构与本地检查')
                program = _editor_program(sources, revision['language'], [])
                root = Path(project['source_path']) if project['source_path'] else None
                with ExitStack() as undo:
                    if root is not None:
                        # Older snapshots may have been pasted into a directory-bound project.
                        try:
                            for existing in revision['sources']:
                                _open_editor_source(revision_id, project, existing)
                        except ValueError:
                            raise ValueError('当前快照与本机文件不一致或文件无法读取，请重新扫描目录后添加。') from None
                        for name, raw in raw_files.items():
                            target = root / name
                            identity = _publish_new_file(target, raw)
                            undo.callback(_undo_file_addition, target, identity, raw)
                    result = self.knowledge.save_revision(project['name'], sources, program, project_id=project['id'],
                                                          force_new=True, expected_revision_id=revision_id)
                    undo.pop_all()
                self.previews.clear()
                return {**result, 'path': next(iter(raw_files)), 'added_paths': list(raw_files),
                        'save_target': 'file' if root is not None else 'workspace'}

        return self.submit('import', append)

    def manage_source(self, revision_id: str, action: str, path: str,
                      target: str = '', content: str = '') -> str:
        """Queue one desktop source operation without changing the web upload contract."""
        from .source_operations import submit_source_change

        return submit_source_change(self, revision_id, action, path, target, content)

    def delete_file(self, revision_id: str, path: str) -> str:
        opened = self.open_editor(revision_id, path)

        def remove(job: str) -> dict:
            with self.lock:
                revision, project, source = self._editable_source(revision_id, path)
                remaining = [SourceFile(item['path'], item['content'], item['sha256'])
                             for item in revision['sources'] if item['path'] != source['path']]
                self.store.update_job(job, 'running', 25, '更新文件列表与代码结构')
                program = _editor_program(remaining, revision['language'], [])

                with ExitStack() as undo:
                    def recycle_original():
                        target = _local_path(project['source_path'], source['path'])
                        info = target.stat()
                        raw = _read_local(target)[0]
                        if _digest(raw) != opened['disk_sha256']:
                            raise ValueError('磁盘文件已在外部修改，请重新扫描项目后删除。')
                        undo.callback(_restore_recycled_file, target, raw, info)
                        recycle_file(target)

                    result = self.knowledge.save_revision(project['name'], remaining, program, project_id=project['id'],
                        force_new=True, expected_revision_id=revision_id,
                        before_commit=recycle_original if project['source_path'] else None)
                    undo.pop_all()
                self.previews.clear()
                return {**result, 'path': source['path'], 'removed_paths': [source['path']],
                        'save_target': opened['save_target']}

        return self.submit('import', remove)

    def open_editor(self, revision_id: str, path: str) -> dict:
        """Read raw local text only for editing; the review snapshot remains redacted."""
        with self.lock:
            project, source = self.knowledge.get_revision_source(revision_id, path)
            _require_latest(revision_id, project)
            return _open_editor_source(revision_id, project, _require_python_source(source))

    def save_editor(self, request: dict) -> str:
        """Queue a single-file save, checking the base revision again at execution."""
        request = dict(request)
        _check_text(request['content'])
        opened = self.open_editor(request['revision_id'], request['path'])
        self._check_editor_base(request, opened)

        def save(job: str) -> dict:
            with self.lock:
                revision, project, source = self._editable_source(request['revision_id'], request['path'])
                current = _open_editor_source(request['revision_id'], project, source)
                self._check_editor_base(request, current)
                target, old_raw, new_raw, mode = None, None, None, None
                content = request['content']
                if current['save_target'] == 'file':
                    target = _local_path(project['source_path'], source['path'])
                    old_raw, original, encoding = _read_local(target)
                    if _digest(old_raw) != current['disk_sha256']:
                        raise ValueError('磁盘文件已在外部修改，请重新打开文件后保存。')
                    new_raw, content = _encode_edit(content, original, encoding)
                    mode = target.stat().st_mode
                if content == current['content']:
                    return {'revision_id': revision['revision_id'], 'project_id': project['id'],
                            'path': source['path'], 'save_target': current['save_target'], 'message': '代码已保存。'}
                files = [dict(item, content=content) if item['path'] == source['path'] else item
                         for item in revision['sources']]
                sources, limitations = prepare_uploaded_sources(files, revision['language'])
                if {item.path for item in sources} != {item['path'] for item in files}:
                    raise ValueError('保存后的项目超过导入容量，请缩小代码内容。')
                self.store.update_job(job, 'running', 25, '更新代码结构与本地检查')
                program = _editor_program(sources, revision['language'], limitations)
                root = Path(project['source_path']).absolute() if target is not None else None
                guard = SourceWriteGuard(root, {target: True} if target is not None else {})
                with ExitStack() as protection, ExitStack() as rollback:
                    def write_file() -> None:
                        # Take ownership only after validation and the database version check.
                        # Keep it until the transaction has committed or rolled back.
                        protection.enter_context(guard)
                        checked = _local_path(project['source_path'], source['path'])
                        if checked != target or _digest(_read_local(target)[0]) != current['disk_sha256']:
                            raise ValueError('磁盘文件已在外部修改，请重新打开文件后保存。')
                        _replace_file(target, new_raw, mode)
                        if not guard.enabled:
                            rollback.callback(_restore_edit, target, old_raw, new_raw, mode)

                    try:
                        result = self.knowledge.save_revision(project['name'], sources, program,
                            project_id=project['id'], force_new=True, expected_revision_id=request['revision_id'],
                            before_commit=write_file if target is not None else None)
                    except (OSError, RuntimeError, sqlite3.Error):
                        raise RuntimeError('版本保存失败，原代码已保留；请重试保存。') from None
                    guard.commit()
                    rollback.pop_all()
                self.previews.clear()
                return {**result, 'path': source['path'], 'save_target': current['save_target'],
                        'message': '文件与新版本已保存。' if target is not None else '代码已保存为新版本。'}

        return self.submit('edit', save)

    @staticmethod
    def _check_editor_base(request: dict, opened: dict) -> None:
        if request.get('expected_sha256') != opened['expected_sha256']:
            raise ValueError('代码版本已变化，请重新打开文件后保存。')
        if opened['save_target'] == 'file' and request.get('disk_sha256') != opened['disk_sha256']:
            raise ValueError('磁盘文件已在外部修改，请重新打开文件后保存。')
