"""Local Python modules and explicitly approved package operations on the selected interpreter."""

import ast
import base64
import json
import keyword
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .analysis import MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, PYTHON_SUFFIXES
from .execution_workflow import HANDSHAKE, _environment
from .runtime_process import spawn_owned

_PACKAGE = re.compile(r'[a-zA-Z0-9](?:[a-zA-Z0-9._-]*[a-zA-Z0-9])?(?:==[a-zA-Z0-9][a-zA-Z0-9.+_-]*)?')
_PYTHON = re.compile(r'python(?:[0-9]+(?:\.[0-9]+)?)?\.exe', re.IGNORECASE)
_LIMIT = 1024 * 1024

# No project imports or site startup during inspection. Only the approved install
# command activates site, verifies the selected prefix and starts its own pip.
_CHILD = r'''
import sys
if sys.stdin.buffer.readline() != b'REVIEWDESK_RUN\n':
    raise SystemExit(120)
import json, os
from pathlib import Path
action, *args = sys.argv[1:]
if sys.implementation.name != 'cpython' or sys.version_info < (3, 9):
    raise SystemExit(121)
if action == 'create':
    import venv
    venv.EnvBuilder(with_pip=True).create(args[0])
    raise SystemExit()
exe = Path(sys.executable).absolute()
venv_root = exe.parent.parent
is_venv = exe.parent.name.lower() == 'scripts' and (venv_root / 'pyvenv.cfg').is_file()
prefix = venv_root if is_venv else Path(sys.prefix)
packages = prefix / 'Lib' / 'site-packages'
if action in ('install', 'install-selected'):
    if not is_venv and action != 'install-selected':
        raise SystemExit(122)
    import site, runpy
    site.main()
    if (is_venv and sys.prefix == sys.base_prefix) or Path(sys.prefix).resolve() != prefix.resolve():
        raise SystemExit(122)
    if not (packages / 'pip' / '__main__.py').is_file():
        raise SystemExit(123)
    require = ['--require-virtualenv'] if is_venv else []
    sys.argv = ['pip', '--isolated', *require, '--disable-pip-version-check',
                '--no-input', '--no-cache-dir', 'install', '--quiet', '--no-user',
                '--only-binary=:all:', '--retries', '1', '--timeout', '20', *args]
    runpy.run_module('pip', run_name='__main__')
    raise SystemExit()
if args == ['summary']:
    print(json.dumps(dict(version=sys.version.split()[0], virtual=is_venv,
                          pip=(packages / 'pip' / '__main__.py').is_file(), packages=[])))
    raise SystemExit()
from importlib.metadata import distributions
items = []
for package in distributions(path=[str(packages)]):
    name = package.metadata.get('Name') or ''
    if not name:
        continue
    modules = (package.read_text('top_level.txt') or '').splitlines()
    if not modules:
        for item in package.files or ():
            first = item.parts[0]
            if len(item.parts) == 1 and first.endswith(('.py', '.pyw', '.pyd')):
                first = first.split('.')[0]
            if first.isidentifier() and not first.startswith('_'):
                modules.append(first)
                break
    names = [m for m in modules if m.isidentifier() and not m.startswith('_')]
    items.append([name[:150], (package.version or '')[:60], (names[0] if names else name.replace('-', '_'))[:150]])
    if len(items) >= 1500:
        break
print(json.dumps(dict(version=sys.version.split()[0], virtual=is_venv,
                      pip=(packages / 'pip' / '__main__.py').is_file(), packages=sorted(items)),
                 ensure_ascii=False))
'''


def _valid_part(value: str) -> bool:
    return value.isidentifier() and not keyword.iskeyword(value)


def module_name(path: str) -> str:
    """Translate a project-relative file into an absolute Python import name."""
    if not path.lower().endswith(PYTHON_SUFFIXES):
        return ''
    parts = path.rsplit('.', 1)[0].replace('\\', '/').split('/')
    if parts[-1] == '__init__':
        parts.pop()
    return '.'.join(parts) if all(map(_valid_part, parts)) else ''


def import_statement(name: str, alias: str = '') -> str:
    """Only permit a dotted module name and an optional Python identifier."""
    if len(name) > 500 or not all(map(_valid_part, name.split('.'))):
        raise ValueError('请填写模块名，例如 math、utils 或 package.tools。')
    if alias and (len(alias) > 128 or not _valid_part(alias)):
        raise ValueError('别名需要是合法的 Python 标识符。')
    return f'import {name}' + (f' as {alias}' if alias else '')


