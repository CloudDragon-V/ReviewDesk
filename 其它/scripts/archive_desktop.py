"""Build the native desktop source and portable ZIPs from an explicit, scanned file list."""

import argparse
import ast
import json
import marshal
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = 'ReviewDeskDesktop'
EXE = NAME + '.exe'
RESOURCES = ('reviewdesk.ico', 'aurora.png')
FORBIDDEN = {
    '.git', '.venv', '.idea', '__pycache__', '.pytest_cache', '.ruff_cache', 'node_modules',
    'userdata', 'manuals', 'web', 'dist', '安装包', '运行文件', '构建缓存',
    'key.json', 'keys.json', 'secrets.json', 'credentials.json', 'settings.json',
    'workbench-instance.json', 'workbench.lock',
}
PATTERNS = (
    (b'sk-', rb'(?<![\w-])sk-(?:proj-)?[a-zA-Z0-9_-]{32,200}'),
    *((tag, rb'(?<!\w)' + tag + rb'[a-zA-Z0-9_]{36,255}')
      for tag in (b'ghp_', b'gho_', b'ghu_', b'ghs_', b'ghr_', b'github_pat_')),
    (b'AKIA', rb'(?<![A-Z0-9])AKIA[A-Z0-9]{16}(?![A-Z0-9])'),
    (b'ASIA', rb'(?<![A-Z0-9])ASIA[A-Z0-9]{16}(?![A-Z0-9])'),
    (b'PRIVATE KEY-----', rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----\s+[A-Za-z0-9+/=\r\n]{64,}'),
)


def desktop_metadata(root: Path) -> tuple[str, str]:
    """Read the native release and build identifiers without importing the application."""
    init = root / '前端功能/reviewdesk_desktop/__init__.py'
    values = {}
    for node in ast.parse(init.read_text(encoding='utf-8-sig')).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value.value, str):
                    values[target.id] = node.value.value
    release, build = values.get('VERSION', ''), values.get('BUILD', '')
    if not re.fullmatch(r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}', release):
        raise RuntimeError('原生桌面版版本号无效。')
    if not re.fullmatch(r'[0-9]{8}\.[0-9]+', build):
        raise RuntimeError('原生桌面版构建号无效。')
    return release, build


def version(root: Path) -> str:
    """Return the application version used for release file names."""
    return desktop_metadata(root)[0]


def release_directory(root: Path) -> str:
    """Match v09 through v099 while keeping multi-digit minor releases unambiguous."""
    value = version(root)
    major, minor, patch = value.split('.')
    if len(major) > 1 or len(minor) > 1:
        return 'v' + value
    return 'v' + major + minor + (patch if patch != '0' else '')


def _plain(path: Path, root: Path) -> None:
    if (not path.resolve().is_relative_to(root) or any(part.is_junction() or part.is_symlink()
            for part in (path, *path.parents) if part.is_relative_to(root))):
        raise RuntimeError('归档拒绝目录连接、符号链接或越界文件。')


def validate_release(root: Path) -> str:
    """Reject a mixed release before creating its build directory or collecting sources."""
    release, build = desktop_metadata(root)
    directory = release_directory(root)
    installer = root / '其它' / 'packaging' / directory / 'desktop.iss'
    verifier = root / '其它/scripts/check_desktop_install.ps1'
    for path in (installer, verifier):
        _plain(path, root)
    setup = installer.read_text(encoding='utf-8-sig')
    check = verifier.read_text(encoding='utf-8-sig').splitlines()
    app_id = re.search(r'^AppId=\{(\{[A-Fa-f0-9-]{36}\})$', setup, re.MULTILINE)
    if (not app_id or f'#define AppVersion "{release}"' not in setup.splitlines()
            or f"$desktopVersion = '{release}'" not in check or f"$desktopBuild = '{build}'" not in check
            or f"$desktopId = '{app_id[1]}_is1'" not in check):
        raise RuntimeError('原生应用、安装脚本与安装校验脚本的版本、构建号或安装标识不一致。')
    return directory


def _allowed(path: Path, root: Path) -> bool:
    rel = path.relative_to(root)
    blocked = ('.db', '.db-wal', '.db-shm', '.sqlite', '.sqlite3', '.log', '.key', '.pfx', '.pyc', '.p12')
    if path.suffix.lower() == '.pem' and rel.as_posix() != '_internal/certifi/cacert.pem':
        return False
    return (not any(p.casefold() in FORBIDDEN or p.casefold().startswith('.env') for p in rel.parts)
            and not path.name.casefold().endswith(blocked))


