"""Local project resources. Nothing here reads or writes a Python revision or AI context."""

import codecs
import hashlib
import ntpath
import os
import re
import stat
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .source_write_guard import SourceWriteGuard, open_source_fd
from .windows_trash import recycle_file

MAX_FILES = 5000
MAX_ENTRIES = 50000
MAX_TEXT_BYTES = 2 * 1024 * 1024
MAX_IMPORT_FILES = 100
MAX_IMPORT_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024

_IGNORED = {
    '.git', '.hg', '.svn', '.bzr', '__pycache__', '.cache', '.ruff_cache', '.mypy_cache', '.pytest_cache',
    '.ipynb_checkpoints', '.tox', '.nox', '.idea', '.venv', '.env', 'venv', 'env', 'virtualenv', '.virtualenvs',
    'node_modules', 'site-packages', '__pypackages__', 'dist', 'build', 'vendor', 'htmlcov', '$recycle.bin',
}
_TEXT_SUFFIXES = {
    '.pyi', '.ipynb', '.toml', '.json', '.jsonl', '.json5', '.jsonc', '.ndjson', '.yml', '.yaml', '.ini', '.cfg', '.conf', '.cnf',
    '.config', '.properties', '.env', '.xml', '.xsd', '.md', '.mdx', '.rst', '.txt', '.text', '.log', '.csv', '.tsv', '.sql', '.html',
    '.htm', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.css', '.scss', '.less', '.vue', '.svelte', '.svg', '.sh', '.bash', '.zsh', '.fish',
    '.bat', '.cmd', '.ps1', '.psm1', '.psd1', '.lock', '.in', '.spec', '.tex', '.r', '.c', '.cpp', '.h', '.hpp', '.java', '.go', '.rs', '.rb',
    '.lua', '.gradle', '.dart', '.kt', '.cs', '.php', '.proto', '.graphql', '.j2', '.jinja2', '.dockerfile', '.example', '.sample',
}
_TEXT_NAMES = {
    '.gitignore', '.gitattributes', '.gitmodules', '.dockerignore', '.editorconfig', '.npmrc', '.python-version',
    '.coveragerc', '.flake8', '.pylintrc', '.prettierignore', '.eslintignore', '.env', 'dockerfile', 'makefile',
    'pipfile', 'procfile', 'gemfile', 'license', 'changelog', 'readme', 'requirements', 'authors', 'notice',
}
_IMAGES = {'.png', '.jpeg', '.jpg', '.gif', '.bmp', '.webp', '.ico', '.tiff', '.tif'}
_SKIP_FILES = {'.git', 'thumbs.db', '.ds_store', 'desktop.ini', 'pyvenv.cfg'}
_UNSAFE = '资源路径不能包含链接、目录联接、硬链接或特殊文件。'
_MISSING = '无法访问项目资源，请检查文件是否存在、目录权限及占用情况。'
_CONFLICT = '磁盘文件已发生变化，请重新打开后再保存。'
_EXISTS = '项目中已有同名文件或目录，请换一个名称。'


def _ignored(name: str) -> bool:
    name = name.casefold()
    return (name in _IGNORED or name in {'conda-meta', 'pyvenv.cfg'} or name.startswith('.reviewdesk-')
            or name.endswith(('.egg-info', '.dist-info')))


def _kind(name: str) -> str:
    name = name.casefold()
    if (name in _SKIP_FILES or name.endswith(('.py', '.pyw', '.pyc', '.pyo'))
            or name.startswith('.reviewdesk-')):
        return ''
    suffix = Path(name).suffix
    if name in _TEXT_NAMES or suffix in _TEXT_SUFFIXES or name.startswith(('.env.', 'dockerfile.')):
        return 'text'
    return 'image' if suffix in _IMAGES else 'binary'


def _relative(path: str, *, directory: bool = False) -> str:
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ValueError('请填写项目内的相对文件名。')
    path = path.replace('\\', '/')
    parts = path.split('/')
    if (len(parts) > (24 if directory else 25) or any(not part or part in ('.', '..') or len(part) > 255
                              or ':' in part or ntpath.isreserved(part) for part in parts)
            or any(_ignored(part) for part in (parts if directory else parts[:-1]))):
        raise ValueError('文件必须位于项目内，不能使用保留名称、越界路径、环境或缓存目录。')
    if not directory and (not _kind(parts[-1]) or parts[-1].casefold() == 'conda-meta'):
        raise ValueError('请选择非 Python 源码的项目资源文件。')
    return path


