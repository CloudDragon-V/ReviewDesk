"""Advisory, offline diagnostics for the editor snapshot and a generated proposal."""

from collections import defaultdict, deque
from subprocess import SubprocessError

from .context import source_lines

MAX_PER_GROUP = 200


def _public(program: dict) -> dict:
    """Index module-level definitions and public methods, including constructors."""
    modules = {s['path']: s['qualified_name'] for s in program['symbols'] if s['kind'] == 'module'}
    result = {}
    for s in program['symbols']:
        if s['kind'] == 'module' or s['is_lambda']:
            continue
        parts = s['qualified_name'].removeprefix(modules[s['path']] + '.').split('.')
        if (len(parts) > 2 or (len(parts) == 2 and s['kind'] != 'method')
                or parts[0].startswith('_') or (s['name'].startswith('_') and s['name'] != '__init__')):
            continue
        key = (s['path'], s['qualified_name'])
        result[key] = None if key in result else s
    return result


def _incompatible(old: dict, new: dict) -> str:
    if old['kind'] != new['kind'] or old['is_async'] != new['is_async'] or old['is_generator'] != new['is_generator']:
        return '定义种类、异步方式或生成器行为发生变化'
    if old['kind'] == 'class':
        return '类继承关系发生变化' if old['signature'] != new['signature'] else ''
    if old['return_annotation'] and old['return_annotation'] != new['return_annotation']:
        return '公开返回类型标注发生变化'
    before = {p['name']: p for p in old['parameters']}
    after = {p['name']: p for p in new['parameters']}
    for name, param in before.items():
        if name not in after:
            return f'参数 {name} 被删除或改名'
        other = after[name]
        if param['default'] and param['default'] != other['default']:
            return f'参数 {name} 的默认值被修改或移除'
        if param['annotation'] and param['annotation'] != other['annotation']:
            return f'参数 {name} 的类型标注发生变化'
        if param['description'].split('；')[0] != other['description'].split('；')[0]:
            return f'参数 {name} 的传入方式发生变化'
    for name, param in after.items():
        if name not in before and not name.startswith('*') and not param['default']:
            return f'增加必填参数 {name}'

    def positional(params):
        return [name for name, p in params.items() if p['description'].startswith(('仅限位置', '位置或关键字'))]

    original = positional(before)
    if positional(after)[:len(original)] != original:
        return '位置参数顺序发生变化'
    return ''


def _api_changes(before: dict, after: dict, warnings: list[str]) -> list[dict]:
    left, right = _public(before), _public(after)
    failed = {f['path'] for p in (before, after) for f in p['files'] if f.get('parse_error')}
    if failed:
        warnings.append(f'API 静态解析未完成，跳过 {len(failed)} 个文件的接口比较。')
    callers = {}
    for program in (before, after):
        for call in program['calls']:
            if call.get('resolved'):
                callers[call['target']] = f"{call['path']}:{call['line']}"
    issues = []
    for key, old in left.items():
        if key[0] in failed:
            continue
        if old is None or (key in right and right[key] is None):
            if 'API 同名定义无法唯一配对，已跳过对应接口。' not in warnings:
                warnings.append('API 同名定义无法唯一配对，已跳过对应接口。')
            continue
        current = right.get(key)
        reason = _incompatible(old, current) if current else '公开定义被移除或改名'
        if not reason:
            continue
        symbol = current or old
        line = symbol['start_line']
        caller = callers.get(symbol['id'])
        hint = f'请检查调用处 {caller} 的用法。' if caller else '请核对项目外部调用方。'
        issues.append({'tool': 'API', 'code': 'API002' if current else 'API001', 'path': key[0],
                       'line': line, 'column': 1, 'end_line': line, 'end_column': 1,
                       'severity': 'warning', 'message': f"{key[1]} {reason}。"[:500],
                       'suggestion': ('保留旧签名和默认行为，或同步更新调用方。' if current else
                                      '位置指向生成前的定义。请保留兼容入口或迁移原有调用。') + hint})
    return issues


def _classify(previous: list[dict], current: list[dict], before: dict, after: dict, result: dict) -> None:
    """Pair occurrences by evidence, independent of absolute line/column shifts."""
    def keyed(rows, files):
        lines = {}
        for row in rows:
            path = row['path']
            if path not in lines:
                lines[path] = source_lines(files[path])
            line = row['line']
            if not 1 <= line <= len(lines[path]):
                raise ValueError('invalid diagnostic location')
            yield (path, row['code'], row['message'], lines[path][line - 1].strip()), row

    pending = defaultdict(deque)
    for key, row in keyed(previous, before):
        pending[key].append(row)
    new, existing = [], []
    for key, row in keyed(current, after):
        if pending[key]:
            pending[key].popleft()
            existing.append(row)
        else:
            new.append(row)
    result['new'].extend(new)
    result['existing'].extend(existing)
    result['resolved'].extend(row for queue in pending.values() for row in queue)


def _diagnose(label, files):
    if label == 'Ruff':
        from .ruff_adapter import diagnose
    else:
        from .ty_adapter import diagnose
    return diagnose(files)


def compare_checks(before: dict[str, str], after: dict[str, str], old_program: dict, new_program: dict) -> dict:
    """Compare sanitized snapshots. Never infer fixes from an unavailable inspection."""
    warnings = []
    result = {'new': [], 'existing': [], 'resolved': [], 'warnings': warnings}
    for label in ('Ruff', 'ty'):
        try:
            previous, errors = _diagnose(label, before)
            if errors:
                warnings.extend(f'{label} 生成前检查未完成。{msg}' for msg in errors[:3])
                continue
            current, errors = _diagnose(label, after)
            if errors:
                warnings.extend(f'{label} 生成后检查未完成。{msg}' for msg in errors[:3])
                continue
            _classify(previous, current, before, after, result)
        except (ImportError, AttributeError, KeyError, IndexError, TypeError, ValueError,
                OSError, RuntimeError, MemoryError, SubprocessError):
            warnings.append(f'{label} 诊断不可用或结果无效，已跳过该工具的前后对比。')
    try:
        result['new'][:0] = _api_changes(old_program, new_program, warnings)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RuntimeError, MemoryError):
        warnings.append('API 兼容性检查未完成，请人工核对公开接口。')
    for group in ('new', 'existing', 'resolved'):
        if len(result[group]) > MAX_PER_GROUP:
            warnings.append(f'诊断数量过多，每组仅保留前 {MAX_PER_GROUP} 条。')
            del result[group][MAX_PER_GROUP:]
    result['warnings'] = list(dict.fromkeys(warnings))
    result['complete'] = not warnings
    return result
