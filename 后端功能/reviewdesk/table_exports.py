"""Bounded, in-memory XLSX and SQLite exports of rectangular data."""

import ast
import csv
import io
import json
import math
import re
import sqlite3
import zipfile
from contextlib import closing
from pathlib import PurePosixPath
from xml.sax.saxutils import escape

from .analysis import MAX_FILE_BYTES, MAX_TOTAL_BYTES, PYTHON_SUFFIXES
from .context import redact_secrets
from .data_extraction import _literal
from .generation_resources import (
    _PRIVATE_NAME,
    _PRIVATE_SETTING,
    _bad_constant,
    _unique_fields,
)
from .knowledge import _relative_path
from .project_files import MAX_TEXT_BYTES, _relative

MAX_ROWS = 10_000
MAX_COLUMNS = 128
MAX_CELLS = 100_000
_BAD_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]')
_SPREADSHEET = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_PACKAGE = 'http://schemas.openxmlformats.org/package/2006/relationships'
_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml'


def _read_python(text: str) -> object:
    if len(text.encode()) > MAX_FILE_BYTES:
        raise ValueError('Python 数据文件超过 256 KiB。')
    body = ast.parse(text).body
    if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        body = body[1:]
    if len(body) == 1:
        node = body[0]
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        else:
            target = None
        if (isinstance(target, ast.Name) and not _PRIVATE_NAME.search(target.id)
                and isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.List)):
            try:
                return _literal(node.value)
            except (ValueError, TypeError):
                raise ValueError('表格仅接受静态数据，不接受动态表达式或敏感字段。') from None
    raise ValueError('Python 表格导出需要单独的静态字典列表赋值。')


def _json(text: str) -> object:
    return json.loads(text, object_pairs_hook=_unique_fields, parse_constant=_bad_constant)


def _source(suffix: str, text: str):
    if suffix in ('.csv', '.tsv'):
        reader = csv.reader(io.StringIO(text, newline=''), delimiter=',' if suffix == '.csv' else '\t', strict=True)
        return next(reader, []), reader
    if suffix in (*PYTHON_SUFFIXES, '.pyi'):
        data = _read_python(text)
    elif suffix in ('.json', '.yaml', '.yml'):
        data = _json(text)
    elif suffix in ('.jsonl', '.ndjson'):
        data = [_json(line) for line in io.StringIO(text, newline=None)]
    else:
        raise ValueError('请选择带表头的 CSV、TSV，或 JSON、JSONL、兼容 JSON 的 YAML、Python 字典列表。')
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise ValueError('需要非空字典列表，每项代表一行。')
    columns = list(data[0])
    fields = set(columns)

    def rows():
        for row in data:
            if not isinstance(row, dict) or row.keys() != fields:
                raise ValueError('表格各行必须包含相同的字段。')
            yield [row[key] for key in columns]

    return columns, rows()


def _check_cell(value: object) -> None:
    if isinstance(value, str):
        if _BAD_XML.search(value) or len(value.encode('utf-16-le')) > 2 * 32_767:
            raise ValueError('单元格包含无效控制字符或超过 32767 个字符。')
        if redact_secrets(value) != value or _PRIVATE_SETTING.search(value):
            raise ValueError('表格可能包含敏感配置。')
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError('表格不能包含非有限数值。')
    elif isinstance(value, int):
        if not -(2**63) <= value < 2**63:
            raise ValueError('整数超出范围，请将长编号改为文本。')
    elif value is not None:
        raise ValueError('表格单元格只支持文本、数字、布尔值和空值，请先展开嵌套结构。')


def _table(path: str, content: str) -> tuple[list[str], list[list]]:
    if not isinstance(content, str) or len(content) > MAX_TEXT_BYTES or len(content.encode()) > MAX_TEXT_BYTES:
        raise ValueError('表格源文本不能超过 2 MiB。')
    if redact_secrets(content) != content or _PRIVATE_SETTING.search(content):
        raise ValueError('源文件可能包含敏感设置。')
    columns, records = _source(PurePosixPath(path).suffix.lower(), content.removeprefix('\ufeff'))
    if not 1 <= len(columns) <= MAX_COLUMNS:
        raise ValueError(f'表格需要 1 至 {MAX_COLUMNS} 列。')
    if len({name.strip().casefold() for name in columns}) != len(columns):
        raise ValueError('列名不能重复。')
    for name in columns:
        if not name.strip() or _PRIVATE_NAME.search(name):
            raise ValueError('列名为空或可能包含敏感配置。')
        _check_cell(name)
    rows = []
    for row in records:
        if len(rows) >= MAX_ROWS or (len(rows) + 1) * len(columns) > MAX_CELLS:
            raise ValueError(f'表格最多 {MAX_ROWS} 行数据，合计不超过 {MAX_CELLS} 个数据单元格。')
        if len(row) != len(columns):
            raise ValueError('表格某行的列数与表头不一致。')
        for cell in row:
            _check_cell(cell)
        rows.append(row)
    if not rows:
        raise ValueError('表格至少需要一行数据。')
    return columns, rows


