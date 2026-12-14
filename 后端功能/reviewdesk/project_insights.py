"""A static file graph and a separate, explicitly confirmed runtime measurement."""

import ast
from collections import Counter, defaultdict
import json
import math
from pathlib import PurePosixPath
from types import CodeType
import warnings

from .analysis import _shadowed_pyw
from .execution_workflow import MAX_STDIN_BYTES, _checked_path


MAX_NODES = 80
MAX_EDGES = 180
MAX_HOTSPOTS = 50
PROFILE_TIMEOUT = 10


def _imports(path, content, modules, entry):
    """Resolve syntax only, counting each target once per import statement."""
    directory = path.split('/')[:-1]
    tree = ast.parse(content, filename=path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bases = [(alias.name, None) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level > len(directory):
                continue
            parts = directory[:len(directory) - node.level + 1] if node.level else []
            if node.module:
                parts.append(node.module)
            bases = [('.'.join(parts), alias.name) for alias in node.names]
        else:
            continue
        targets = set()
        for base, name in bases:
            roots = [base]
            if entry and directory and not getattr(node, 'level', 0):
                roots.append('.'.join([*directory, base]))
            matches = set()
            for root in roots:
                # "from pkg import child" may name a submodule or a symbol in __init__.
                child = modules.get(root + '.' + name) if name else None
                matches.update(child or modules.get(root, ()))
            if len(matches) == 1:
                targets.update(matches)
        yield from targets - {path}


def architecture(workspace, revision_id: str) -> dict:
    """Summarize resolved cross-file calls and local imports for one immutable snapshot."""
    revision = workspace.knowledge.get_revision(revision_id)
    if revision['language'] != 'python':
        raise ValueError('项目架构目前只支持 Python 源码。')
    program = revision['program']
    sources = {source['path']: source['content'] for source in revision['sources']}
    entries = {entry['path'] for entry in program.get('entry_points', [])}
    symbols = Counter(s['path'] for s in program['symbols'] if s['kind'] != 'module')
    owners = {s['id']: s['path'] for s in program['symbols']}
    modules = defaultdict(set)
    shadowed = _shadowed_pyw(sources)
    for path in sources:
        if path in shadowed:
            continue
        parts = PurePosixPath(path).with_suffix('').parts
        if parts[-1] == '__init__':
            parts = parts[:-1]
        modules['.'.join(parts)].add(path)

    edges, weights, notes = {}, Counter(), []
    limited = False

    def add(source, target, kind):
        nonlocal limited
        if source == target or source not in sources or target not in sources:
            return
        pair = (source, target)
        if pair not in edges and len(edges) >= 10_000:
            limited = True
            return
        edge = edges.setdefault(pair, {'source': source, 'target': target, 'calls': 0, 'imports': 0})
        edge[kind] += 1
        weights[source] += 1
        weights[target] += 1

    for call in program['calls']:
        if call.get('resolved'):
            add(owners.get(call['source']), owners.get(call['target']), 'calls')
    skipped = {f['path'] for f in program['files'] if f.get('parse_error')}
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        for path, text in sources.items():
            if path in skipped or 'import' not in text:
                continue
            try:
                for target in _imports(path, text, modules, path in entries):
                    add(path, target, 'imports')
            except (SyntaxError, RecursionError, MemoryError, ValueError):
                skipped.add(path)
    ranked = sorted(sources, key=lambda path: (path not in entries, -weights[path], -symbols[path], path))
    nodes = [{'path': path, 'group': path.rpartition('/')[0] or '根目录',
              'entry': path in entries, 'symbols': symbols[path]} for path in ranked[:MAX_NODES]]
    visible = {node['path'] for node in nodes}
    links = [edge for (a, b), edge in edges.items() if a in visible and b in visible]
    links.sort(key=lambda e: (-e['calls'], -e['imports'], e['source'], e['target']))
    if skipped:
        notes.append(f'{len(skipped)} 个文件未能完整解析，相关依赖可能缺失。')
    if limited or len(ranked) > MAX_NODES or len(links) > MAX_EDGES:
        notes.append(f'项目较大，优先展示入口与关联较多的文件，最多 {MAX_NODES} 个文件、{MAX_EDGES} 条依赖。')
    return {'nodes': nodes, 'edges': links[:MAX_EDGES], 'warnings': notes}


# Read cProfile entries in the child itself. The host never opens a profile file,
# unpickles data, or exposes the program's stdin, stdout or traceback in a job.
_PROFILE = r'''
import cProfile, io, json, os, runpy, sys, time, types
if sys.stdin.buffer.readline() != b'REVIEWDESK_RUN\n':
    raise SystemExit(120)
request = json.load(sys.stdin.buffer)
root = os.getcwd()
entry = os.path.join(root, *request['entry_path'].split('/'))
sys.stdin = io.TextIOWrapper(io.BytesIO(request['stdin'].encode('utf-8')), encoding='utf-8')
sys.argv = [entry]
sys.path[:0] = [os.path.dirname(entry), root]
out, sys.stdout = sys.stdout, sys.stderr
profile = cProfile.Profile()
start = time.perf_counter()
profile.enable()
try:
    runpy.run_path(entry, run_name='__main__')
except SystemExit as error:
    if error.code not in (0, None):
        raise
finally:
    profile.disable()
elapsed = (time.perf_counter() - start) * 1000
rows = []
for stat in profile.getstats():
    code = stat.code
    if not isinstance(code, types.CodeType) or not os.path.isabs(code.co_filename):
        continue
    filename = os.path.normpath(code.co_filename)
    if not os.path.normcase(filename).startswith(os.path.normcase(root + os.sep)):
        continue
    path = filename[len(root)+1:].replace(os.sep, '/')
    rows.append(dict(path=path, line=code.co_firstlineno, name=code.co_name, calls=stat.callcount,
                     self_ms=round(stat.inlinetime * 1000, 4), total_ms=round(stat.totaltime * 1000, 4)))
rows.sort(key=lambda row: (-row['self_ms'], -row['total_ms'], row['path'], row['line']))
limit = request['limit']
out.write(json.dumps(dict(elapsed_ms=round(elapsed, 4), hotspots=rows[:limit], more=len(rows) > limit),
                     ensure_ascii=False, allow_nan=False, separators=(',', ':')))
'''


def _locations(content, path):
    """Allow only exact code object names and first lines from the saved source."""
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        stack = [compile(content, path, 'exec', dont_inherit=True)]
    locations = set()
    while stack:
        code = stack.pop()
        locations.add((code.co_firstlineno, code.co_name))
        stack.extend(item for item in code.co_consts if isinstance(item, CodeType))
    return locations


def _milliseconds(value, upper):
    return type(value) in (float, int) and 0 <= value <= upper and math.isfinite(value)


def _report(workspace, revision_id, entry_path, record, paths):
    if record['status'] == 'timed_out':
        raise ValueError('性能分析超时，已停止程序及其子进程。')
    if record['truncated']:
        raise ValueError('程序输出过多，未采用不完整的性能数据。')
    if record['status'] != 'succeeded':
        raise ValueError('程序运行失败，无法得到性能数据。请先在编译 / 运行中检查入口和输入。')
    try:
        data = json.loads(record['stdout_bytes'])
        if not isinstance(data, dict) or set(data) != {'elapsed_ms', 'hotspots', 'more'}:
            raise ValueError()
        elapsed = data['elapsed_ms']
        rows = data['hotspots']
        measured = (record['ended'] - record['started']) * 1000
        if (not _milliseconds(elapsed, min(PROFILE_TIMEOUT * 1000 + 100, measured + 1))
                or not isinstance(rows, list) or not 1 <= len(rows) <= MAX_HOTSPOTS
                or type(data['more']) is not bool):
            raise ValueError()
        locations = {}
        for row in rows:
            if not isinstance(row, dict) or set(row) != {'path', 'line', 'name', 'calls', 'self_ms', 'total_ms'}:
                raise ValueError()
            path = row['path']
            if (path not in paths or type(row['line']) is not int or not isinstance(row['name'], str)
                    or type(row['calls']) is not int or not 1 <= row['calls'] <= 2**53 - 1
                    or not _milliseconds(row['total_ms'], elapsed + 0.01)
                    or not _milliseconds(row['self_ms'], row['total_ms'])):
                raise ValueError()
            if path not in locations:
                _, source = workspace.knowledge.get_revision_source(revision_id, path)
                locations[path] = _locations(source['content'], path)
            if (row['line'], row['name']) not in locations[path]:
                raise ValueError()
        rows.sort(key=lambda item: (-item['self_ms'], -item['total_ms'], item['path'], item['line']))
    except (ValueError, TypeError, KeyError, RecursionError, SyntaxError, OverflowError):
        raise ValueError('性能数据格式或源码位置不匹配，已丢弃本次结果。') from None
    notes = [f'仅展示自身耗时最高的 {MAX_HOTSPOTS} 项。'] if data['more'] else []
    return {'revision_id': revision_id, 'entry_path': entry_path, 'elapsed_ms': elapsed,
            'hotspots': rows, 'warnings': notes}


def start_profile(workspace, *, revision_id: str, entry_path: str, stdin: str, confirmed: bool) -> str:
    """Profile only a confirmed, saved Python entry in an owned temporary child."""
    if confirmed is not True:
        raise ValueError('性能分析会实际执行项目代码，请先明确确认。')
    if _checked_path(entry_path) != entry_path:
        raise ValueError('请使用项目内的规范 Python 路径。')
    if not isinstance(stdin, str) or len(stdin.encode('utf-8')) > MAX_STDIN_BYTES:
        raise ValueError('标准输入最多为 64 KiB 文本。')
    project, source = workspace.knowledge.get_revision_source(revision_id, entry_path)
    if source is None or project['latest_revision_id'] != revision_id:
        raise ValueError('请选择最新保存版本中的 Python 入口文件。')

    def profile(job):
        workspace.store.update_job(job, 'running', 20, '正在临时副本中测量 Python 运行耗时')
        payload = json.dumps({'entry_path': entry_path, 'stdin': stdin, 'limit': MAX_HOTSPOTS})
        with workspace.execution().snapshot_runner(revision_id) as (paths, run):
            if entry_path not in paths:
                raise ValueError('性能分析入口不在当前版本中。')
            record = run(_PROFILE, payload, PROFILE_TIMEOUT)
        return _report(workspace, revision_id, entry_path, record, paths)

    return workspace.submit('profile', profile)
