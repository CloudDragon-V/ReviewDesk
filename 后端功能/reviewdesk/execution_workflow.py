"""Explicit local Python compilation and managed execution; never a sandbox."""
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
import io
import math
import ntpath
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import tokenize
from uuid import uuid4
import warnings

from .analysis import PYTHON_SUFFIXES
from .editor_workflow import _check_local_chain, _local_path
from .generation_workflow import _check_frozen, _freeze
from .intent_precompile import scan_requirements
from .knowledge import _relative_path
from .runtime_process import spawn_owned

MAX_OUTPUT_BYTES = 128 * 1024
MAX_STDIN_BYTES = 64 * 1024
MAX_TIMEOUT_SECONDS = 300
DESKTOP_MAX_TIMEOUT_SECONDS = 1800
HANDSHAKE = b'REVIEWDESK_RUN\n'
_BOOTSTRAP = r'''
import sys
if sys.stdin.buffer.readline() != b'REVIEWDESK_RUN\n':
    raise SystemExit(120)
data = sys.stdin.buffer.read()
import io, os, runpy
sys.stdin = io.TextIOWrapper(io.BytesIO(data), encoding='utf-8')
root, entry, external = sys.argv[1:4]
if external == '1':
    import site
    site.main()
sys.path[:0] = [os.path.dirname(entry), root]
sys.argv = [entry, *sys.argv[4:]]
runpy.run_path(entry, run_name='__main__')
'''
_PROBE = r'''
import sys
if sys.stdin.buffer.readline() != b'REVIEWDESK_RUN\n':
    raise SystemExit(120)
import json
print('REVIEWDESK_PYTHON:' + json.dumps({'implementation': sys.implementation.name,
    'version': list(sys.version_info[:3])}))
'''


def _environment() -> dict[str, str]:
    """Avoid forwarding provider tokens and Python injection variables to children."""
    allowed = {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'TEMP', 'TMP',
               'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA',
               'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMDATA', 'OS', 'NUMBER_OF_PROCESSORS'}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    if getattr(sys, 'frozen', False):
        bundle = os.path.normcase(os.path.abspath(sys._MEIPASS))
        for key in list(env):
            if key.upper() == 'PATH':
                env[key] = os.pathsep.join(part for part in env[key].split(os.pathsep)
                    if part and not os.path.normcase(os.path.abspath(part)).startswith(bundle + os.sep)
                    and os.path.normcase(os.path.abspath(part)) != bundle)
    return env


def _checked_path(value: str) -> str:
    path = _relative_path(value)
    if Path(path).suffix.lower() not in PYTHON_SUFFIXES or any(ntpath.isreserved(part) for part in path.split('/')):
        raise ValueError('入口必须是项目内有效的 Python 文件。')
    return path


def _snapshot_bytes(path: str, content: str) -> bytes:
    """Honor PEP 263 when a Unicode upload is materialized as an actual .py file."""
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(content.encode('utf-8')).readline)
        data = content.encode(encoding)
        compile(data, path, 'exec', dont_inherit=True)
        return data
    except (LookupError, UnicodeError, SyntaxError, ValueError):
        raise ValueError(f'{path} 的源码内容与编码声明不兼容，请改为 UTF-8 后运行。') from None


