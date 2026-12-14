"""User-confirmed examples, immutable suites and version-specific acceptance runs."""

import json
import keyword
import re
from uuid import uuid4

from .analysis import PYTHON_SUFFIXES
from .context import redact_secrets
from .models import utc_now

CASE_LIMIT = 10
TEXT_LIMIT = 2000
_EXAMPLE = re.compile(
    r'输入[ \t：:]*+((?:(?!输入)[^；;。\n]){1,2000}?)(?:时|应当|应|则)?'
    r'(返回|输出|打印)[ \t：:]*+([^；;。\n]{1,2000}?)(?=[，,][ \t]*+输入|[；;。\n]|$)')


def _clean(text, keys):
    for key in keys:
        if key:
            text = text.replace(key, '<REDACTED>')
    return redact_secrets(text)


def _keys(workspace):
    return [workspace.key(provider) for provider in ('deepseek', 'openai')]


def _suggest(program, keys):
    modules = {s['path']: s['qualified_name'] for s in program.get('symbols', []) if s['kind'] == 'module'}
    functions = [s for s in program.get('symbols', []) if s['kind'] == 'function'
                 and not s.get('is_async') and s['name'].isidentifier() and not s['name'].startswith('__')
                 and s['qualified_name'] == modules.get(s['path'], '') + '.' + s['name']]
    suggestions = []
    for block in program.get('generation', {}).get('requirements', []):
        text = block.get('text', '')
        path = block.get('path', '')
        for match in _EXAMPLE.finditer(text):
            raw, action, expected = match.groups()
            mode = 'function' if action == '返回' else 'stdio'
            target, name = path, ''
            if mode == 'function' and functions:
                symbol = min(functions, key=lambda s: (s['name'] not in text, s['path'] != path,
                             abs(s['start_line'] - block.get('start_line', 1)), s['path'], s['name']))
                target, name = symbol['path'], symbol['name']
            if mode == 'stdio':
                entries = [e['path'] for e in program.get('entry_points', [])]
                if path not in entries and len(entries) == 1:
                    target = entries[0]
            case = {'mode': mode, 'path': target, 'function': name,
                    'input': _clean(raw.rstrip('，, \t').strip(), keys), 'expected': _clean(expected.strip(), keys)}
            if case not in suggestions:
                suggestions.append(case)
            if len(suggestions) == CASE_LIMIT:
                return suggestions
    return suggestions


def _suite(row):
    return {'id': row['id'], 'revision_id': row['revision_id'], 'created_at': row['created_at'],
            'cases': json.loads(row['cases_json'])}


def _run(row):
    results = json.loads(row['results_json'])
    return {'revision_id': row['revision_id'], 'suite_id': row['suite_id'], 'created_at': row['created_at'],
            'results': results, 'passed': sum(item['passed'] for item in results), 'total': len(results)}


def history(workspace, revision_id: str) -> dict:
    """Read suggestions from this revision and recent records from its project alone."""
    with workspace.knowledge._connection() as db:
        revision = workspace.knowledge._revision(db, revision_id)
        project = revision['project_id']
        suites = [_suite(row) for row in db.execute('''SELECT s.* FROM acceptance_suites s
            JOIN revisions r ON s.revision_id=r.id WHERE r.project_id=?
            ORDER BY s.created_at DESC,s.rowid DESC LIMIT 20''', (project,))]
        runs = [_run(row) for row in db.execute('''SELECT a.* FROM acceptance_runs a
            JOIN revisions r ON a.revision_id=r.id WHERE r.project_id=?
            ORDER BY a.created_at DESC,a.rowid DESC LIMIT 20''', (project,))]
    suggestions = _suggest(json.loads(revision['program_json']), _keys(workspace))
    return {'revision_id': revision_id, 'suggestions': suggestions, 'suites': suites, 'runs': runs}