def _check_sources(path: str, sources: tuple[str, ...]) -> None:
    """Detached Python sources live in SQLite but occupy real names in the project tree."""
    name = path.casefold()
    parents = path.split('/')[:-1]
    for source in sources:
        source = source.replace('\\', '/')
        existing = source.casefold()
        if name == existing or name.startswith(existing + '/') or existing.startswith(name + '/'):
            raise ValueError('项目中已有同名文件或目录，请换一个名称。')
        if parents:
            for expected, actual in zip(source.split('/')[:-1], parents, strict=False):
                if expected.casefold() != actual.casefold():
                    break
                if expected != actual:
                    raise ValueError('目录大小写与项目中已有目录不一致。')


def _check(info: os.stat_result, *, directory: bool) -> None:
    safe = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not safe or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ValueError(_UNSAFE)


def _local(path: Path) -> Path:
    if (not path.is_absolute() or path.drive.startswith('\\') or '..' in path.parts
            or any(ntpath.isreserved(part) for part in path.parts[1:])):
        raise ValueError('请选择本机的绝对路径。')
    return path


def _directory(path: Path) -> Path:
    for parent in (*reversed(_local(path).parents), path):
        _check(parent.lstat(), directory=True)
    return path


def _environment(directory: Path) -> bool:
    return any(os.path.lexists(directory / name) for name in ('pyvenv.cfg', 'conda-meta'))


def _project_root(root: Path) -> Path:
    try:
        _directory(root)
        if _environment(root):
            raise ValueError('不能将虚拟环境作为资源目录。')
        return root
    except OSError:
        raise ValueError(_MISSING) from None


@contextmanager
def _guard(root: Path, paths: dict[Path, bool]):
    """Pin all parents and existing files on Windows before checking or publishing bytes."""
    try:
        with ExitStack() as stack:
            try:
                guard = stack.enter_context(SourceWriteGuard(root, paths))
            except ValueError:
                raise ValueError('资源文件只读、被占用或路径不安全，请检查文件和目录权限。') from None
            yield guard
    except FileExistsError:
        raise ValueError(_EXISTS) from None
    except OSError:
        raise ValueError(_MISSING) from None


def _parents(guard: SourceWriteGuard, base: Path, destination: Path, *, create: bool) -> None:
    for name in destination.relative_to(base).parts:
        base /= name
        if create:
            base.mkdir(exist_ok=True)
        _check(base.lstat(), directory=True)
        guard.lock_directory(base)
        if _environment(base) or base.resolve(strict=True) != base:
            raise ValueError('不能在虚拟环境或目录别名中操作项目资源。')


def root_for(directory: Path, project_id: str, source_path: str | None) -> Path:
    """Use the bound folder as-is, or create a project-private folder for a detached copy."""
    try:
        if source_path:
            return _project_root(Path(source_path))
        if (not isinstance(project_id, str) or not re.fullmatch('[A-Za-z0-9_-]{1,128}', project_id)
                or ntpath.isreserved(project_id)):
            raise ValueError('项目标识无效。')
        root = _local(Path(directory).absolute()) / 'project-files' / project_id
        base = next((p for p in (root, *root.parents) if os.path.lexists(p)), None)
        if base is None:
            raise ValueError(_MISSING)
        with _guard(_directory(base), {}) as guard:
            _parents(guard, base, root, create=True)
        return _project_root(root)
    except OSError:
        raise ValueError(_MISSING) from None