POND = Path('前端功能/web/src/assets/fishing')
DESKTOP_GUIDE = Path('其它/README_DESKTOP.md')


def desktop_pond_data(source: Path) -> bytes:
    """Derive the 2x native catalogue from the originals, keeping scene and audio intact."""
    if source.parent.name != 'catalog':
        return source.read_bytes()
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImageReader

    reader = QImageReader(str(source))
    size = reader.size()
    if size.isEmpty() or size.width() * size.height() > 16_777_216:
        raise ValueError(f'鱼塘图鉴尺寸无效：{source.name}')
    image = reader.read()
    if image.isNull():
        raise ValueError(f'无法读取鱼塘图鉴：{source.name}')
    if image.width() <= 512 and image.height() <= 400:
        return source.read_bytes()
    scaled = image.scaled(512, 400, Qt.AspectRatioMode.KeepAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not scaled.save(buffer, 'PNG'):
        raise RuntimeError(f'无法导出鱼塘图鉴：{source.name}')
    return bytes(buffer.data())


def pond_resources(root: Path) -> list[Path]:
    """Share only the exact fishing artwork and score, never the web application."""
    folder = root / POND
    manifest = folder / 'generation.json'
    _plain(manifest, root)
    files = [entry['file'] for entry in json.loads(manifest.read_text('utf8'))['assets']]
    if (len(files) != 122 or len(set(files)) != 122
            or not {'held-rod.png', 'pond-dawn.png', 'catalog/bobber.png'}.issubset(files)
            or any(not re.fullmatch(r'catalog/[a-z0-9-]+\.png', name)
                   for name in files if name not in ('held-rod.png', 'pond-dawn.png'))):
        raise RuntimeError('鱼塘贴图清单不完整。')
    paths = [folder / name for name in (*files, 'creek-reverie.wav')]
    for path in paths:
        _plain(path, root)
        if not path.is_file() or not 0 < path.stat().st_size <= 12 * 1024 * 1024:
            raise RuntimeError(f'鱼塘资源异常：{path.name}')
    return paths


def source_paths(root: Path) -> list[Path]:
    """Select only native entry points, shared Python backend, native tests and build support."""
    directory = validate_release(root)
    installer = f'其它/packaging/{directory}/desktop.iss'
    required = ['前端功能/desktop.py', '前端功能/reviewdesk_desktop/__init__.py',
                *(f'前端功能/resources/{name}' for name in RESOURCES),
                '后端功能/reviewdesk/workbench.py', '其它/scripts/archive_desktop.py', '其它/LICENSE',
                '其它/scripts/prepare_standalone_python.py', '其它/scripts/build_desktop.py',
                '其它/scripts/check_desktop_install.ps1',
                installer, f'其它/packaging/{directory}/使用说明.txt',
                '其它/requirements-desktop.txt', '其它/需求规则目录/原生桌面工作台.md']
    # In a standalone source archive the desktop guide already lives at the root.
    guide = root / DESKTOP_GUIDE
    if not guide.is_file():
        guide = root / 'README.md'
    _plain(guide, root)
    text = guide.read_text(encoding='utf-8-sig')
    for entry in ('其它/requirements-desktop.txt', '前端功能/desktop.py', '前端功能/启动软件.cmd'):
        if entry not in text or not (root / entry).is_file():
            raise RuntimeError(f'原生版源码说明与入口不匹配：{entry}')
    candidates = {root / name for name in required} | {guide}
    if not all(p.is_file() for p in candidates):
        raise RuntimeError('原生源码入口、资源、后端或归档脚本不完整。')
    for pattern in (
        '前端功能/reviewdesk_desktop/*.py', '前端功能/resources/reviewdesk.png',
        '前端功能/*桌面*.cmd', '前端功能/启动软件.cmd', '后端功能/reviewdesk/*.py',
        '其它/tests/test_desktop*.py', '其它/tests/test_snapshot_performance.py', '其它/tests/test_workflow_v5.py',
        '其它/scripts/*desktop*.py', '其它/scripts/*desktop*.ps1',
        '其它/requirements-desktop*.txt', f'其它/requirements-{directory}-lock.txt',
        '其它/*DESKTOP*.md', '其它/THIRD_PARTY_NOTICES.md',
        *(f'其它/示例项目/真实商品100条/{name}' for name in ('main.py', 'items.py', 'config.json', 'README.md')),
        '其它/需求规则目录/*桌面*.md', '其它/licenses/**/*', '其它/licenses-desktop/**/*',
    ):
        candidates.update(root.glob(pattern))
    allowed = {'.py', '.md', '.ico', '.png', '.txt', '.ps1', '.cmd', '.iss', '.spec', '.html', '.json', ''}
    result = []
    for path in sorted(candidates):
        if path.name in {'web_api.py', 'chat_stream.py'} or not path.is_file() or not _allowed(path, root):
            continue
        if path.suffix.lower() not in allowed or path.stat().st_size > 12 * 1024 * 1024:
            raise RuntimeError('原生源码清单包含异常文件。')
        _plain(path, root)
        if path.suffix.casefold() == '.cmd' and b'desktop.py' not in path.read_bytes().lower():
            continue
        result.append(path)
    result.extend([root / POND / 'generation.json', *pond_resources(root)])
    return result


def _unreadable_directory(error: OSError) -> None:
    # os.walk normally skips unreadable folders and would produce an incomplete portable ZIP.
    raise error


def portable_paths(bundle: Path) -> list[Path]:
    """Take the staged native payload only; fail on unexpected entries or user state."""
    if not (bundle / EXE).is_file() or not (bundle / '_internal').is_dir():
        raise RuntimeError('缺少原生桌面主程序或 _internal。')
    for name in RESOURCES:
        path = bundle / '_internal' / 'resources' / name
        _plain(path, bundle)
        source = ROOT / '前端功能' / 'resources' / name
        if not path.is_file() or path.stat().st_size != source.stat().st_size or path.read_bytes() != source.read_bytes():
            raise RuntimeError(f'便携包内资源缺失或与源码不一致：{name}')
    for source in pond_resources(ROOT):
        installed = bundle / '_internal/resources/fishing' / source.relative_to(ROOT / POND)
        _plain(installed, bundle)
        if not installed.is_file() or installed.read_bytes() != desktop_pond_data(source):
            raise RuntimeError(f'便携版鱼塘资源缺失或与构建结果不符：{source.name}')
    result = []
    for folder, dirs, files in os.walk(bundle, followlinks=False, onerror=_unreadable_directory):
        parent = Path(folder)
        if parent == bundle:
            roots = {'_internal', '需求规则目录', 'licenses-desktop', 'licenses'}
            names = {EXE, 'LICENSE', 'README.md', '使用说明.txt', 'DESKTOP_THIRD_PARTY_NOTICES.md',
                     'THIRD_PARTY_NOTICES.md'}
            if set(dirs) - roots or set(files) - names:
                raise RuntimeError('便携目录出现非本版的顶级文件或目录，请检查干净的发布目录。')
        for name in dirs + files:
            path = parent / name
            _plain(path, bundle)
            if not _allowed(path, bundle):
                raise RuntimeError('便携目录含用户状态、开发缓存、网页产物或密钥文件。')
        result.extend(parent / name for name in files)
    return sorted(result)


def _credentials() -> tuple[bytes, ...]:
    """Use the two application credentials only for in-memory exact comparisons."""
    sys.path.insert(0, str(ROOT / '后端功能'))
    from reviewdesk.storage import CredentialStore
    variants = set()
    for target in ('ReviewDesk/DeepSeek', 'ReviewDesk/OpenAI'):
        value = CredentialStore(target).get_key()
        if value:
            variants.update(value.encode(encoding) for encoding in ('utf8', 'utf-16-le', 'utf-16-be'))
            variants.add(json.dumps(value)[1:-1].encode())
            variants.add(''.join(f'\\u{ord(c):04x}' for c in value).encode())
    return tuple(variants)


def _scan(data: bytes, credentials: tuple[bytes, ...]) -> None:
    """Never include values, file names or offsets in credential failure messages."""
    if any(secret in data for secret in credentials):
        raise RuntimeError('命中已保存的应用密钥，拒绝归档。')
    for marker, pattern in PATTERNS:
        for encoding in ('utf8', 'utf-16-le', 'utf-16-be'):
            if marker.decode().encode(encoding) not in data:
                continue
            payload = data if encoding == 'utf8' else data.replace(b'\0', b'')
            if any(len(set(hit[0])) >= 12 for hit in re.finditer(pattern, payload)):
                raise RuntimeError('命中疑似令牌或私钥，拒绝归档。')


def _scan_program(exe: Path, credentials: tuple[bytes, ...]) -> int:
    """Also inspect the compressed PyInstaller application bytecode."""
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(exe))
    pyz = archive.open_embedded_archive(next(name for name in archive.toc if name.endswith('.pyz')))
    modules = [name for name in pyz.toc if name.split('.')[0] in {'reviewdesk', 'reviewdesk_desktop'}]
    if ('desktop' not in archive.toc or 'reviewdesk_desktop' not in modules
            or {'reviewdesk.web_api', 'reviewdesk.chat_stream'}.intersection(modules)):
        raise RuntimeError('程序不是预期的原生桌面入口或包含旧网页接口。')
    constants = pyz.extract('reviewdesk_desktop').co_consts
    if not all(value in constants for value in desktop_metadata(ROOT)):
        raise RuntimeError('便携程序内嵌版本或构建号与当前原生源码不一致。')
    _scan(archive.extract('desktop'), credentials)
    for name in modules:
        _scan(marshal.dumps(pyz.extract(name)), credentials)
    return len(modules) + 1