def _validate(db, revision_id, cases, keys):
    if not isinstance(cases, list) or not 1 <= len(cases) <= CASE_LIMIT:
        raise ValueError('每套验收用例应有 1 至 10 条。')
    fields = {'path': 500, 'function': 128, 'input': TEXT_LIMIT, 'expected': TEXT_LIMIT, 'mode': 8}
    for case in cases:
        if not isinstance(case, dict) or case.keys() != fields.keys():
            raise ValueError('验收用例字段不完整。')
        for key, limit in fields.items():
            value = case[key]
            if not isinstance(value, str) or len(value) > limit or '\x00' in value:
                raise ValueError('验收用例字段无效或超长。')
            if _clean(value, keys) != value:
                raise ValueError('验收用例可能包含敏感配置，请替换为虚构测试数据。')
        name = case['function']
        if case['mode'] == 'function':
            if not name.isidentifier() or keyword.iskeyword(name) or name.startswith('__'):
                raise ValueError('请填写一个合法的顶层函数名。')
        elif case['mode'] != 'stdio' or name:
            raise ValueError('标准输入输出用例请留空函数名。')
        if not case['path'].lower().endswith(PYTHON_SUFFIXES) or not db.execute(
                'SELECT 1 FROM source_files WHERE revision_id=? AND path=?', (revision_id, case['path'])).fetchone():
            raise ValueError('验收入口不在指定版本的 Python 源码中。')


def confirm_suite(workspace, *, revision_id: str, cases: list[dict]) -> dict:
    """Store exactly the reviewed examples. Confirmation never starts execution."""
    keys = _keys(workspace)
    with workspace.knowledge._connection(write=True) as db:
        workspace.knowledge._revision(db, revision_id, id_only=True)
        _validate(db, revision_id, cases, keys)
        identifier, created = uuid4().hex, utc_now()
        db.execute('INSERT INTO acceptance_suites VALUES (?,?,?,?)',
                   (identifier, revision_id, created, json.dumps(cases, ensure_ascii=False)))
    return {'id': identifier, 'revision_id': revision_id, 'created_at': created, 'cases': cases}


def start_run(workspace, *, revision_id: str, suite_id: str, confirmed: bool) -> str:
    """Run only explicitly confirmed examples, then compare to the same suite's last run."""
    if confirmed is not True:
        raise ValueError('运行验收会执行项目代码，请先明确确认。')
    keys = _keys(workspace)
    with workspace.knowledge._connection() as db:
        row = db.execute('''SELECT s.cases_json FROM acceptance_suites s
            JOIN revisions source ON source.id=s.revision_id
            JOIN revisions target ON target.project_id=source.project_id
            WHERE s.id=? AND target.id=? AND target.id=(
                SELECT id FROM revisions WHERE project_id=source.project_id
                ORDER BY created_at DESC,rowid DESC LIMIT 1)''', (suite_id, revision_id)).fetchone()
        if row is None:
            raise ValueError('请选择当前项目的验收套件和最新代码版本。')
        cases = json.loads(row['cases_json'])
        _validate(db, revision_id, cases, keys)

    def execute(job):
        from .acceptance_runner import run_cases

        workspace.store.update_job(job, 'running', 15, '正在运行已确认的验收用例')
        results = run_cases(workspace, revision_id, cases)
        if len(results) != len(cases):
            raise ValueError('验收未完整返回结果，请重试。')
        clean = []
        for result in results:
            clean.append({'passed': result['passed'] is True,
                          'actual': _clean(result['actual'], keys)[:TEXT_LIMIT],
                          'error': _clean(result['error'], keys)[:TEXT_LIMIT]})
        with workspace.knowledge._connection(write=True) as db:
            previous = db.execute('''SELECT * FROM acceptance_runs WHERE suite_id=?
                ORDER BY created_at DESC,rowid DESC LIMIT 1''', (suite_id,)).fetchone()
            identifier = uuid4().hex
            db.execute('INSERT INTO acceptance_runs VALUES (?,?,?,?,?)',
                       (identifier, revision_id, suite_id, utc_now(), json.dumps(clean, ensure_ascii=False)))
            current = db.execute('SELECT * FROM acceptance_runs WHERE id=?', (identifier,)).fetchone()
        return {**_run(current), 'previous': _run(previous) if previous is not None else None}

    return workspace.submit('acceptance', execute)
