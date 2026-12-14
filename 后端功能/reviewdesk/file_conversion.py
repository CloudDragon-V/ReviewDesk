"""Local-only format conversion. No imports from the user's project and no file I/O."""

import ast
import csv
import html
import io
import json
import ntpath
import re
import tomllib
import warnings
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from .analysis import MAX_FILE_BYTES, PYTHON_SUFFIXES, _excluded_source_directory
from .context import redact_secrets
from .data_extraction import _cell, _literal
from .generation_resources import (
    _PRIVATE_NAME,
    _PRIVATE_SETTING,
    _bad_constant,
    _unique_fields,
    validate_resource,
)
from .intent_precompile import _files
from .project_files import MAX_TEXT_BYTES, _kind

_TABLES = {'.csv': ',', '.tsv': '\t'}
_DATA = {'.json', '.jsonl', '.toml', '.xml', *_TABLES}
_PYTHON = {*PYTHON_SUFFIXES, '.pyi'}
_ALIASES = {'.ndjson': '.jsonl', '.htm': '.html'}


def _format(name: str) -> str:
    suffix = PurePosixPath(name).suffix.lower()
    return _ALIASES.get(suffix, suffix)


def conversion_kind(path: str, target_name: str) -> str:
    """Explain the preview policy based solely on the filenames."""
    src, dst = _format(path), _format(target_name)
    raw = '原文另存 · 仅复制文本，不转换语法'
    if src == dst or dst == '.pyi':
        return raw
    if dst in PYTHON_SUFFIXES:
        if src == '.ipynb':
            return '提取 Notebook 代码单元 · 不含输出和说明'
        return '原文另存 · 检查 Python 语法' if src in _PYTHON else '生成 Python 的 DATA 字面量'
    if dst == '.ipynb':
        return '生成 Notebook 代码单元' if src in _PYTHON else '生成 Notebook 文本单元'
    if dst in _DATA:
        label = dst[1:].upper()
        if src in _PYTHON:
            return f'转为 {label} · 提取单个列表或字典赋值，其他代码按文本保存'
        if src in _TABLES:
            return f'表格转 {label} · 首行作列名，单元格保留为文本'
        if src in _DATA or src == '.ipynb':
            return f'结构化数据转 {label}'
        return f'原文包装为 {label} 数据'
    return {'.md': '生成 Markdown 源码块', '.html': '生成 HTML 源码展示页'}.get(dst, raw)


def _json(text: str):
    return json.loads(text, object_pairs_hook=_unique_fields, parse_constant=_bad_constant)


def _dump(value, *, indent=None) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=indent)


def _python_data(text: str):
    # Only a standalone literal assignment is a data module. Never run or discard unrelated code.
    try:
        tree = ast.parse(text)
        body = tree.body[1:] if ast.get_docstring(tree, clean=False) is not None else tree.body
        if len(body) != 1:
            return text
        stmt = body[0]
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            name = stmt.targets[0]
        elif isinstance(stmt, ast.AnnAssign):
            name = stmt.target
        else:
            return text
        if isinstance(name, ast.Name) and isinstance(stmt.value, (ast.List, ast.Dict)):
            return _literal(stmt.value)
    except (SyntaxError, ValueError, TypeError, RecursionError):
        pass
    return text


def _read_table(text: str, delimiter: str) -> list[dict]:
    rows = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
    columns = next(rows, [])
    if not columns or not all(k.strip() for k in columns) or len(set(columns)) != len(columns):
        raise ValueError('请提供首行列名，列名不能重复或为空。')
    if any(_PRIVATE_NAME.search(name) for name in columns):
        raise ValueError('表格中可能包含敏感列，请先移除。')
    row_width = sum(map(len, columns))
    records = []
    for row in rows:
        if len(row) != len(columns):
            raise ValueError(f'表格第 {rows.line_num} 行的列数与首行不同。')
        if (len(records) + 1) * row_width > MAX_TEXT_BYTES:
            raise ValueError('表格转成记录后过大，请减少列数或行数。')
        records.append(dict(zip(columns, row, strict=True)))
    if not records:
        raise ValueError('表格只有标题，没有可转换的数据行。')
    return records