def _column(index: int) -> str:
    label = ''
    while index:
        index, remainder = divmod(index - 1, 26)
        label = chr(ord('A') + remainder) + label
    return label


def _xlsx_cell(ref: str, value: object) -> str:
    if value is None:
        return f'<c r="{ref}"/>'
    if isinstance(value, str):
        # An inline string is never a formula, including strings starting with '='.
        literal = re.sub(r'_(?=x[0-9a-fA-F]{4}_)', '_x005F_', value)
        text = escape(literal).replace('\r', '&#13;')
        return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"><v>{int(value)}</v></c>'
    return f'<c r="{ref}" t="n"><v>{value}</v></c>'


def _xlsx(columns: list[str], rows: list[list]) -> bytes:
    def member(name: str) -> zipfile.ZipInfo:
        # A stable ZIP timestamp keeps preview hashes valid when committing later.
        item = zipfile.ZipInfo(name)
        item.compress_type = zipfile.ZIP_DEFLATED
        return item

    labels = [_column(i) for i in range(1, len(columns) + 1)]
    extent = f'A1:{labels[-1]}{len(rows) + 1}'
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member('[Content_Types].xml'),
                         '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Default Extension="xml" ContentType="application/xml"/>'
                         f'<Override PartName="/xl/workbook.xml" ContentType="{_MIME}.sheet.main+xml"/>'
                         f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{_MIME}.worksheet+xml"/>'
                         '</Types>')
        archive.writestr(member('_rels/.rels'),
                         f'<Relationships xmlns="{_PACKAGE}"><Relationship Id="rId1" '
                         f'Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        archive.writestr(member('xl/workbook.xml'),
                         f'<workbook xmlns="{_SPREADSHEET}" xmlns:r="{_REL}"><sheets>'
                         '<sheet name="data" sheetId="1" r:id="rId1"/></sheets></workbook>')
        archive.writestr(member('xl/_rels/workbook.xml.rels'),
                         f'<Relationships xmlns="{_PACKAGE}"><Relationship Id="rId1" '
                         f'Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        with archive.open(member('xl/worksheets/sheet1.xml'), 'w') as sheet:
            head = (f'<worksheet xmlns="{_SPREADSHEET}"><dimension ref="{extent}"/>'
                    '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
                    'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
                    '<sheetFormatPr defaultColWidth="18" defaultRowHeight="15"/><sheetData>')
            sheet.write(head.encode())
            for number, row in enumerate([columns, *rows], 1):
                cells = ''.join(_xlsx_cell(f'{label}{number}', value)
                                for label, value in zip(labels, row, strict=True))
                sheet.write(f'<row r="{number}">{cells}</row>'.encode())
            sheet.write(f'</sheetData><autoFilter ref="{extent}"/></worksheet>'.encode())
    return output.getvalue()


def _sqlite(columns: list[str], rows: list[list]) -> bytes:
    # No type affinity. A mixed column can hold numbers and literal zero-padded identifiers.
    names = ', '.join('"' + name.replace('"', '""') + '"' for name in columns)
    placeholders = ', '.join('?' for _ in columns)
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('PRAGMA temp_store = MEMORY')
        db.execute(f'CREATE TABLE data ({names})')
        db.executemany(f'INSERT INTO data VALUES ({placeholders})', rows)
        db.commit()
        return db.serialize()


def export_table(path: str, content: str, target_name: str) -> tuple[bytes, str]:
    """Return an in-memory workbook or database plus a small plain text preview."""
    for name in (path, target_name):
        if (_relative_path(name) != name or any(p.startswith('.') or _PRIVATE_NAME.search(p)
                                               for p in name.split('/'))):
            raise ValueError('请使用安全的项目内相对路径。')
    suffix = PurePosixPath(_relative(target_name)).suffix.lower()
    if suffix not in ('.xlsx', '.sqlite', '.sqlite3', '.db'):
        raise ValueError('请选择 XLSX 或 SQLite 目标文件。')
    try:
        columns, rows = _table(path, content)
        data = _xlsx(columns, rows) if suffix == '.xlsx' else _sqlite(columns, rows)
    except (UnicodeError, RecursionError, SyntaxError, TypeError, csv.Error, json.JSONDecodeError,
            OverflowError, sqlite3.Error):
        raise ValueError('请检查源文件编码、表格格式和数据类型。') from None
    if len(data) > MAX_TOTAL_BYTES:
        raise ValueError('导出文件超过 8 MiB，请先减少记录数量。')
    kind = 'Excel 工作表' if suffix == '.xlsx' else 'SQLite 数据表'
    preview = [f'{kind} data    ·    {len(rows)} 行数据    ·    {len(columns)} 列',
               '预览前 5 行、前 8 列，长文本已截短。', '']
    for row in [columns, *rows[:5]]:
        preview.append('    |    '.join(' '.join(str(cell).split())[:48] for cell in row[:8]))
    return data, '\n'.join(preview)