def insertion(text: str, name: str, alias: str = '') -> tuple[int, str]:
    """Return a zero-based insertion line without rewriting or saving the draft."""
    statement = import_statement(name, alias)
    if len(text) > MAX_FILE_BYTES:
        raise ValueError('当前文件过大，请先缩小文件再添加导入语句。')
    lines = text.split('\n')
    line = 0
    while line < len(lines) and (lines[line].lstrip().startswith('#')
                                 or not lines[line].strip() and line < len(lines) - 1):
        line += 1
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError, RecursionError):
        raise ValueError('当前文件有语法错误，请先修正，或手动复制导入语句。') from None
    for node in body:
        if isinstance(node, ast.Import) and any(
                item.name == name and (item.asname or '') == alias for item in node.names):
            raise ValueError('当前文件已包含这条导入语句。')
    for index, node in enumerate(body):
        if ((not index and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str))
                or (isinstance(node, ast.ImportFrom) and node.module == '__future__')):
            line = node.end_lineno or node.lineno
        else:
            break
    if line >= len(lines):
        return len(lines), '\n' + statement + '\n'
    return line, statement + '\n'


def read_modules(paths: list[str]) -> list[dict]:
    """Preserve original bytes and encoding for the existing append_files transaction."""
    if not 1 <= len(paths) <= MAX_FILES:
        raise ValueError('请选择有效数量的 Python 模块。')
    files, seen, total = [], set(), 0
    for filename in paths:
        path = Path(filename)
        if not path.is_file() or not module_name(path.name):
            raise ValueError('请选择模块名有效的 .py 或 .pyw 文件，例如 my_tools.py。')
        if path.name.casefold() in seen:
            raise ValueError('文件名重复，请先重命名。')
        with path.open('rb') as source:
            data = source.read(MAX_FILE_BYTES + 1)
        total += len(data)
        if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError('所选文件超出单文件 256 KiB 或项目 8 MiB 的限制。')
        seen.add(path.name.casefold())
        files.append({'path': path.name, 'content_base64': base64.b64encode(data).decode('ascii')})
    return files


def project_python(directory: Path, project_id: str) -> Path:
    """Use an application-managed location outside the imported source tree."""
    if not re.fullmatch('[0-9a-f]{32}', project_id):
        raise ValueError('当前项目标识无效。')
    root = Path(directory).resolve() / 'python-envs' / project_id
    for path in (root.parent, root, root / 'Scripts'):
        if path.is_symlink() or path.is_junction():
            raise ValueError('项目环境目录不能指向其他目录。')
    return root / 'Scripts' / 'python.exe'


def _python(filename: str) -> Path:
    path = Path(filename)
    if not path.is_absolute() or not _PYTHON.fullmatch(path.name) or not path.is_file():
        raise ValueError('请选择本机的 Python 解释器 python.exe。')
    path = path.resolve()
    bundle = getattr(sys, '_MEIPASS', '')
    if bundle and path.is_relative_to(Path(bundle).resolve()):
        raise ValueError('内置 Python 只提供标准库，请选择本机安装的 Python。')
    if 'windowsapps' in {part.casefold() for part in path.parts}:
        raise ValueError('请选择真实的 python.exe，不能使用商店启动别名。')
    return path


def suggest_python() -> str:
    """Suggest a base interpreter without launching it or changing PATH."""
    candidates = []
    if not getattr(sys, 'frozen', False):
        candidates.append(getattr(sys, '_base_executable', sys.executable))
    candidates.extend(str(Path(folder) / 'python.exe') for folder in os.get_exec_path() if folder)
    folder = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs/Python'
    candidates.extend(str(path) for path in sorted(folder.glob('Python*/python.exe'), reverse=True))
    for candidate in candidates:
        try:
            return str(_python(candidate))
        except (ValueError, OSError):
            continue
    return ''