def _table(data, delimiter: str) -> str:
    rows = data if isinstance(data, list) else [data]
    if not rows:
        raise ValueError('空列表没有可导出的列。')
    if not any(isinstance(row, dict) for row in rows):
        rows = [{'value': x} for x in rows]
    if not isinstance(rows[0], dict) or not rows[0]:
        raise ValueError('表格需要非空的列名。')
    keys = rows[0].keys()
    if not all(k.strip() and _cell(k) for k in keys):
        raise ValueError('表格列名不能为空或以公式符号开头。')
    output = io.StringIO(newline='')
    writer = csv.writer(output, delimiter=delimiter)
    writer.writerow(keys)
    for row in rows:
        if not isinstance(row, dict) or row.keys() != keys:
            raise ValueError('表格的每条记录需要相同字段，请统一字段或选择 JSON。')
        cells = []
        for key in keys:
            cell = row[key]
            if isinstance(cell, str) and not _cell(cell) and not re.fullmatch(r'[+-]\d+(?:\.\d+)?', cell):
                raise ValueError('单元格可能被表格软件当作公式，请核对数据或选择 JSON。')
            cells.append(cell if isinstance(cell, str) else _dump(cell))
        writer.writerow(cells)
        if output.tell() > MAX_FILE_BYTES:
            raise ValueError('表格过大，请减少记录数量。')
    return output.getvalue()


