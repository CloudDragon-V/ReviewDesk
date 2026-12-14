"""Build only the native Windows one-folder bundle, without installing or publishing it."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from importlib import metadata
from pathlib import Path

SCRIPT = Path(__file__).resolve()
OTHER = SCRIPT.parents[1]
ROOT = OTHER.parent
FRONTEND = ROOT / '前端功能'
BACKEND = ROOT / '后端功能'
TOOLS = OTHER / '.venv' / 'Scripts'
PYTHON = TOOLS / 'python.exe'
ENTRY = FRONTEND / 'desktop.py'
ICON = FRONTEND / 'resources' / 'reviewdesk.ico'
AURORA = FRONTEND / 'resources' / 'aurora.png'
RESOURCES = (ICON, AURORA)
NAME = 'ReviewDeskDesktop'
DEPENDENCIES = ('PySide6-Essentials', 'shiboken6', 'ruff', 'ty')
BUILD_TOOLS = (
    'PyInstaller', 'pyinstaller-hooks-contrib', 'altgraph', 'packaging',
    'pywin32-ctypes', 'pefile', 'setuptools',
)
EXCLUDES = (
    'reviewdesk.web_api', 'reviewdesk.chat_stream', 'httpx', 'fastapi', 'starlette', 'uvicorn',
    'pydantic', 'pydantic_core',
    'webbrowser', 'tkinter', 'pytest', 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
    'PySide6.QtWebEngineQuick', 'PySide6.QtTest', 'ruff', 'ty',
)


def new_stage(name: str) -> Path:
    """Never overwrite an existing build or follow a junction to unrelated files."""
    # The isolated (-I) launcher does not add sibling build scripts to sys.path.
    if str(SCRIPT.parent) not in sys.path:
        sys.path.insert(0, str(SCRIPT.parent))
    from archive_desktop import validate_release

    if not re.fullmatch(r'native(?:-[A-Za-z0-9_-]{1,40})?', name):
        raise ValueError('Use native or a new name such as native-2 for --stage.')
    stage = OTHER / '构建缓存' / validate_release(ROOT) / name
    for path in (stage, *stage.parents):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f'Build directory traverses a filesystem link: {path}')
    if stage.exists():
        raise FileExistsError(f'Build directory already exists. Choose a new --stage. {stage}')
    stage.mkdir(parents=True)
    return stage


def environment(stage: Path) -> dict:
    """Restrict the DLL search path and keep build caches local to this invocation."""
    system = Path(os.environ['SystemRoot'])
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(('PYTHON', 'PYI', '_PYI', 'VIRTUAL_ENV', 'CONDA', 'QT_', 'QML'))}
    env.update(
        PATH=os.pathsep.join(map(str, (TOOLS, Path(sys.base_prefix), system / 'System32', system))),
        PYINSTALLER_CONFIG_DIR=str(stage / 'cache'),
        PYTHONIOENCODING='utf-8',
        PYTHONNOUSERSITE='1',
        PYTHONDONTWRITEBYTECODE='1',
    )
    return env


def collect_pip(stage: Path) -> dict:
    """Ship CPython's exact offline bootstrap wheel and all its license notices."""
    source = Path(sys.base_prefix) / 'Lib' / 'ensurepip' / '_bundled'
    wheels = list(source.glob('pip-*-py3-none-any.whl'))
    if len(wheels) != 1 or wheels[0].is_symlink() or not wheels[0].is_file():
        raise RuntimeError('The build requires exactly one CPython ensurepip wheel.')
    wheel = wheels[0]
    version = wheel.name.split('-')[1]
    dist = f'pip-{version}.dist-info'
    output = stage / 'licenses' / 'pip'
    output.mkdir()
    files = []
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        if ('pip/__main__.py' not in names or f'{dist}/licenses/LICENSE.txt' not in names
                or archive.testzip() is not None):
            raise RuntimeError('Incomplete ensurepip wheel or missing license.')
        for name in names:
            if not name.startswith(f'{dist}/licenses/') or name.endswith('/'):
                continue
            component = name.split('/')[-2] if '/_vendor/' in name else 'pip'
            target = output / f'{len(files) + 1:02d}-{component}-{Path(name).name}'
            with target.open('xb') as stream:
                stream.write(archive.read(name))
            files.append(target.relative_to(output.parent).as_posix())
    destination = stage / 'wheels'
    destination.mkdir()
    shutil.copy2(wheel, destination / wheel.name)
    return {'name': 'pip', 'version': version, 'files': files, 'role': 'private project environments'}


