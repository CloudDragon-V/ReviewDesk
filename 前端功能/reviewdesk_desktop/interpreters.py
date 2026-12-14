"""Read-only discovery and user-initiated operations on local Windows Python environments."""

import ctypes
import ntpath
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from itertools import islice
from pathlib import Path

from reviewdesk import module_manager as modules


def _local(path: Path) -> bool:
    return path.is_absolute() and not path.drive.startswith('\\\\') and '..' not in path.parts


def _link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _kind(path: Path) -> str:
    if path.parent.name.lower() == 'scripts' and (path.parent.parent / 'pyvenv.cfg').is_file():
        return '虚拟环境'
    return 'Conda' if (path.parent / 'conda-meta').is_dir() else '系统 Python'


def _directories(root: Path, limit: int = 128) -> Iterator[Path]:
    """Bound work on large folders. Never descend through project junctions."""
    if _local(root) and root.is_dir() and not _link(root):
        try:
            with os.scandir(root) as entries:
                for entry in islice(entries, limit):
                    if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                        yield Path(entry.path)
        except OSError:
            return


def _registered() -> Iterator[Path]:
    """PEP 514 CPython registrations, including custom installation directories."""
    if sys.platform != 'win32':
        return
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, r'Software\Python\PythonCore', 0, winreg.KEY_READ | view) as key:
                    for i in range(min(64, winreg.QueryInfoKey(key)[0])):
                        try:
                            version = winreg.EnumKey(key, i)
                            with winreg.OpenKey(key, version + r'\InstallPath') as folder:
                                yield Path(winreg.QueryValueEx(folder, '')[0]) / 'python.exe'
                        except (OSError, TypeError):
                            continue
            except OSError:
                continue


def _candidates(root: Path | None) -> Iterator[tuple[Path, str]]:
    if root and _local(root):
        for project in (root, *_directories(root)):
            for name in ('.venv', 'venv', 'env', '.env'):
                folder = project / name
                if folder.is_dir() and not _link(folder):
                    yield folder / 'Scripts/python.exe', '项目'
                    yield folder / 'python.exe', '项目'
    for name in ('VIRTUAL_ENV', 'CONDA_PREFIX'):
        if path := os.getenv(name):
            yield Path(path) / ('Scripts/python.exe' if name == 'VIRTUAL_ENV' else 'python.exe'), name
    if not getattr(sys, 'frozen', False):
        yield Path(getattr(sys, '_base_executable', sys.executable)), '本机'
    for path in os.get_exec_path()[:256]:
        yield Path(path.strip('"')) / 'python.exe', 'PATH'
    for exe in _registered():
        yield exe, '注册表'
    home = Path.home()
    for folder in (home / '.conda', home / 'miniconda3', home / 'anaconda3',
                   home / 'miniforge3', Path(os.getenv('ProgramData', '')) / 'anaconda3',
                   Path(os.getenv('ProgramData', '')) / 'miniconda3'):
        yield folder / 'python.exe', 'Conda'
        for env in _directories(folder / 'envs'):
            yield env / 'python.exe', 'Conda'
    for folder in (Path(os.getenv('LOCALAPPDATA', '')) / 'Programs/Python',
                   Path(os.getenv('LOCALAPPDATA', '')) / 'Python', Path(os.getenv('ProgramFiles', ''))):
        for child in _directories(folder, 256):
            if child.name.lower().startswith(('python', 'cpython')):
                yield child / 'python.exe', '本机'


def discover(root: Path | None, current: str = '', recent: list[str] | None = None) -> list[dict]:
    """Return unique candidates without launching interpreters, pip, Conda or the py launcher."""
    found: dict[Path, dict] = {}

    def add(path: Path, source: str) -> None:
        if not _local(path) or path in found or 'windowsapps' in str(path).lower().split('\\'):
            return
        try:
            if path.is_file() and not _link(path):
                exe = modules._python(str(path))
                if exe not in found:
                    found[exe] = {'path': str(exe), 'kind': _kind(exe), 'source': source}
        except (ValueError, OSError):
            pass

    if current:
        add(Path(current), '当前')
    for name in (recent or [])[:64]:
        if name:
            add(Path(name), '最近使用')
    for path, source in _candidates(root):
        add(path, source)
    return list(found.values())


def _executable(value: str) -> Path:
    path = Path(value)
    if not _local(path) or _link(path):
        raise ValueError('请选择本机 Python 解释器的绝对路径。')
    return modules._python(str(path))


def _bits(path: Path) -> int:
    """Read Windows executable bitness without running a second Python process."""
    result = ctypes.c_ulong()
    api = ctypes.WinDLL('kernel32', winmode=0x800).GetBinaryTypeW
    api.argtypes = (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong))
    api.restype = ctypes.c_int
    if not api(str(path), ctypes.byref(result)) or result.value not in (0, 6):
        raise ValueError('无法识别所选 Python 程序的系统架构。')
    return 64 if result.value == 6 else 32


def probe(path: str) -> dict:
    """Inspect one explicitly trusted Python in the same isolated mode as package management."""
    try:
        exe = _executable(path)
        bits = _bits(exe)
        info = modules.inspect_python(str(exe), include_packages=False)
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
        raise ValueError('无法启动解释器或检查超时，请核对权限和路径。') from error
    if not re.fullmatch(r'3\.\d+\.\d+(?:[a-z]+\d+)?', info['version']):
        raise ValueError('所选程序未返回有效的 Python 版本。')
    return {'path': str(exe), 'python': str(exe), 'kind': _kind(exe), 'bits': bits,
                'version': info['version'], 'pip': info['pip'], 'virtual': info['virtual']}


def create_venv(base: str, target: str) -> dict:
    """After explicit approval, create an offline virtual environment in a new or empty folder."""
    directory = Path(target)
    if (not _local(directory) or not directory.name or ntpath.isreserved(target)
            or any(_link(part) for part in (directory, *directory.parents))):
        raise ValueError('请选择本机绝对路径，环境目录及其上级不能是链接。')
    try:
        exe = _executable(base)
        directory.mkdir(parents=True, exist_ok=True)
        if any(directory.iterdir()) or directory.resolve() != directory:
            raise ValueError('请选择空目录或新目录，不能覆盖原有文件。')
    except OSError as error:
        raise ValueError('无法准备环境目录，请检查目录和写入权限。') from error
    try:
        modules._execute(exe, 'create', [str(directory)], 150)
        info = probe(str(directory / 'Scripts/python.exe'))
        if not info['virtual'] or not info['pip']:
            raise ValueError('新环境未通过虚拟环境和 pip 检查。')
        return info
    except (OSError, subprocess.TimeoutExpired, RuntimeError, ValueError) as error:
        # The directory belongs to the user. Never delete unrelated files added during creation.
        raise ValueError(f'创建未完成，请检查目录中保留的文件后再试。{error}') from error