def scan_files(root: Path, *, directories: list[str] | None = None) -> list[dict]:
    """List bounded resource metadata and optionally retain folders with no visible files."""
    try:
        root = _directory(Path(root))
        pending = [(root, 0)]
        results = []
        remaining = MAX_ENTRIES
        while pending and remaining and len(results) < MAX_FILES:
            folder, depth = pending.pop()
            try:
                _directory(folder)
                if _environment(folder):
                    continue
                with os.scandir(folder) as entries:
                    if directories is not None and depth:
                        directories.append(_relative(folder.relative_to(root).as_posix(), directory=True))
                    for entry in entries:
                        remaining -= 1
                        try:
                            info = entry.stat(follow_symlinks=False)
                            if stat.S_ISDIR(info.st_mode):
                                _check(info, directory=True)
                                if depth < 24 and not _ignored(entry.name):
                                    pending.append((Path(entry.path), depth + 1))
                            elif kind := _kind(entry.name):
                                # Windows DirEntry.stat reports zero links even for a regular file.
                                if info.st_nlink == 0:
                                    info = os.lstat(entry.path)
                                _check(info, directory=False)
                                label = _relative(Path(entry.path).relative_to(root).as_posix())
                                results.append({'path': label, 'size': info.st_size, 'kind': kind})
                        except (OSError, ValueError):
                            pass  # Ignore inaccessible, replaced or unsafe entries.
                        if not remaining or len(results) == MAX_FILES:
                            break
            except (OSError, ValueError):
                if folder == root:
                    raise
        return sorted(results, key=lambda row: row['path'].casefold())
    except OSError:
        raise ValueError(_MISSING) from None


def _existing(target: Path) -> os.stat_result:
    info = target.lstat()
    _check(info, directory=False)
    if target.resolve(strict=True) != target:
        raise ValueError(_UNSAFE)
    return info


def file_path(root: Path, path: str) -> Path:
    """Validate the real path of a preview resource, rejecting Python sources and aliases."""
    try:
        root = _directory(Path(root))
        target = root / _relative(path)
        _directory(target.parent)
        if any(_environment(p) for p in target.parents if p.is_relative_to(root)):
            raise ValueError('不能打开虚拟环境中的文件。')
        _existing(target)
        return target
    except OSError:
        raise ValueError(_MISSING) from None