def _toml_value(value) -> str:
    if value is None:
        raise ValueError('TOML 无法表示 null，请先替换空值或选择 JSON。')
    if isinstance(value, dict):
        return '{' + ', '.join(f'{_dump(k)} = {_toml_value(v)}' for k, v in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ', '.join(_toml_value(x) for x in value) + ']'
    return _dump(value)


def _xml_value(node: ET.Element, value) -> None:
    if isinstance(value, dict):
        node.set('type', 'object')
        for key, item in value.items():
            _xml_value(ET.SubElement(node, 'field', name=key), item)
    elif isinstance(value, list):
        node.set('type', 'array')
        for item in value:
            _xml_value(ET.SubElement(node, 'item'), item)
    else:
        node.text = _dump(value)


def _xml_data(node: ET.Element):
    if node.get('type') == 'object':
        return _unique_fields([(child.attrib['name'], _xml_data(child)) for child in node])
    if node.get('type') == 'array':
        return [_xml_data(child) for child in node]
    return _json(node.text or '')


def _element(node: ET.Element) -> dict:
    result: dict = {'tag': node.tag}
    if node.attrib:
        result['attributes'] = node.attrib
    if node.text:
        result['text'] = node.text
    if len(node):
        result['children'] = [_element(child) for child in node]
    if node.tail:
        result['tail'] = node.tail
    return result


def _read(src: str, text: str):
    if src in _PYTHON:
        return _python_data(text)
    if src not in _DATA and src != '.ipynb':
        return text
    text = text.removeprefix('\ufeff')
    if src in _TABLES:
        return _read_table(text, _TABLES[src])
    if src == '.jsonl':
        return [_json(line) for line in io.StringIO(text, newline=None)]
    if src == '.toml':
        # JSON, tables and Python literals represent TOML date/time values as ISO strings.
        return _json(json.dumps(tomllib.loads(text), default=lambda d: d.isoformat(), allow_nan=False))
    if src == '.xml':
        if '<!DOCTYPE' in text:
            raise ValueError('转换不接受含有 DOCTYPE 的 XML。')
        node = ET.fromstring(text)
        return _xml_data(node) if node.tag == 'data' and node.get('format') == 'reviewdesk-1' else _element(node)
    return _json(text)


def _write(dst: str, data) -> str:
    if dst in _TABLES:
        return _table(data, _TABLES[dst])
    if dst == '.jsonl':
        return ''.join(_dump(x) + '\n' for x in (data if isinstance(data, list) else [data]))
    if dst == '.toml':
        obj = data if isinstance(data, dict) else {'data': data}
        return ''.join(f'{_dump(k)} = {_toml_value(v)}\n' for k, v in obj.items())
    if dst == '.xml':
        node = ET.Element('data', format='reviewdesk-1')
        _xml_value(node, data)
        ET.indent(node)
        return ET.tostring(node, encoding='unicode') + '\n'
    return _dump(data, indent=2) + '\n'


def _notebook(src: str, text: str) -> str:
    kind = 'code' if src in _PYTHON else 'markdown' if src == '.md' else 'raw'
    cell = {'cell_type': kind, 'metadata': {}, 'source': text.splitlines(keepends=True)}
    if kind == 'code':
        cell.update(execution_count=None, outputs=[])
    return _dump({'nbformat': 4, 'nbformat_minor': 4, 'metadata': {}, 'cells': [cell]}, indent=2) + '\n'


def _code(text: str) -> str:
    notebook = _read('.ipynb', text)
    cells = notebook.get('cells') if isinstance(notebook, dict) else None
    if not isinstance(cells, list) or notebook.get('nbformat') != 4:
        raise ValueError('Notebook 缺少单元格列表。')
    blocks = []
    for cell in cells:
        if not isinstance(cell, dict) or cell.get('cell_type') != 'code':
            continue
        source = cell.get('source')
        if isinstance(source, list) and all(isinstance(s, str) for s in source):
            source = ''.join(source)
        if not isinstance(source, str) or '\0' in source:
            raise ValueError('Notebook 代码单元格式不正确。')
        blocks.append(source)
    if not blocks:
        raise ValueError('Notebook 中没有代码单元。')
    return '\n\n'.join(blocks)


def _convert(src: str, dst: str, text: str) -> str:
    if src == dst or dst == '.pyi':
        return text
    if dst in PYTHON_SUFFIXES:
        if src == '.ipynb':
            return _code(text)
        if src in _PYTHON:
            return text
        value = _read(src, text)
        _dump(value)  # Also reject non-finite floats before repr could emit undefined names.
        return f'DATA = {value!r}\n'
    if dst == '.ipynb':
        return _notebook(src, text)
    if dst in _DATA:
        return _write(dst, _read(src, text))
    if dst == '.html':
        return '<!doctype html>\n<meta charset="utf-8">\n<pre><code>' + html.escape(text) + '</code></pre>\n'
    if dst == '.md':
        fence = chr(96) * max(3, 1 + max(map(len, re.findall(r'\x60+', text)), default=0))
        language = 'python' if src in _PYTHON else re.sub('[^a-z0-9]', '', src)
        return f'{fence}{language}\n{text}' + ('' if text.endswith('\n') else '\n') + fence + '\n'
    return text


def convert_text(path: str, content: str, target_name: str) -> str:
    """Return a validated preview. The caller chooses whether and where to save it."""
    if (not isinstance(content, str) or '\x00' in content or len(content.encode('utf-8')) > MAX_TEXT_BYTES):
        raise ValueError('请选择不超过 2 MiB 的文本。')
    if (any(_PRIVATE_NAME.search(p) or p.casefold() == '.npmrc' for p in PurePosixPath(path).parts)
            or redact_secrets(content) != content or _PRIVATE_SETTING.search(content)):
        raise ValueError('源文件可能包含敏感配置，请先移除敏感内容。')
    src, dst = _format(path), _format(target_name)
    if dst not in PYTHON_SUFFIXES and _kind(PurePosixPath(target_name).name) != 'text':
        raise ValueError('请选择可编辑的文本格式，图片、工作簿和数据库需要专用转换器。')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', SyntaxWarning)
            result = _convert(src, dst, content)
            if dst in PYTHON_SUFFIXES:
                _files({target_name: result})
                parts = target_name.split('/')
                if (_excluded_source_directory(parts[:-1], set())
                        or any(p.startswith('.') or ntpath.isreserved(p) or _PRIVATE_NAME.search(p) for p in parts)
                        or redact_secrets(result) != result or _PRIVATE_SETTING.search(result)):
                    raise ValueError('不能生成隐藏、依赖目录或敏感配置中的 Python 文件。')
                compile(result, target_name, 'exec', dont_inherit=True)
            else:
                validate_resource(target_name, result)
                if dst == '.pyi':
                    compile(result, target_name, 'exec', dont_inherit=True)
            return result
    except (SyntaxError, csv.Error, ET.ParseError, json.JSONDecodeError, tomllib.TOMLDecodeError, KeyError):
        raise ValueError('文件格式不正确或代码未通过语法检查，请核对原文和目标格式。') from None
    except (RecursionError, MemoryError, OverflowError, UnicodeError):
        raise ValueError('数据层级过深、过大或编码无效，请缩小内容后再试。') from None
