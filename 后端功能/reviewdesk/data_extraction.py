"""Prepare an offline, reviewable conversion of literal Python data to a sibling file."""

import ast
import csv
import io
import json
import math
import tomllib
import unicodedata
from collections import Counter
from collections.abc import Iterator
from pathlib import PurePosixPath

from .generation_resources import _PRIVATE_NAME, validate_resource
from .intent_precompile import _files


def _literal(node: ast.expr) -> object:
    """Read only syntax whose values and key order survive a JSON round trip."""
    if isinstance(node, ast.Constant):
        value = node.value
        if value is None or type(value) in (str, bool, int) or (type(value) is float and math.isfinite(value)):
            return value
    elif isinstance(node, ast.UnaryOp) and isinstance(node.operand, ast.Constant):
        number = _literal(node.operand)
        if isinstance(number, (int, float)) and not isinstance(number, bool) and isinstance(node.op, (ast.USub, ast.UAdd)):
            return -number if isinstance(node.op, ast.USub) else number
    elif isinstance(node, ast.Dict):
        result = {}
        for key, item in zip(node.keys, node.values, strict=True):
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                raise TypeError
            if key.value in result or _PRIVATE_NAME.search(key.value):
                raise ValueError
            result[key.value] = _literal(item)
        return result
    elif isinstance(node, ast.List):
        return [_literal(item) for item in node.elts]
    raise ValueError


def _cell(text: str) -> bool:
    """Spreadsheet programs may interpret even quoted strings as formulas."""
    return not unicodedata.normalize('NFKC', text).lstrip().startswith(('=', '+', '-', '@'))


def _table_fields(data: list | dict) -> tuple[str, ...] | None:
    if not isinstance(data, list) or not data or not isinstance(data[0], dict) or not data[0]:
        return None
    columns = tuple(data[0])
    if not all(c.strip() and _cell(c) for c in columns):
        return None
    encoded = set()
    for row in data:
        if not isinstance(row, dict) or tuple(row) != columns:
            return None
        for key, value in row.items():
            if isinstance(value, (list, dict)) or (isinstance(value, str) and not _cell(value)):
                return None
            if not isinstance(value, str):
                encoded.add(key)
    return tuple(key for key in columns if key in encoded)


def _table(data: list[dict], encoded: tuple[str, ...], delimiter: str) -> str:
    # Preserve punctuation and leading zeroes by encoding only typed columns as JSON.
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter=delimiter)
    writer.writerow(data[0])
    for row in data:
        writer.writerow(json.dumps(v, ensure_ascii=False) if k in encoded else v for k, v in row.items())
    return output.getvalue()


def _toml_value(value: object) -> str:
    if value is None or (isinstance(value, int) and not -(2 ** 63) <= value < 2 ** 63):
        raise ValueError
    if isinstance(value, list):
        return '[' + ', '.join(_toml_value(item) for item in value) + ']'
    if isinstance(value, dict):
        return '{' + ', '.join(f'{_toml_value(k)} = {_toml_value(v)}' for k, v in value.items()) + '}'
    return json.dumps(value, ensure_ascii=False).replace('\x7f', '\\u007f')


def _toml(name: str, data: list | dict) -> str:
    # A named table wraps dictionary variables. Arrays of tables keep records readable.
    label = _toml_value(name)
    if isinstance(data, list) and data and all(isinstance(row, dict) for row in data):
        parts = []
        for row in data:
            parts.append(f'[[{label}]]')
            parts.extend(f'{_toml_value(k)} = {_toml_value(v)}' for k, v in row.items())
            parts.append('')
        text = '\n'.join(parts)
    else:
        text = f'{label} = {_toml_value(data)}\n'
    # This comparison catches type, sign-of-zero and key order differences as well.
    if json.dumps(tomllib.loads(text)[name]) != json.dumps(data):
        raise ValueError
    return text


def _documents(name: str, data: list | dict, text: str) -> tuple[dict[str, str], tuple[str, ...] | None]:
    documents = {'.json': text}
    columns = _table_fields(data)
    if columns is not None and isinstance(data, list):
        documents['.csv'] = _table(data, columns, ',')
        documents['.tsv'] = _table(data, columns, '\t')
    if isinstance(data, list) and data:
        documents['.jsonl'] = ''.join(json.dumps(v, ensure_ascii=False) + '\n' for v in data)
    # JSON is a YAML 1.2 subset. The generated reader is deliberately limited to that subset.
    documents['.yaml'] = documents['.yml'] = text
    try:
        documents['.toml'] = _toml(name, data)
    except (ValueError, RecursionError, OverflowError):
        pass
    for suffix, content in tuple(documents.items()):
        if content is text:
            continue
        try:
            validate_resource('items' + suffix, content)
        except ValueError:
            del documents[suffix]
    return documents, columns