def _bytes(target: Path, limit: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(open_source_fd(target, flags), 'rb') as handle:
        info = os.fstat(handle.fileno())
        _check(info, directory=False)
        raw = handle.read(min(limit, info.st_size) + 1)
        if len(raw) > limit:
            raise ValueError(f'文件超过 {limit // (1024 * 1024)} MiB 上限。')
        if len(raw) != info.st_size:
            raise ValueError(_CONFLICT)
        return raw


def _decode(raw: bytes) -> tuple[str, str]:
    for bom, codec in ((codecs.BOM_UTF8, 'utf-8-sig'), (codecs.BOM_UTF32_LE, 'utf-32-le'),
                       (codecs.BOM_UTF32_BE, 'utf-32-be'), (codecs.BOM_UTF16_LE, 'utf-16-le'),
                       (codecs.BOM_UTF16_BE, 'utf-16-be')):
        if raw.startswith(bom):
            encodings = (codec,)
            break
    else:
        encodings = ('utf-8', 'gbk', 'gb18030')
    for encoding in encodings:
        try:
            text = raw.decode(encoding)
            if text.encode(encoding) != raw or re.search(r'[\x00-\x08\x0b\x0e-\x1f]', text):
                continue
            if encoding.startswith(('utf-16', 'utf-32')):
                text = text.removeprefix('\ufeff')
            return text, encoding
        except UnicodeError:
            continue
    raise ValueError('无法安全读取文本，请检查编码或确认文件是否为二进制。')


def _normalize(text: str) -> str:
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _document(path: str, raw: bytes) -> dict:
    text, encoding = _decode(raw)
    first = re.search(r'\r\n|\r|\n', text)
    return {'path': path, 'kind': 'text', 'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
            'encoding': encoding, 'newline': first.group() if first else '\n', 'content': _normalize(text)}


def read_file(root: Path, path: str) -> dict:
    """Read editable text with LF editor content and a digest of the original disk bytes."""
    path = _relative(path)
    if _kind(Path(path).name) != 'text':
        raise ValueError('图片和二进制文件不能作为文本编辑。')
    target = file_path(root, path)
    with _guard(Path(root), {target: False}):
        return _document(path, _bytes(target, MAX_TEXT_BYTES))


def _encode(content: str, original: bytes) -> bytes:
    if not isinstance(content, str) or len(content) > MAX_TEXT_BYTES:
        raise ValueError('请输入 2 MiB 以内的文本。')
    text, encoding = _decode(original)
    content = _normalize(content)
    if content == _normalize(text):
        return original
    # Retain line endings by position, including files with mixed CRLF and LF.
    endings = iter(re.finditer(r'\r\n|\r|\n', text))
    first = next(endings, None)
    if first:
        pieces = content.split('\n', 1)
        if len(pieces) == 2:
            content = pieces[0] + first.group() + re.sub(
                '\n', lambda _: next(endings, first).group(), pieces[1])
    if encoding.startswith(('utf-16', 'utf-32')):
        content = '\ufeff' + content
    try:
        raw = content.encode(encoding)
    except UnicodeError:
        raise ValueError('新内容与原文件编码不兼容，请先转换为 UTF-8。') from None
    if len(raw) > MAX_TEXT_BYTES:
        raise ValueError('保存后的文本不能超过 2 MiB。')
    return raw


def _publish(guard: SourceWriteGuard, target: Path, raw: bytes, previous: bytes | None = None) -> None:
    if guard.enabled:
        if previous is None:
            guard.publish(target, raw)
        else:
            guard.replace(target, raw, target.stat().st_mode)
        return
    # Preserve no-clobber semantics outside Windows as well.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.reviewdesk-edit-', delete_on_close=False) as stage:
        stage.write(raw)
        stage.flush()
        os.fsync(stage.fileno())
        stage.close()
        if previous is None:
            os.link(stage.name, target)
        else:
            if _bytes(target, MAX_TEXT_BYTES) != previous:
                raise ValueError(_CONFLICT)
            os.chmod(stage.name, stat.S_IMODE(target.stat().st_mode))
            os.replace(stage.name, target)


def save_file(root: Path, path: str, content: str, expected_hash: str, *, sources: tuple[str, ...] = ()) -> dict:
    """Create exclusively for an empty hash, or edit only the exact bytes the user opened."""
    root, path = Path(root), _relative(path)
    _check_sources(path, sources)
    target = root / path
    if _kind(target.name) != 'text':
        raise ValueError('只能新建或编辑文本资源，图片和二进制文件请直接导入。')
    if not isinstance(expected_hash, str) or (expected_hash and not re.fullmatch('[a-f0-9]{64}', expected_hash)):
        raise ValueError('文件校验值无效，请重新打开文件。')
    if expected_hash:
        target = file_path(root, path)
    else:
        _project_root(root)
    with _guard(root, {target: True} if expected_hash else {}) as guard:
        _parents(guard, root, target.parent, create=not expected_hash)
        if not expected_hash and os.path.lexists(target):
            raise ValueError(_EXISTS)
        old = _bytes(target, MAX_TEXT_BYTES) if expected_hash else None
        if old is not None and hashlib.sha256(old).hexdigest() != expected_hash:
            raise ValueError(_CONFLICT)
        raw = _encode(content, old or b'')
        result = _document(path, raw)
        if raw != old:
            _publish(guard, target, raw, old)
        guard.commit()
        return result


def read_binary(root: Path, path: str) -> bytes:
    """Read bounded bytes from a validated project file without following links."""
    target = file_path(root, path)
    with _guard(root, {target: False}):
        return _bytes(target, 32 * 1024 * 1024)


def create_binary(root: Path, path: str, raw: bytes, *, sources: tuple[str, ...] = ()) -> dict:
    """Publish a new encoded file exclusively. Never replace Python sources or existing data."""
    root, path = _project_root(root), _relative(path)
    _check_sources(path, sources)
    target = root / path
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_IMPORT_BYTES:
        raise ValueError('转换的文件不能为空或超过 64 MiB。')
    kind = _kind(target.name)
    if kind not in ('image', 'binary'):
        raise ValueError('请选择图片或二进制文件格式。')
    with _guard(root, {}) as guard:
        _parents(guard, root, target.parent, create=True)
        if os.path.lexists(target):
            raise ValueError(_EXISTS)
        _publish(guard, target, raw)
        guard.commit()
    return {'path': path, 'size': len(raw), 'kind': kind}


def _empty_directory(folder: Path) -> None:
    _check(folder.lstat(), directory=True)
    if folder.resolve(strict=True) != folder:
        raise ValueError(_UNSAFE)
    with os.scandir(folder) as entries:
        if next(entries, None) is not None:
            raise ValueError('只能移动、重命名或删除空目录，请先移出其中的文件。')


def _move_empty(source: Path, destination: Path) -> None:
    # rmdir is an atomic emptiness check even if another process wrote after the preview.
    destination.mkdir()
    created = destination.lstat()
    try:
        source.rmdir()
    except OSError:
        if os.path.samestat(created, destination.lstat()):
            destination.rmdir()
        raise


def _move_file(guard: SourceWriteGuard, source: Path, destination: Path) -> None:
    if guard.enabled:
        guard.files[source].rename(destination)
        return
    # POSIX rename replaces an existing file. An exclusive link keeps late arrivals intact.
    os.link(source, destination, follow_symlinks=False)
    try:
        source.unlink()
    except OSError:
        if os.path.samestat(source.lstat(), destination.lstat()):
            destination.unlink()
        raise


def manage_path(root: Path, action: str, path: str, target: str = '', *,
                sources: tuple[str, ...] = ()) -> dict:
    """Manage project resources and empty folders. File deletion always requires the Recycle Bin."""
    if action not in ('mkdir', 'copy', 'move', 'delete', 'move_dir', 'delete_dir'):
        raise ValueError('不支持此文件操作。')
    root = _project_root(Path(root))
    directory = action in ('mkdir', 'move_dir', 'delete_dir')
    path = _relative(path, directory=directory)
    _check_sources(path, sources)
    source = root / path
    if action in ('copy', 'move', 'move_dir'):
        target = _relative(target, directory=directory)
        _check_sources(target, sources)
        destination = root / target
        if destination.is_relative_to(source):
            raise ValueError('请选择不同的目标，不能移入自身。')
    else:
        destination, target = source, path

    # Parent handles stay pinned through the shell operation. The shell itself must be
    # allowed to move the leaf, so only copy and rename own a handle on the file.
    files = {source: action == 'move'} if action in ('copy', 'move') else {}
    with _guard(root, files) as guard:
        if action != 'mkdir':
            _parents(guard, root, source.parent, create=False)
            if directory:
                _empty_directory(source)
            else:
                _existing(source)
        if action == 'delete':
            recycle_file(source)
        elif action == 'delete_dir':
            source.rmdir()
        else:
            raw = _bytes(source, MAX_IMPORT_BYTES) if action == 'copy' else None
            _parents(guard, root, destination.parent, create=True)
            if os.path.lexists(destination):
                raise ValueError(_EXISTS)
            if action == 'mkdir':
                destination.mkdir()
            elif action == 'move_dir':
                _move_empty(source, destination)
            elif raw is not None:
                _publish(guard, destination, raw)
            else:
                _move_file(guard, source, destination)
        guard.commit()
    return {'path': target}


def import_files(root: Path, paths: list[str], *, sources: tuple[str, ...] = ()) -> list[str]:
    """Copy selected local files byte-for-byte into the root, never overwrite or move sources."""
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_IMPORT_FILES:
        raise ValueError('请选择 1 至 100 个资源文件。')
    root = _project_root(Path(root))
    selected, seen = [], set()
    total = 0
    try:
        for value in paths:
            if not isinstance(value, str) or not value:
                raise ValueError('请选择本机文件。')
            source = _local(Path(value))
            _directory(source.parent)
            name = _relative(source.name)
            _check_sources(name, sources)
            size = _existing(source).st_size
            total += size
            if size > MAX_IMPORT_BYTES or total > MAX_TOTAL_BYTES:
                raise ValueError('导入的资源单个不能超过 64 MiB，合计不能超过 128 MiB。')
            if name.casefold() in seen or os.path.lexists(root / name):
                raise ValueError(_EXISTS)
            seen.add(name.casefold())
            selected.append(source)
    except OSError:
        raise ValueError(_MISSING) from None
    with _guard(root, dict.fromkeys(selected, False)) as guard:
        total = 0
        for source in selected:
            raw = _bytes(source, MAX_IMPORT_BYTES)
            total += len(raw)
            if total > MAX_TOTAL_BYTES:
                raise ValueError('导入的资源合计不能超过 128 MiB。')
            _publish(guard, root / source.name, raw)
        guard.commit()
    return [source.name for source in selected]

