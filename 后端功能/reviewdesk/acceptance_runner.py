"""Run explicitly confirmed examples on disposable copies. This is not a security sandbox."""

import json

from .acceptance import TEXT_LIMIT, _clean, _keys, _validate


CASE_TIMEOUT = 3
# Neither the expected value nor the suite is transmitted to the child. Load the
# standard-library harness before adding any submitted directory to sys.path.
_BOOTSTRAP = r'''
import io, json, os, runpy, sys, types
if sys.stdin.buffer.readline() != b'REVIEWDESK_RUN\n':
    raise SystemExit(120)
data = json.load(sys.stdin.buffer)
root = os.getcwd()
path = data['path']
entry = os.path.join(root, *path.split('/'))
name = data['function']
raw = data['input']
sys.argv = [entry]
sys.stdin = io.TextIOWrapper(io.BytesIO(('' if name else raw).encode('utf-8')), encoding='utf-8')
sys.path[:0] = [os.path.dirname(entry), root]
out, err = sys.stdout, sys.stderr
try:
    if not name:
        runpy.run_path(entry, run_name='__main__')
    else:
        # Function-mode logging is not part of the return value.
        sys.stdout = err
        try:
            args = json.loads(raw)
        except ValueError:
            args = raw
        if not isinstance(args, list):
            args = [args]
        module = os.path.splitext(path)[0].replace('/', '.')
        scope = runpy.run_path(entry, run_name=module)
        function = scope.get(name)
        if not isinstance(function, types.FunctionType) or function.__module__ != module:
            print('\nREVIEWDESK_FAILURE:MissingFunction', file=err)
            raise SystemExit(121)
        value = function(*args)
        out.write(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')))
except SystemExit:
    raise
except BaseException as error:
    print('\nREVIEWDESK_FAILURE:' + type(error).__name__, file=err)
    raise SystemExit(122)
'''

_ERROR_NAMES = frozenset('''ValueError TypeError IndexError ZeroDivisionError KeyError AssertionError
    NameError AttributeError RuntimeError StopIteration TimeoutError ImportError ModuleNotFoundError
    OSError FileNotFoundError MemoryError OverflowError RecursionError EOFError UnicodeError'''.split())


def _failed(error: str) -> dict:
    return {'passed': False, 'actual': '', 'error': error}


def _normalize(value: str) -> str:
    return value.replace('\r\n', '\n').replace('\r', '\n').rstrip('\n')


def _equal(left, right):
    """Compare JSON values without treating true and 1 as the same value."""
    if type(left) is not type(right):
        return type(left) in (float, int) and type(right) in (float, int) and left == right
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    return left == right


def _result(record: dict, case: dict, keys: list[str]) -> dict:
    if record['status'] == 'timed_out':
        return _failed('本例运行超时，已停止进程组。')
    if record['truncated']:
        return _failed('程序输出过多，无法完整比较。')
    if record['status'] != 'succeeded':
        # Never persist raw traceback, private paths, stderr, or arbitrary exception names.
        name = bytes(record['stderr_bytes']).rstrip().rpartition(b'\nREVIEWDESK_FAILURE:')[2].decode('utf-8', 'replace')
        if name == 'MissingFunction':
            return _failed('指定文件中未找到该顶层函数，请核对入口和函数名。')
        return _failed(f'程序运行失败（{name}）。' if name in _ERROR_NAMES else '程序运行失败，请检查代码和运行环境。')
    try:
        raw = record['stdout_bytes'].decode('utf-8')
        actual = json.loads(raw) if case['mode'] == 'function' else raw
        expected = case['expected']
        if isinstance(actual, str):
            actual = _normalize(actual)
            passed = actual == _normalize(expected)
        else:
            try:
                passed = _equal(actual, json.loads(expected))
            except ValueError:
                passed = False
            actual = json.dumps(actual, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        actual.encode('utf-8')
    except (ValueError, RecursionError):
        return _failed('结果不是可比较的 UTF-8 文本或 JSON 值，请核对入口和返回类型。')
    if len(actual) > TEXT_LIMIT:
        return _failed(f'实际输出超过 {TEXT_LIMIT} 字，未采用截断结果。')
    return {'passed': passed, 'actual': _clean(actual, keys)[:TEXT_LIMIT],
            'error': '' if passed else '实际结果与预期不一致。'}


def run_cases(workspace, revision_id: str, cases: list[dict]) -> list[dict]:
    """Validate before launch, run separately, and compare exclusively in the parent."""
    keys = _keys(workspace)
    with workspace.knowledge._connection() as db:
        _validate(db, revision_id, cases, keys)
    results = []
    with workspace.execution().snapshot_runner(revision_id) as (paths, run):
        if any(case['path'] not in paths for case in cases):
            raise ValueError('验收入口不在当前已保存的项目中。')
        for case in cases:
            payload = json.dumps({key: case[key] for key in ('path', 'function', 'input')})
            results.append(_result(run(_BOOTSTRAP, payload, CASE_TIMEOUT), case, keys))
    return results