def _write_all(stream, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        written = stream.write(remaining)
        if not written:
            raise OSError('标准输入管道提前关闭。')
        remaining = remaining[written:]


def _check_compile(files: dict[str, str], revision_id: str, includes_drafts: bool) -> dict:
    diagnostics, requirements = [], []
    try:
        requirements = scan_requirements(files)
    except ValueError as exc:
        diagnostics.append({'path': '', 'line': 0, 'column': 0, 'message': str(exc)[:1000]})
    checked = 0
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        for path, content in files.items():
            checked += 1
            try:
                compile(content, path, 'exec', dont_inherit=True)
            except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
                diagnostics.append({'path': path, 'line': getattr(exc, 'lineno', 0) or 0,
                    'column': getattr(exc, 'offset', 0) or 0,
                    'message': str(getattr(exc, 'msg', '无法编译此文件。'))[:1000]})
                if len(diagnostics) >= 200:
                    break
    status = 'blocked' if requirements else 'failed' if diagnostics else 'passed'
    return {'ok': status == 'passed', 'status': status, 'revision_id': revision_id,
            'files_checked': checked, 'includes_drafts': includes_drafts,
            'requirements': requirements, 'diagnostics': diagnostics}


def _compile_key(frozen: dict) -> tuple:
    """Remember only content digests. A cache hit never authorizes a launch or a write."""
    return (frozen['revision_id'], tuple(
        (path, item['disk_sha256'], hashlib.sha256(item['content'].encode('utf-8')).digest())
        for path, item in frozen['opened'].items()))


class ExecutionManager:
    """Keep at most one owned process tree and bounded session-only output."""

    def __init__(self, workspace):
        self.workspace = workspace
        self._lock = threading.RLock()
        self._runs = OrderedDict()
        self._active = None
        self._batch = None
        self._closed = False
        self._last_passed = None

    def runtime_info(self) -> dict:
        """Describe the bundled standard-library interpreter without executing it."""
        executable = (Path(sys._MEIPASS) / 'python-runtime' / 'python.exe'
                      if getattr(sys, 'frozen', False) else Path(sys.executable))
        label = '内置 Python（标准库）' if getattr(sys, 'frozen', False) else '当前 Python（标准库隔离模式）'
        return {'builtin': {'available': executable.is_file(), 'path': str(executable), 'label': label},
                'compile_python_version': '.'.join(map(str, sys.version_info[:3])),
                'max_timeout_seconds': MAX_TIMEOUT_SECONDS, 'max_output_bytes': MAX_OUTPUT_BYTES,
                'desktop_max_timeout_seconds': DESKTOP_MAX_TIMEOUT_SECONDS}

    def compile(self, revision_id: str, drafts: list[dict] | None = None) -> dict:
        """Compile raw editor snapshots in memory; do not import or execute sources."""
        with self.workspace.lock:
            frozen = _freeze(self.workspace, revision_id, drafts or [])
        result = _check_compile(frozen['files'], revision_id, bool(drafts))
        if not drafts and result['ok']:
            self._last_passed = _compile_key(frozen)
        return result

    def _interpreter(self, supplied: str) -> tuple[str, bool]:
        if not supplied:
            info = self.runtime_info()['builtin']
            if not info['available']:
                raise ValueError('内置 Python 运行时不可用，请选择本机 Python 解释器。')
            return info['path'], False
        if not isinstance(supplied, str) or '\x00' in supplied:
            raise ValueError('请选择 Python 解释器的绝对路径。')
        target = Path(supplied)
        if (not target.is_absolute() or target.suffix.lower() != '.exe' or not target.is_file()
                or target.name.casefold() in {'cmd.exe', 'powershell.exe', 'pwsh.exe', 'wscript.exe',
                    'cscript.exe', 'mshta.exe', 'rundll32.exe', 'regsvr32.exe', 'bash.exe', 'sh.exe'}):
            raise ValueError('解释器必须是本机 Python 的 .exe 文件，不能填写命令或参数。')
        executable = str(target.resolve())
        self._probe_interpreter(executable)
        return executable, True

    @staticmethod
    def _probe_interpreter(executable: str) -> None:
        """Probe a user-selected executable with isolated stdlib code and a deadline."""
        with tempfile.TemporaryDirectory(prefix='reviewdesk-python-probe-') as directory:
            process, tree = spawn_owned([executable, '-I', '-S', '-B', '-u', '-X', 'utf8', '-c', _PROBE],
                                        cwd=directory, env=_environment())
            collected = bytearray()

            def drain(stream, keep=False):
                while chunk := stream.read(4096):
                    if keep:
                        collected.extend(chunk[:max(0, 4096-len(collected))])

            readers = [threading.Thread(target=drain, args=(process.stdout, True), daemon=True),
                       threading.Thread(target=drain, args=(process.stderr,), daemon=True)]
            for reader in readers:
                reader.start()
            try:
                _write_all(process.stdin, HANDSHAKE)
                process.stdin.close()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                raise ValueError('Python 解释器验证失败或超时，请选择有效的 python.exe。') from None
            finally:
                tree.close()
                process.wait(timeout=5)
                for reader in readers:
                    reader.join(2)
                process.stdout.close()
                process.stderr.close()
            try:
                prefix = 'REVIEWDESK_PYTHON:'
                text = collected.decode('utf-8').strip()
                data = json.loads(text[len(prefix):]) if text.startswith(prefix) else {}
                valid = (process.returncode == 0 and data.get('implementation') == 'cpython'
                         and data.get('version', [0])[0] == 3)
            except (ValueError, UnicodeError, TypeError, IndexError):
                valid = False
            if not valid:
                raise ValueError('所选程序未返回有效的 Python 3 标识，请选择 python.exe。')

    @contextmanager
    def snapshot_runner(self, revision_id: str):
        """Reserve the runner for a batch of private checks of one saved revision."""
        stop, finished = threading.Event(), threading.Event()
        with self._lock:
            if self._closed:
                raise ValueError('运行管理器已关闭，请重新启动软件。')
            if self._active or self._batch:
                raise ValueError('已有程序正在运行，请等待结束或先停止。')
            self._batch = (stop, finished)
        try:
            with self.workspace.lock:
                frozen = _freeze(self.workspace, revision_id, [])
                self._require_compiled(frozen)
                executable, _ = self._interpreter('')
                files = {_checked_path(path): _snapshot_bytes(path, text) for path, text in frozen['files'].items()}
                if len({path.casefold() for path in files}) != len(files):
                    raise ValueError('源码路径存在大小写冲突，请重命名后再运行。')
                _check_frozen(self.workspace, frozen)

            def run(bootstrap: str, payload: str, timeout: float):
                if stop.is_set():
                    raise ValueError('本次检查已停止。')
                try:
                    with tempfile.TemporaryDirectory(prefix='reviewdesk-check-run-') as cwd:
                        for path, data in files.items():
                            target = Path(cwd) / path
                            target.parent.mkdir(parents=True, exist_ok=True)
                            with target.open('xb') as stream:
                                stream.write(data)
                        command = [executable, '-I', '-S', '-B', '-u', '-X', 'utf8', '-c', bootstrap]
                        env = dict(_environment(), TEMP=cwd, TMP=cwd, TMPDIR=cwd)
                        process, tree = spawn_owned(command, cwd=cwd, env=env, limited=True)
                        record = {'process': process, 'tree': tree, 'started': time.monotonic(),
                                  'stdout_bytes': bytearray(), 'stderr_bytes': bytearray(),
                                  'truncated': False, 'directory': None, 'stop_reason': None, 'stop_event': stop,
                                  'private': True}
                        self._monitor(record, payload, timeout)
                        return record
                except (OSError, ValueError) as exc:
                    raise ValueError('无法创建临时副本或受限 Python 进程，请检查系统权限和资源限制。') from exc

            yield frozenset(files), run
        finally:
            with self._lock:
                stop.set()
                self._batch = None
                finished.set()

    def _require_compiled(self, frozen: dict) -> None:
        key = _compile_key(frozen)
        if self._last_passed == key:
            return
        checked = _check_compile(frozen['files'], frozen['revision_id'], False)
        if checked['status'] == 'blocked':
            raise ValueError('项目仍有待实现的 ## 需求块，请先生成并应用代码后运行。')
        if not checked['ok']:
            raise ValueError('项目未通过编译检查，请先查看编译诊断。')
        self._last_passed = key

    def start(self, revision_id: str, entry_path: str, interpreter_path: str = '',
              args: list[str] | None = None, stdin: str = '', timeout_seconds: float = 30, *,
              desktop: bool = False) -> str:
        """Run saved files only, retaining the local folder's cwd and resource paths."""
        entry_path = _checked_path(entry_path)
        args = [] if args is None else args
        if (not isinstance(args, list) or len(args) > 32 or any(not isinstance(arg, str)
                or '\x00' in arg or len(arg) > 4096 for arg in args)
                or sum(len(arg) for arg in args) > 16384):
            raise ValueError('运行参数最多 32 项、共 16384 字符，不能包含空字节。')
        try:
            valid_stdin = isinstance(stdin, str) and len(stdin.encode('utf-8')) <= MAX_STDIN_BYTES
        except UnicodeError:
            valid_stdin = False
        if not valid_stdin:
            raise ValueError('标准输入最多为 64 KiB 文本。')
        limit = DESKTOP_MAX_TIMEOUT_SECONDS if desktop else MAX_TIMEOUT_SECONDS
        if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
                or not 1 <= timeout_seconds <= limit):
            raise ValueError(f'运行时限必须在 1 至 {limit} 秒之间。')
        with self._lock:
            if self._closed:
                raise ValueError('运行管理器已关闭，请重新启动软件。')
            if self._active or self._batch:
                raise ValueError('已有程序正在运行，请等待结束或先停止。')
            with self.workspace.lock:
                frozen = _freeze(self.workspace, revision_id, [])
                if entry_path not in frozen['files']:
                    raise ValueError('入口不在当前项目的源码清单中。')
                self._require_compiled(frozen)
                interpreter, external = self._interpreter(interpreter_path)
                _, project = _check_frozen(self.workspace, frozen)
                directory = None
                if project.get('source_path'):
                    cwd = str(Path(project['source_path']).absolute())
                    _check_local_chain(Path(cwd))
                    entry = str(_local_path(cwd, entry_path))
                    source_mode = 'local_folder'
                else:
                    encoded = {_checked_path(relative): _snapshot_bytes(relative, content)
                               for relative, content in frozen['files'].items()}
                    if desktop:
                        from .desktop_runtime import DesktopSources
                        directory = DesktopSources(self.workspace.directory, frozen['project_id'], encoded)
                    else:
                        directory = tempfile.TemporaryDirectory(prefix='reviewdesk-run-')
                        try:
                            for relative, data in encoded.items():
                                target = Path(directory.name).joinpath(*relative.split('/'))
                                target.parent.mkdir(parents=True, exist_ok=True)
                                target.write_bytes(data)
                        except BaseException:
                            directory.cleanup()
                            raise
                    cwd = directory.name
                    entry = str(Path(cwd).joinpath(*entry_path.split('/')))
                    source_mode = 'workspace_copy'
            identifier = uuid4().hex
            # -B prevents writes but Python still reads old same-size, same-second .pyc files.
            # A fresh cache namespace per desktop run forces imports to use the saved sources.
            fresh = ['-X', 'pycache_prefix=' + str(Path(cwd) / ('.reviewdesk-' + identifier))] if desktop else []
            command = [interpreter, '-I', '-S', '-B', '-u', '-X', 'utf8', *fresh, '-c', _BOOTSTRAP,
                       cwd, entry, '1' if external else '0', *args]
            try:
                process, tree = spawn_owned(command, cwd=cwd, env=_environment())
            except (OSError, ValueError) as exc:
                if directory:
                    directory.cleanup()
                raise ValueError('无法启动并接管 Python 运行进程，请检查解释器或系统进程限制。') from exc
            record = {'run_id': identifier, 'project_id': frozen['project_id'], 'status': 'running',
                'revision_id': revision_id, 'entry_path': entry_path, 'interpreter': interpreter,
                'cwd': cwd, 'source_mode': source_mode, 'stdout_bytes': bytearray(), 'stderr_bytes': bytearray(),
                'exit_code': None, 'truncated': False, 'message': '程序正在运行。',
                'started': time.monotonic(), 'ended': None, 'process': process, 'tree': tree,
                'directory': directory, 'stop_reason': None, 'stop_event': threading.Event()}
            self._runs[identifier] = record
            self._active = identifier
            while len(self._runs) > 20:
                self._runs.popitem(last=False)
            thread = threading.Thread(target=self._monitor, args=(record, stdin, float(timeout_seconds)),
                                      name='reviewdesk-python-run', daemon=True)
            record['thread'] = thread
            thread.start()
            return identifier

    def _read_output(self, record: dict, stream, key: str) -> None:
        try:
            while chunk := stream.read(4096):
                with self._lock:
                    room = MAX_OUTPUT_BYTES-len(record[key])
                    record[key].extend(chunk[:room])
                    if len(chunk) > room:
                        record['truncated'] = True
        except (OSError, ValueError):
            # The stream can be closed during an explicit stop or shutdown.
            pass

    def _monitor(self, record: dict, stdin: str, timeout: float) -> None:
        process, tree = record['process'], record['tree']
        readers = [threading.Thread(target=self._read_output, args=(record, stream, key), daemon=True)
                   for stream, key in ((process.stdout, 'stdout_bytes'), (process.stderr, 'stderr_bytes'))]
        for reader in readers:
            reader.start()

        def feed():
            try:
                _write_all(process.stdin, HANDSHAKE + stdin.encode('utf-8'))
            except (BrokenPipeError, OSError, ValueError):
                pass
            finally:
                try:
                    process.stdin.close()
                except (OSError, ValueError):
                    pass

        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
        failure = ''
        try:
            while process.poll() is None:
                if record.get('private') and record['truncated']:
                    tree.terminate()
                    break
                if time.monotonic()-record['started'] >= timeout:
                    with self._lock:
                        record['stop_reason'] = record['stop_reason'] or 'timed_out'
                    tree.terminate()
                    break
                if record['stop_event'].wait(.04):
                    tree.terminate()
                    break
            process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            failure = '运行进程未能正常结束，已停止该进程组。'
        finally:
            try:
                tree.close()  # Also end grandchildren if the entry script returned first.
                process.wait(timeout=5)
                writer.join(2)
                for reader in readers:
                    reader.join(2)
            except (OSError, subprocess.TimeoutExpired):
                failure = '停止进程组失败，请检查系统进程状态。'
            for stream in (process.stdin, process.stdout, process.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
            if record['directory']:
                try:
                    record['directory'].cleanup()
                except OSError:
                    failure = '程序已结束，运行副本被改动或占用，已保留。请检查工作目录。'
            with self._lock:
                record['exit_code'] = process.returncode
                record['ended'] = time.monotonic()
                record['status'] = record['stop_reason'] or ('succeeded' if process.returncode == 0 and not failure else 'failed')
                record['message'] = failure or {'succeeded': '程序已正常退出。', 'failed': '程序以错误状态退出，请查看标准错误。',
                    'cancelled': '已停止程序及其子进程。', 'timed_out': '运行超过时限，已停止程序及其子进程。'}[record['status']]
                if record['truncated']:
                    record['message'] += ' 输出超过每路 128 KiB，显示内容已截断。'
                self._active = None

    def get(self, run_id: str) -> dict:
        """Return bounded stdout/stderr snapshots, never persistence records."""
        with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                raise ValueError('运行记录不存在或已经从本次会话移除。')
            result = {key: record[key] for key in ('run_id', 'project_id', 'status', 'revision_id',
                'entry_path', 'interpreter', 'cwd', 'source_mode', 'exit_code', 'truncated', 'message')}
            for key in ('stdout', 'stderr'):
                text = record[key + '_bytes'].decode('utf-8', errors='replace')
                result[key] = text.encode('utf-8')[:MAX_OUTPUT_BYTES].decode('utf-8', errors='ignore')
            result['elapsed_seconds'] = round((record['ended'] or time.monotonic())-record['started'], 3)
            return result

    def list_runs(self) -> dict:
        with self._lock:
            return {'runs': [self.get(identifier) for identifier in reversed(self._runs)], 'active_id': self._active}

    def has_active(self) -> bool:
        with self._lock:
            return self._active is not None or self._batch is not None

    def stop(self, run_id: str) -> dict:
        with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                raise ValueError('运行记录不存在或已经结束。')
            if record['status'] == 'running':
                record['stop_reason'] = record['stop_reason'] or 'cancelled'
                record['stop_event'].set()
            thread = record['thread']
        thread.join(10)
        return self.get(run_id)

    def close(self) -> None:
        """Terminate owned user programs and wait for drain/temporary-copy cleanup."""
        with self._lock:
            self._closed = True
            active = self._active
            batch = self._batch
        if batch:
            stop, finished = batch
            stop.set()
            if not finished.wait(10):
                raise RuntimeError('后台检查尚未完全停止，不能释放运行管理器。')
        if active:
            self.stop(active)
            with self._lock:
                thread = self._runs[active]['thread']
            thread.join(10)
            if thread.is_alive():
                raise RuntimeError('运行进程尚未完全停止，不能释放运行管理器。')