def _execute(python: Path, action: str, args: list[str], timeout: int) -> str:
    command = [str(python), '-I', '-S', '-B', '-u', '-X', 'utf8', '-c', _CHILD, action, *args]
    with tempfile.TemporaryDirectory(prefix='reviewdesk-modules-') as temp:
        env = _environment()
        env.update(PIP_CONFIG_FILE=os.devnull, TEMP=temp, TMP=temp)
        process, tree = spawn_owned(command, cwd=temp, env=env)
        output = bytearray()

        def drain(pipe, capture):
            while data := pipe.read(16384):
                if capture and len(output) < _LIMIT:
                    output.extend(data[:_LIMIT - len(output)])

        threads = [threading.Thread(target=drain, args=(pipe, capture), daemon=True)
                   for pipe, capture in ((process.stdout, True), (process.stderr, False))]
        for thread in threads:
            thread.start()
        try:
            assert process.stdin is not None
            process.stdin.write(HANDSHAKE)
            process.stdin.close()
            process.wait(timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError('解释器未响应或操作超时。请核对环境后刷新列表。') from None
        finally:
            tree.close()
            process.wait(timeout=5)
            for thread in threads:
                thread.join(2)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream:
                    stream.close()
    if process.returncode:
        errors = {121: '请使用本机安装的 CPython 3.9 或更高版本。', 122: '安装目标与所选环境不一致，请重新选择解释器。',
                  123: '当前环境没有 pip。可创建带 pip 的项目环境。'}
        default = {'info': '无法读取解释器信息，请检查所选程序。',
                   'create': '创建环境失败，请确认本机 Python 包含 venv 和 ensurepip。',
                   'install': '安装失败。请检查网络、包名和版本，或确认 wheel 与 Python 和系统架构兼容。'}
        raise ValueError(errors.get(process.returncode, default.get(action, default['install'])))
    return output.decode('utf-8', 'replace')


def inspect_python(filename: str, *, include_packages: bool = True) -> dict:
    """Check the selected environment and enumerate distributions only for package views."""
    python = _python(filename)
    raw = _execute(python, 'info', [] if include_packages else ['summary'], 20)
    try:
        info = json.loads(raw)
        if (not isinstance(info, dict) or type(info['virtual']) is not bool or type(info['pip']) is not bool
                or not isinstance(info['version'], str) or not isinstance(info['packages'], list)
                or any(not isinstance(row, list) or len(row) != 3 or not all(isinstance(s, str) for s in row)
                       for row in info['packages'])):
            raise ValueError()
    except (KeyError, ValueError, RecursionError):
        raise ValueError('所选解释器没有返回有效的 Python 环境信息。') from None
    return {**info, 'python': str(python)}


def create_environment(directory: Path, project_id: str, base: str, *, confirmed: bool) -> dict:
    """Create a fresh project venv using only the base interpreter's bundled ensurepip."""
    if confirmed is not True:
        raise ValueError('请确认创建项目虚拟环境。')
    python = _python(base)
    target = project_python(directory, project_id)
    folder = target.parent.parent
    if folder.exists():
        raise ValueError('项目环境已存在。请选择已有解释器，不会覆盖原环境。')
    folder.mkdir(parents=True)
    try:
        _execute(python, 'create', [str(folder)], 150)
        info = inspect_python(str(target))
        if not info['virtual'] or not info['pip']:
            raise ValueError('无法验证新环境中的 pip。')
        return info
    except Exception:
        if (not folder.is_symlink() and not folder.is_junction()
                and folder.resolve() == Path(directory).resolve() / 'python-envs' / project_id):
            shutil.rmtree(folder, ignore_errors=True)
        raise


def package_args(package: str, wheel: str) -> list[str]:
    """Reject arbitrary command options, URLs, local projects and ambiguous requests."""
    if bool(package) == bool(wheel):
        raise ValueError('请指定一个包名或一个本地 wheel。')
    if package:
        if (len(package) > 180 or not _PACKAGE.fullmatch(package)
                or re.match(r'(?:sk-|gh[pousr]_|github_pat_|AIza|AKIA)[A-Za-z0-9_-]{16,}', package, re.IGNORECASE)):
            raise ValueError('请填写包名或指定版本，例如 requests 或 requests==2.32.5。')
        return [package]
    path = Path(wheel)
    if not path.is_absolute() or path.suffix.lower() != '.whl' or not path.is_file():
        raise ValueError('请选择有效的本地 .whl 文件。')
    return ['--no-index', '--no-deps', str(path.resolve())]


def install_package(filename: str, package: str = '', *, wheel: str = '', confirmed: bool,
                    allow_shared: bool = False, refresh: bool = True) -> dict:
    """Default to venv only. A shared installation needs explicit, path-specific consent."""
    if confirmed is not True:
        raise ValueError('请确认目标解释器和要安装的包。')
    args = package_args(package, wheel)
    python = _python(filename)
    if python == Path(sys.executable).resolve():
        raise ValueError('不可向应用自身的 Python 环境安装包，请创建项目环境。')
    # The child checks its real venv and prefix again, immediately before running pip.
    # A plan performs one cancellable operation per package and never displays a package list.
    virtual = python.parent.name.lower() == 'scripts' and (python.parent.parent / 'pyvenv.cfg').is_file()
    if not virtual and allow_shared is not True:
        raise ValueError('没有授权修改系统 Python。请先选择项目环境。')
    _execute(python, 'install' if virtual else 'install-selected', args, 180)
    return inspect_python(str(python)) if refresh else {}