def collect_licenses(stage: Path) -> Path:
    """Collect local Qt notices and the exact licenses shipped with installed wheels."""
    output = stage / 'licenses'
    output.mkdir()
    for filename in ('GPL-3.0.txt', 'LGPL-3.0.txt', 'Qt-for-Python-notices.html'):
        shutil.copy2(OTHER / 'licenses' / filename, output / filename)
    shutil.copy2(Path(sys.base_prefix) / 'LICENSE.txt', output / 'PYTHON-LICENSE.txt')
    inventory = [collect_pip(stage)]
    for name in (*DEPENDENCIES, *BUILD_TOOLS):
        package = metadata.distribution(name)
        folder = output / name
        folder.mkdir()
        copies = []
        for path in package.files or ():
            if '.dist-info/' not in path.as_posix():
                continue
            if not any(word in path.name.lower() for word in ('license', 'copying', 'notice')):
                continue
            source = Path(str(package.locate_file(path)))
            target = folder / f'{len(copies) + 1:02d}-{source.name}'
            shutil.copy2(source, target)
            copies.append(target.relative_to(output).as_posix())
        if not copies:
            raise RuntimeError(f'No license texts found in the installed {name} distribution.')
        inventory.append({'name': name, 'version': package.version, 'files': copies,
                          'role': 'runtime' if name in DEPENDENCIES else 'build tool / bootloader'})
    (output / 'inventory.json').write_text(json.dumps(inventory, indent=2) + '\n', encoding='utf-8')
    qt = metadata.version('PySide6-Essentials')
    qt_series = '.'.join(qt.split('.')[:2])
    lines = [
        '# ReviewDesk Desktop · Third-party notices', '',
        'ReviewDesk application code uses the MIT license. Other components retain their respective licenses.',
        'The original license texts and component inventory are in _internal/licenses/.', '',
        f'- CPython {sys.version.split()[0]} includes the PSF license and additional notices in PYTHON-LICENSE.txt.',
        f'- Qt {qt}, PySide6 and Shiboken are loaded dynamically under the LGPLv3 and applicable component licenses.',
        '  Users may replace these libraries and reverse engineer the application to debug those modifications.',
        '  See LGPL-3.0.txt, GPL-3.0.txt and Qt-for-Python-notices.html.',
        (f'  [Qt source](https://download.qt.io/archive/qt/{qt_series}/{qt}/single/) and '
         '[PySide source](https://code.qt.io/cgit/pyside/pyside-setup.git/).'),
        '  [Qt for Python build instructions](https://doc.qt.io/qtforpython-6/building_from_source/index.html).',
        '- The original pip wheel from CPython ensurepip is in _internal/wheels/.',
        '  See _internal/licenses/pip/ for its license and the notices for its bundled components.',
        '- PyInstaller includes the GPL bootloader exception. See its COPYING.txt in the component directory.', '',
        '| Component | Version | Role |', '| --- | --- | --- |',
    ]
    lines += [f"| {item['name']} | {item['version']} | {item['role']} |" for item in inventory]
    notices = stage / 'THIRD_PARTY_NOTICES.md'
    notices.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return notices