def _assignments(path: str, source: str) -> Iterator[tuple]:
    _files({path: source})
    if any(_PRIVATE_NAME.search(part) for part in path.split('/')):
        return
    try:
        tree = ast.parse(source, path)
    except (ValueError, SyntaxError, RecursionError):
        return
    bindings = Counter(n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    if '__file__' in bindings:
        return
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign) and node.simple:
            target = node.target
        else:
            continue
        if (node.col_offset or not isinstance(target, ast.Name) or bindings[target.id] != 1
                or _PRIVATE_NAME.search(target.id) or target.id.startswith('__')
                or not isinstance(node.value, (ast.Dict, ast.List))):
            continue
        try:
            data = _literal(node.value)
            if not isinstance(data, (dict, list)):
                continue
            text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
            validate_resource('items.json', text)
        except (ValueError, TypeError, RecursionError):
            continue
        yield node, target.id, len(data), *_documents(target.id, data, text)


def candidates(path: str, source: str) -> list[dict]:
    """Find non-sensitive, unambiguous literal assignments without importing the module."""
    return [{'name': name, 'count': count, 'csv': '.csv' in docs, 'line': node.lineno, 'formats': tuple(docs)}
            for node, name, count, docs, _ in _assignments(path, source)]


def _loader(filename: str, helper: str, name: str, suffix: str, columns: tuple[str, ...] | None) -> str:
    lines = [f'def {helper}():']
    table = suffix in ('.csv', '.tsv')
    if table:
        lines.append('    import csv')
    if suffix == '.toml':
        lines.append('    import tomllib')
    elif not table or columns:
        lines.append('    import json')
    lines.extend(['    from pathlib import Path', '', f'    path = Path(__file__).with_name({filename!r})'])
    if suffix == '.toml':
        lines.append(f'    return tomllib.loads(path.read_text(encoding="utf-8"))[{name!r}]')
    elif suffix == '.jsonl':
        lines.append('    with path.open(encoding="utf-8") as stream:')
        lines.append('        return [json.loads(line) for line in stream]')
    elif table:
        lines.append('    with path.open(encoding="utf-8-sig", newline="") as stream:')
        delimiter = ', delimiter="\\t"' if suffix == '.tsv' else ''
        lines.append(f'        rows = csv.DictReader(stream{delimiter})')
        if columns:
            lines.extend([f'        typed_fields = {columns!r}',
                          '        return [',
                          '            {key: json.loads(value) if key in typed_fields else value',
                          '             for key, value in row.items()}',
                          '            for row in rows',
                          '        ]'])
        else:
            lines.append('        return [row for row in rows]')
    else:
        if suffix in ('.yaml', '.yml'):
            lines.append('    # 使用 YAML 1.2 中兼容 JSON 的写法，请保留 JSON 的双引号和括号。')
        lines.append('    return json.loads(path.read_text(encoding="utf-8"))')
    return '\n'.join(lines) + '\n\n\n'


def extract_response(path: str, source: str, name: str, suffix: str, filename: str) -> dict:
    """Return source replacement and resource creation edits for the normal proposal checks."""
    if (not isinstance(suffix, str) or not isinstance(filename, str) or not filename
            or '/' in filename or '\\' in filename or PurePosixPath(filename).suffix.lower() != suffix):
        raise ValueError('请输入同目录的文件名，扩展名须与所选格式一致。')
    selected = next((r for r in _assignments(path, source) if r[1] == name), None)
    if selected is None:
        raise ValueError('请选择可安全提取的顶层列表或字典常量，动态表达式和敏感配置不能提取。')
    node, _, count, docs, columns = selected
    if suffix not in docs:
        if suffix in ('.csv', '.tsv'):
            raise ValueError('CSV 和 TSV 需要字段与顺序一致的非空字典列表，不能包含嵌套数据或公式。')
        raise ValueError('当前变量无法以该格式无损保存，请选择可用的数据格式。')
    content = docs[suffix]
    destination = PurePosixPath(path).with_name(filename).as_posix()
    validate_resource(destination, content)
    helper = f'_load_{name}_data'
    original = unicodedata.normalize('NFKC', source)
    index = 1
    while helper in original:
        index += 1
        helper = f'_load_{name}_data_{index}'
    before = ast.get_source_segment(source, node)
    expression = ast.get_source_segment(source, node.value)
    if not before or not expression or source.count(before) != 1:
        raise ValueError('原始赋值无法唯一定位，请检查重复内容。')
    left, _, right = before.rpartition(expression)
    loader = _loader(filename, helper, name, suffix, columns)
    if '\r\n' in before or ('\n' not in before and '\r\n' in source):
        loader = loader.replace('\n', '\r\n')
    note = ''
    if suffix in ('.yaml', '.yml'):
        note = '使用 YAML 1.2 的 JSON 兼容子集，仅支持按 JSON 语法编辑。'
    elif suffix == '.toml':
        note = '使用 Python 3.11 及以上版本的 tomllib 读取。'
    return {'summary': f'将 {name} 的 {count} 项静态数据提取到 {destination}，保留 {path} 中的原变量。{note}',
            'edits': [
                {'action': 'replace', 'path': path, 'old': before,
                 'new': f'{loader}{left}{helper}(){right}', 'reason': '从同目录加载数据，原有导入方式保持不变。'},
                {'action': 'create', 'path': destination, 'old': '', 'new': content,
                 'reason': '只提取源码中已有的静态数据，不联网、不执行程序。'},
            ]}