def _member(path: Path, root: Path, prefix: str) -> str:
    relative = path.relative_to(root)
    return 'README.md' if not prefix and relative == DESKTOP_GUIDE else prefix + relative.as_posix()


def _write(target, files, root, prefix, credentials):
    with zipfile.ZipFile(target, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files:
            _plain(path, root)
            name = _member(path, root, prefix)
            _scan(name.encode(), credentials)
            data = path.read_bytes()
            _scan(data, credentials)
            archive.writestr(name, data)


def _verify(archive_path, files, root, prefix, credentials):
    """Read every member without extracting paths; compare names, contents and ZIP CRCs."""
    expected = {_member(path, root, prefix): path for path in files}
    with zipfile.ZipFile(archive_path, 'r') as archive:
        if len(archive.infolist()) != len(expected) or set(archive.namelist()) != set(expected):
            raise RuntimeError('归档成员与本次原生文件清单不符。')
        for item in archive.infolist():
            path = expected[item.filename]
            _plain(path, root)
            if item.file_size != path.stat().st_size or (item.external_attr >> 16) & 0o170000 == 0o120000:
                raise RuntimeError('归档成员大小或类型不符。')
            data = archive.read(item)
            if data != path.read_bytes():
                raise RuntimeError('解包内容与原文件不一致。')
            _scan(item.filename.encode(), credentials)
            _scan(data, credentials)


def main() -> None:
    """Stage both inspected archives before publishing either one."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--verify-only', action='store_true', help='Inspect existing archives without modifying them.')
    args = parser.parse_args()
    bundle, output = args.bundle.resolve(), args.output.resolve()
    if args.bundle.is_symlink() or args.bundle.is_junction() or output.is_relative_to(bundle):
        raise RuntimeError('请输入独立的归档输出目录与真实程序目录。')
    source, portable = source_paths(ROOT), portable_paths(bundle)
    prefix = NAME + '-' + version(ROOT)
    src, app = prefix + '-Source.zip', prefix + '-Portable-win-x64.zip'
    if not args.verify_only and any((output / item).exists() for item in (src, app)):
        raise RuntimeError('输出目录已有本版归档，请先选择新的暂存目录。')
    credentials = _credentials()
    modules = _scan_program(bundle / EXE, credentials)
    if args.verify_only:
        _verify(output / src, source, ROOT, '', credentials)
        _verify(output / app, portable, bundle, NAME + '/', credentials)
    else:
        output.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output, prefix='desktop-archive-') as temp:
            stage = Path(temp)
            _write(stage / src, source, ROOT, '', credentials)
            _write(stage / app, portable, bundle, NAME + '/', credentials)
            for item in (src, app):
                (stage / item).rename(output / item)
    print(json.dumps({'source': src, 'portable': app, 'source_files': len(source), 'portable_files': len(portable),
                      'verified': args.verify_only,
                      'credential_scan': {'credential_available': bool(credentials), 'credential_hits': 0,
                                          'embedded_application_modules_checked': modules, 'api_called': False}}))


if __name__ == '__main__':
    main()