def build(stage: Path) -> Path:
    from archive_desktop import POND, desktop_pond_data, pond_resources

    env = environment(stage)
    pond = pond_resources(ROOT)
    runtime = stage / 'python-runtime'
    notices = collect_licenses(stage)
    subprocess.run([PYTHON, '-B', '-X', 'utf8', SCRIPT.with_name('prepare_standalone_python.py'),
                    '--source', sys.base_prefix, '--output', runtime], cwd=ROOT, env=env, check=True)
    # Keep the build machine's local account path out of the distributed manifest.
    manifest = runtime / 'runtime-manifest.json'
    contents = json.loads(manifest.read_text(encoding='utf-8'))
    contents.pop('built_from_local_installation', None)
    with zipfile.ZipFile(runtime / 'python314.zip') as stdlib:
        if 'venv/scripts/nt/venvlauncher.exe' not in stdlib.namelist():
            raise RuntimeError('The standard library must include the Windows venv launcher.')
    manifest.write_text(json.dumps(contents, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    command = [
        PYTHON, '-B', '-X', 'utf8', '-m', 'PyInstaller', '--onedir', '--windowed', '--noupx',
        '--name', NAME, '--paths', FRONTEND, '--paths', BACKEND,
        '--distpath', stage / 'dist', '--workpath', stage / 'pyinstaller',
        '--specpath', stage, '--icon', ICON,
    ]
    for name in ('ruff.exe', 'ty.exe'):
        command.extend(['--add-binary', f'{TOOLS / name};tools'])
    for resource in RESOURCES:
        command.extend(['--add-data', f'{resource};resources'])
    art = stage / 'fishing'
    for source in pond:
        target = art / source.relative_to(ROOT / POND)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(desktop_pond_data(source))
    command.extend(['--add-data', f'{art};resources/fishing'])
    for path, target in ((runtime, 'python-runtime'), (stage / 'wheels', 'wheels'),
                         (stage / 'licenses', 'licenses'),
                         (OTHER / 'LICENSE', '.'), (notices, '.')):
        command.extend(['--add-data', f'{path};{target}'])
    for module in EXCLUDES:
        command.extend(['--exclude-module', module])
    subprocess.run([*command, ENTRY], cwd=ROOT, env=env, check=True, stdin=subprocess.DEVNULL)
    bundle = stage / 'dist' / NAME
    for resource in RESOURCES:
        installed = bundle / '_internal' / 'resources' / resource.name
        if not installed.is_file() or installed.read_bytes() != resource.read_bytes():
            raise RuntimeError(f'Missing or stale bundled resource: {resource.name}')
    for source in pond:
        installed = bundle / '_internal/resources/fishing' / source.relative_to(ROOT / POND)
        if not installed.is_file() or installed.read_bytes() != (art / source.relative_to(ROOT / POND)).read_bytes():
            raise RuntimeError(f'Missing or stale fishing resource: {source.name}')
    for wheel in (stage / 'wheels').glob('*.whl'):
        if (bundle / '_internal' / 'wheels' / wheel.name).read_bytes() != wheel.read_bytes():
            raise RuntimeError('CPython ensurepip wheel changed while building.')
    shutil.copy2(notices, bundle / notices.name)
    return bundle


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', default='native', help='Fresh stage for this native release, e.g. native-final.')
    args = parser.parse_args()
    if os.name != 'nt':
        raise RuntimeError('This build requires Windows.')
    if Path(sys.executable).absolute() != PYTHON:
        subprocess.run([PYTHON, '-I', '-B', '-X', 'utf8', SCRIPT, *sys.argv[1:]], cwd=ROOT, check=True)
        return
    if sys.version_info[:2] != (3, 14) or sys.maxsize <= 2**32:
        raise RuntimeError('Use the project Windows x64 Python 3.14 environment.')
    for path in (ENTRY, *RESOURCES, TOOLS / 'ruff.exe', TOOLS / 'ty.exe', OTHER / 'LICENSE'):
        if not path.is_file():
            raise FileNotFoundError(path)
    with AURORA.open('rb') as image:
        if image.read(8) != b'\x89PNG\r\n\x1a\n':
            raise ValueError('The desktop background must be a PNG file.')
    print(build(new_stage(args.stage)))


if __name__ == '__main__':
    main()
