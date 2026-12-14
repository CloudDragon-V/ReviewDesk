"""Validate new desktop data files in memory, before preview and before writing."""

import csv
import io
import json
import re
import tomllib
from pathlib import PurePosixPath
from xml.etree import ElementTree

from .analysis import MAX_FILE_BYTES, _excluded_source_directory
from .context import redact_secrets
from .knowledge import _relative_path
from .project_files import _TEXT_NAMES, _TEXT_SUFFIXES, _relative

# The editor and generator share the project format catalog. Local secrets stay manual.
SUPPORTED_SUFFIXES = frozenset(_TEXT_SUFFIXES - {'.env'})
IMAGE_SUFFIXES = frozenset({'.png', '.jpg', '.jpeg', '.webp', '.bmp'})
TABLE_SUFFIXES = frozenset({'.xlsx', '.sqlite', '.sqlite3', '.db'})
BINARY_SUFFIXES = IMAGE_SUFFIXES | TABLE_SUFFIXES
SUPPORTED_NAMES = frozenset(_TEXT_NAMES - {'.env', '.npmrc', '.gitmodules'})
_PRIVATE_NAME = re.compile(
    r'(?:^|[._ -])(?:secrets?|credentials?|private[_-]?keys?|api[_-]?keys?|keys?|tokens?|'
    r'passwords?|passwd|local_settings|settings_local|env|conda-meta)(?:$|[._ -])', re.IGNORECASE)
_PRIVATE_SETTING = re.compile(
    r'(?im)^[ \t]*(?:api[_-]?key|(?:access|refresh|auth)[_-]?token|secret|password|passwd|private[_-]?key)[ \t]*[:=]')


def _bad_constant(value: str) -> None:
    raise ValueError("JSON 中不支持非有限数值。")


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("JSON 对象中的字段名重复。")
    return fields


def _json_document(text: str) -> None:
    data = json.loads(text, parse_constant=_bad_constant, object_pairs_hook=_unique_fields)
    # Check escaped strings too. Raw UTF-8 validation misses lone \uD800 escapes.
    decoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
    decoded.encode('utf-8')
    if redact_secrets(decoded) != decoded:
        raise ValueError("JSON 字段中可能含有敏感信息。")


def _validate_structure(suffix: str, content: str) -> None:
    if suffix in ('.json', '.ipynb') or suffix in BINARY_SUFFIXES:
        _json_document(content)
        if suffix in BINARY_SUFFIXES:
            spec = json.loads(content)
            if suffix in IMAGE_SUFFIXES and not isinstance(spec, dict):
                raise ValueError
            if suffix in TABLE_SUFFIXES and (not isinstance(spec, list) or not spec or
                                             any(not isinstance(row, dict) or not row for row in spec)):
                raise ValueError
        if suffix == '.ipynb':
            notebook = json.loads(content)
            if (not isinstance(notebook, dict) or notebook.get('nbformat') != 4
                    or not isinstance(notebook.get('cells'), list)
                    or not isinstance(notebook.get('metadata'), dict)
                    or any(not isinstance(cell, dict) or cell.get('cell_type') not in ('code', 'markdown', 'raw')
                           or not isinstance(cell.get('source'), (str, list)) for cell in notebook['cells'])):
                raise ValueError
    elif suffix in ('.jsonl', '.ndjson'):
        if not content:
            raise ValueError
        for line in io.StringIO(content, newline=None):
            _json_document(line)
    elif suffix in ('.csv', '.tsv'):
        rows = csv.reader(io.StringIO(content, newline=''), strict=True,
                          delimiter=',' if suffix == '.csv' else '\t')
        width = len(next(rows, []))
        if not width or any(len(row) != width for row in rows):
            raise ValueError
    elif suffix == '.toml':
        tomllib.loads(content)
    elif suffix in ('.xml', '.svg', '.xsd'):
        if '<!DOCTYPE' in content:
            raise ValueError
        ElementTree.fromstring(content)


def validate_resource(path: str, content: str) -> None:
    """Accept a canonical project-relative text resource without reading any local files."""
    if _relative_path(path) != path or _relative(path) != path:
        raise ValueError("资源文件须使用规范的项目内相对路径。")
    parts = path.split('/')
    named = parts[-1].casefold() in SUPPORTED_NAMES
    if (_excluded_source_directory(parts[:-1], set()) or redact_secrets(path) != path
            or any(p.startswith('.') for p in parts[:-1]) or (parts[-1].startswith('.') and not named)
            or any(_PRIVATE_NAME.search(p) for p in parts)):
        raise ValueError("不能在隐藏、依赖、环境或敏感配置路径中生成资源。")
    suffix = PurePosixPath(path).suffix.lower()
    if not named and suffix not in SUPPORTED_SUFFIXES | BINARY_SUFFIXES:
        raise ValueError("生成不支持该资源格式，请选用 JSON、CSV 等项目文本格式。")
    if not isinstance(content, str) or '\x00' in content:
        raise ValueError("生成的资源必须是无空字节的文本。")
    try:
        path.encode('utf-8')
        size = len(content.encode('utf-8'))
    except UnicodeError:
        raise ValueError("资源文件名或内容包含无效 Unicode。") from None
    if size > MAX_FILE_BYTES:
        raise ValueError("生成资源超过单文件 256 KiB 上限。")
    if redact_secrets(content) != content or _PRIVATE_SETTING.search(content):
        raise ValueError("资源可能包含敏感配置，请从安全配置中读取。")
    try:
        _validate_structure(suffix, content)
    except (ValueError, RecursionError, OverflowError, csv.Error, ElementTree.ParseError):
        raise ValueError(f"生成的 {suffix[1:].upper()} 格式不正确，请检查文件 {path}。") from None
