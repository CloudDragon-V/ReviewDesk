"""Create a genuine Windows venv from the read-only, bundled CPython runtime."""

import ntpath
import os
import shutil
import sys
import zipfile
from pathlib import Path

from .module_manager import inspect_python, project_python

_LAUNCHER = 'venv/scripts/nt/venvlauncher.exe'


def _payload() -> tuple[Path, Path] | None:
    directory = getattr(sys, '_MEIPASS', '')
    if os.name != 'nt' or not getattr(sys, 'frozen', False) or not directory:
        return None
    root = Path(directory)
    runtime = root / 'python-runtime'
    wheels = list((root / 'wheels').glob('pip-*-py3-none-any.whl'))
    if (len(wheels) != 1 or not wheels[0].is_file()
            or not all((runtime / name).is_file() for name in ('python.exe', 'python314.dll', 'python314.zip'))):
        return None
    return runtime, wheels[0]


def available() -> bool:
    """Source checkouts continue to use their installed base interpreter."""
    return _payload() is not None


def _copy_runtime(runtime: Path, base: Path) -> None:
    # A strict ._pth prevents normal venv site startup, even for python -m pip.
    # Omit it only in this private copy. Managed children still use -I -S.
    def exclude(folder, names):
        for name in names:
            path = Path(folder) / name
            if path.is_symlink() or path.is_junction():
                raise ValueError('内置 Python 目录中存在文件链接，请检查软件安装。')
        return {'python314._pth', 'runtime-manifest.json'}

    shutil.copytree(runtime, base, ignore=exclude)


def _seed_pip(wheel: Path, packages: Path) -> None:
    """Only unpack CPython's pure-Python pip wheel. Never extract a user wheel here."""
    dist = f"pip-{wheel.name.split('-')[1]}.dist-info"
    with zipfile.ZipFile(wheel) as archive:
        entries = archive.infolist()
        if 'pip/__main__.py' not in archive.namelist() or f'{dist}/METADATA' not in archive.namelist():
            raise ValueError('软件内置的 pip 不完整，请重新安装。')
        for entry in entries:
            if entry.is_dir():
                continue
            parts = entry.filename.split('/')
            if (parts[0] not in ('pip', dist)
                    or any(part in ('', '.', '..') or '\\' in part or ntpath.isreserved(part) for part in parts)):
                raise ValueError('软件内置的 pip 文件格式无效。')
            target = packages.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, target.open('xb') as output:
                shutil.copyfileobj(source, output)


def create_bundled(directory: Path, project_id: str, *, confirmed: bool) -> dict:
    """Initialize a fresh project environment, never a system or app interpreter."""
    if confirmed is not True:
        raise ValueError('请确认创建项目虚拟环境。')
    payload = _payload()
    if payload is None:
        raise ValueError('没有可用的内置环境，请选择本机 Python 解释器。')
    runtime, wheel = payload
    library = Path(directory).absolute()
    if any(p.is_symlink() or p.is_junction() for p in (library, *library.parents, runtime, wheel.parent, wheel)):
        raise ValueError('项目库和内置运行时不能指向其他目录。')
    target = project_python(library, project_id)
    folder = target.parent.parent
    if any(folder.is_relative_to(p.resolve()) for p in (runtime.parent, Path(sys.executable).parent)):
        raise ValueError('项目环境不能写入软件安装目录。')
    try:
        folder.mkdir(parents=True)
    except FileExistsError:
        raise ValueError('项目环境已存在。请选择已有解释器，不会覆盖原环境。') from None
    created = folder.stat()
    try:
        base = folder / 'base'
        _copy_runtime(runtime, base)
        target.parent.mkdir()
        with zipfile.ZipFile(base / 'python314.zip') as archive, target.open('xb') as launcher:
            launcher.write(archive.read(_LAUNCHER))
        with (folder / 'pyvenv.cfg').open('x', encoding='utf-8') as config:
            config.write(f'home = {base}\ninclude-system-site-packages = false\n')
        _seed_pip(wheel, folder / 'Lib' / 'site-packages')
        info = inspect_python(str(target))
        if not info['virtual'] or not info['pip']:
            raise ValueError('无法验证新环境中的 pip。')
        return info
    except Exception as exc:
        # Clean only the exact directory we created, never a replacement or junction.
        if (not folder.is_symlink() and not folder.is_junction() and folder.is_dir()
                and os.path.samestat(created, folder.stat()) and folder.resolve() == folder):
            shutil.rmtree(folder, ignore_errors=True)
        if isinstance(exc, (zipfile.BadZipFile, KeyError)):
            raise ValueError('软件内置的运行时或 pip 损坏，请重新安装。') from exc  # noqa: TRY004 - corrupt archive
        raise
