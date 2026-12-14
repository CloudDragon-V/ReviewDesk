"""Validate proposed actions and check their local outputs without running scripts or opening URLs."""

import csv
import hashlib
import io
import ipaddress
import json
import math
import re
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qsl, unquote, urlsplit
from xml.etree import ElementTree as ET

from . import module_manager, project_files
from .analysis import PYTHON_SUFFIXES
from .context import redact_secrets
from .generation_resources import (
    _PRIVATE_NAME,
    IMAGE_SUFFIXES,
    _bad_constant,
    _unique_fields,
)
from .knowledge import _relative_path

_ROWS = {'.json', '.jsonl', '.ndjson', '.csv', '.tsv', '.xlsx'}
_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
_LOCAL = {'local', 'internal', 'localhost', 'intranet', 'example', 'invalid', 'test', 'arpa', 'localdomain',
          'lan', 'home', 'corp', 'private', 'onion'}
_CREDENTIAL = re.compile(r'key|token|password|passwd|auth|session|sign|secret|credential|^sig$', re.IGNORECASE)


def _public_url(value: str) -> bool:
    """Check URL spelling only. Displaying the plan must not perform DNS or HTTP requests."""
    if not value or len(value) > 2048 or not value.isascii() or not value.isprintable():
        return False
    try:
        uri = urlsplit(value)
        if (uri.scheme != 'https' or not uri.hostname or uri.username is not None or uri.fragment
                or ' ' in value or uri.port == 0 or uri.netloc.endswith(':') or '%' in uri.netloc):
            return False
        decoded = unquote(unquote(value, errors='strict'), errors='strict')
        if ('\\' in decoded or not decoded.isprintable() or redact_secrets(decoded) != decoded
                or any(_CREDENTIAL.search(k) for k, _ in parse_qsl(urlsplit(decoded).query, keep_blank_values=True))):
            return False
        host = uri.hostname
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            labels = host.split('.')
            return (len(host) <= 253 and len(labels) >= 2 and all(_LABEL.fullmatch(s) for s in labels)
                    and labels[-1].isalpha() and len(labels[-1]) >= 2 and labels[-1] not in _LOCAL)
        return ip.is_global and not ip.is_multicast
    except ValueError:
        return False


def _checks(checks: list[dict]) -> list[dict]:
    if not isinstance(checks, list) or len(checks) > 32:
        raise ValueError('结果检查需要列表，每次最多 32 项。')
    seen = set()
    result = []
    for item in checks:
        if not isinstance(item, dict) or set(item) - {'path', 'count', 'unique'}:
            raise ValueError('结果检查仅支持 path、count 和 unique。')
        path = item.get('path')
        if (_relative_path(path) != path or project_files._relative(path) != path
                or any(p.startswith('.') or _PRIVATE_NAME.search(p) for p in path.split('/'))
                or redact_secrets(path) != path or path.casefold() in seen):
            raise ValueError('检查目标不能重复，不能包含隐藏路径、源码或敏感信息。')
        seen.add(path.casefold())
        suffix = PurePosixPath(path).suffix.lower()
        if suffix in {'.pyi', '.pem', '.pfx', '.p12', '.kdbx', '.key', '.der', '.ppk'}:
            raise ValueError('请指定非源码、非密钥的检查目标。')
        if len(item) > 1 and suffix not in _ROWS:
            raise ValueError('条数和唯一字段仅适用于 JSON、JSONL、CSV、TSV 和 XLSX。')
        if 'count' in item and (type(item['count']) is not int or item['count'] < 0):
            raise ValueError('预期条数必须是非负整数。')
        if 'unique' in item:
            key = item['unique']
            if (not isinstance(key, str) or not 1 <= len(key) <= 128 or key.strip() != key or not key.isprintable()
                    or _PRIVATE_NAME.search(key) or redact_secrets(key) != key):
                raise ValueError('请指定不含敏感信息的唯一字段名。')
        result.append(dict(item))
    return result


def supports_reuse(plan: dict) -> bool:
    """Only offer to skip a script if every declared download has a measurable positive goal."""
    checks = plan.get('checks')
    return bool(plan.get('urls') and checks and
                all(type(c.get('count')) is int and c['count'] > 0 for c in checks))


def parse_plan(value, python_paths: set[str]) -> dict:
    """Allow only current Python entries, pip package names, HTTPS disclosures and output checks."""
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - {'entry', 'packages', 'urls', 'checks', 'reuse'}:
        raise ValueError('后续计划只支持 entry、packages、urls、checks 和 reuse。')
    entry = value.get('entry')
    if (_relative_path(entry) != entry or entry not in python_paths
            or not entry.lower().endswith(PYTHON_SUFFIXES) or redact_secrets(entry) != entry):
        raise ValueError('运行入口必须是本次项目中的 Python 文件。')
    packages, urls = value.get('packages', []), value.get('urls', [])
    for items in (packages, urls):
        if not isinstance(items, list) or len(items) > 32 or not all(isinstance(v, str) for v in items):
            raise ValueError('依赖和网址必须使用字符串列表，每类最多 32 项。')
    names = set()
    for spec in packages:
        module_manager.package_args(spec, '')
        name = re.sub(r'[-_.]+', '-', spec.partition('==')[0].casefold())
        if name in names:
            raise ValueError('依赖包名重复，请每个包只指定一个版本。')
        names.add(name)
    if not all(_public_url(url) for url in urls):
        raise ValueError('联网计划只接受不含凭据的公开 HTTPS 地址。')
    plan: dict = {'entry': entry, 'packages': list(packages), 'urls': list(dict.fromkeys(urls)),
                  'checks': _checks(value.get('checks', []))}
    if 'reuse' in value:
        if type(value['reuse']) is not bool:
            raise ValueError('reuse 必须是布尔值。')
        if value['reuse'] and not supports_reuse(plan):
            raise ValueError('复用本地结果需声明网址和验收文件，并为每个文件指定正整数条数。')
        plan['reuse'] = value['reuse']
    return plan


def _snapshot(root: Path, path: str) -> tuple[tuple | None, bytes]:
    """Missing paths are valid only for the pre-run baseline. Never traverse a replaced parent."""
    try:
        current = project_files._project_root(root)
        for name in path.split('/')[:-1]:
            current /= name
            project_files._check(current.lstat(), directory=True)
            if project_files._environment(current):
                raise ValueError('不能检查虚拟环境中的文件。')
        target = root / path
        project_files._check(target.lstat(), directory=False)
    except FileNotFoundError:
        return None, b''
    except OSError:
        raise ValueError(f'无法读取检查目标 {path}。') from None
    target = project_files.file_path(root, path)
    with project_files._guard(root, {target: False}):
        stat = project_files._existing(target)
        data = project_files._bytes(target, project_files.MAX_IMPORT_BYTES)
        return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, hashlib.sha256(data).digest()), data


def baseline(root: Path, checks: list[dict]) -> dict:
    """Capture file identity, write time and content digest without retaining the output itself."""
    return {c['path']: _snapshot(root, c['path'])[0] for c in _checks(checks)}


def _json(text: str):
    return json.loads(text, object_pairs_hook=_unique_fields, parse_constant=_bad_constant)


def _records(columns: list[str], rows) -> Iterator[dict]:
    if not columns or not all(k.strip() for k in columns) or len(set(columns)) != len(columns):
        raise ValueError('数据表缺少有效列名或有重名列。')
    for values in rows:
        if len(columns) != len(values):
            raise ValueError('表格数据与标题列数不符。')
        yield dict(zip(columns, values, strict=True))


def _sheet(raw: bytes) -> Iterator[dict]:
    """Read the first worksheet and shared strings only. Never unpack paths or evaluate formulas."""
    with zipfile.ZipFile(io.BytesIO(raw)) as book:
        def document(name):
            if book.getinfo(name).file_size > 16 * 1024 * 1024:
                raise ValueError('工作表过大，无法完成检查。')
            text = book.read(name).decode('utf-8-sig')
            if '<!DOCTYPE' in text:
                raise ValueError('无法检查含有外部声明的工作表。')
            return ET.fromstring(text)

        if not document('xl/workbook.xml').findall('.//{*}sheet'):
            raise ValueError('工作簿没有数据表。')
        shared = []
        if 'xl/sharedStrings.xml' in book.namelist():
            shared = [''.join(x.itertext()) for x in document('xl/sharedStrings.xml').findall('{*}si')]
        sheet = document('xl/worksheets/sheet1.xml')
    columns = {}
    for row in sheet.iterfind('{*}sheetData/{*}row'):
        values = {}
        for cell in row.iterfind('{*}c'):
            match = re.fullmatch(r'([A-Z]+)\d+', cell.get('r', ''))
            if not match or match[1] in values:
                raise ValueError('工作表单元格位置无效。')
            value = cell.findtext('{*}v', default='')
            if cell.get('t') == 's':
                if not value.isdecimal() or int(value) >= len(shared):
                    raise ValueError('工作表共享字符串索引无效。')
                value = shared[int(value)]
            elif cell.get('t') == 'inlineStr':
                value = ''.join(cell.itertext())
            values[match[1]] = value
        if not any(v.strip() for v in values.values()):
            continue
        if not columns:
            columns = values
            if not all(v.strip() for v in columns.values()) or len(set(columns.values())) != len(columns):
                raise ValueError('工作表标题为空或有重名列。')
        else:
            yield {columns[k]: v for k, v in values.items() if k in columns}
    if not columns:
        raise ValueError('工作表没有标题行。')


def _rows(suffix: str, data: bytes, checked: bool) -> Iterator:
    if suffix == '.xlsx':
        yield from _sheet(data)
        return
    text, _ = project_files._decode(data)
    if suffix == '.json':
        records = _json(text)
        if isinstance(records, list):
            yield from records
        elif checked:
            raise ValueError('按条数或唯一字段检查的 JSON 须为数组。')
    elif suffix in ('.jsonl', '.ndjson'):
        for line in io.StringIO(text, newline=None):
            yield _json(line)
    else:
        rows = csv.reader(io.StringIO(text, newline=''), delimiter=',' if suffix == '.csv' else '\t', strict=True)
        yield from _records(next(rows, []), rows)


def _image(data: bytes, suffix: str) -> str:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImageReader

    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    kind = bytes(reader.format().data()).decode('ascii')
    expected = 'jpeg' if suffix == '.jpg' else suffix[1:]
    if (kind != expected or not 0 < size.width() * size.height() <= 32_000_000
            or not size.isValid() or reader.read().isNull()):
        raise ValueError('图片编码与后缀不符、无法解码或尺寸超限。')
    return f'{size.width()} × {size.height()} 像素'


def _verify(item: dict, raw: bytes) -> str:
    suffix = PurePosixPath(item['path']).suffix.lower()
    details = [f'{len(raw):,} 字节']
    if suffix in IMAGE_SUFFIXES:
        details.append(_image(raw, suffix))
    if suffix in _ROWS:
        total = 0
        key = item.get('unique')
        seen = set()
        for row in _rows(suffix, raw, len(item) > 1):
            total += 1
            if key is None:
                continue
            value = row.get(key) if isinstance(row, dict) else None
            if (not isinstance(value, (str, int, float)) or isinstance(value, float) and not math.isfinite(value)
                    or not str(value).strip()):
                raise ValueError(f'第 {total} 条缺少有效的 {key} 字段。')
            marker = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value).strip()
            if marker in seen:
                raise ValueError(f'第 {total} 条的 {key} 字段重复。')
            seen.add(marker)
        if 'count' in item and total != item['count']:
            raise ValueError(f'预期 {item["count"]} 条，实际 {total} 条。')
        if total or 'count' in item:
            details.append(('首张表 ' if suffix == '.xlsx' else '') + f'{total} 条')
        if key:
            if not total:
                raise ValueError(f'没有可用于检查 {key} 唯一性的记录。')
            details.append(f'{key} 未重复')
    return '，'.join(details)


def _details(item: dict, raw: bytes) -> str:
    try:
        return _verify(item, raw)
    except (ValueError, csv.Error, zipfile.BadZipFile, zlib.error, ET.ParseError, KeyError, RuntimeError,
            RecursionError, OverflowError, OSError) as exc:
        if type(exc) is ValueError:
            raise ValueError(f'{item["path"]} 检查失败。{exc}') from None
        raise ValueError(f'{item["path"]} 格式无效，无法检查。') from None


def inspect_local_outputs(root: Path, checks: list[dict], *,
                          cancelled: Callable[[], bool] | None = None) -> tuple[dict[str, tuple], list[str]]:
    """Pin only verified local data. Unsafe paths must stop execution, not trigger a download."""
    reusable = {}
    lines = []
    for item in _checks(checks):
        if cancelled and cancelled():
            break
        if not item.get('count'):
            raise ValueError('复用本地结果需为每个文件指定正整数条数。')
        path = item['path']
        identity, raw = _snapshot(root, path)
        if identity is None or not raw:
            lines.append(f'{path}    本地文件缺失或为空')
            continue
        try:
            details = _details(item, raw)
        except ValueError as exc:
            lines.append(str(exc))
        else:
            reusable[path] = identity
            lines.append(f'{path}    本地达标    {details}')
    return reusable, lines


def verify_outputs(root: Path, checks: list[dict], before: dict, *,
                   reusable: dict[str, tuple] | None = None) -> list[str]:
    """Require a fresh update unless this exact file passed a user-approved preflight."""
    result = []
    for item in _checks(checks):
        path = item['path']
        identity, raw = _snapshot(root, path)
        if identity is None or not raw:
            raise ValueError(f'{path} 未生成或文件为空。')
        unchanged = before.get(path) == identity
        if path not in before or (unchanged and not (
                item.get('count') and reusable and reusable.get(path) == identity)):
            raise ValueError(f'{path} 与运行前相同，无法确认本次更新。')
        note = '复用本地，未改写    ' if unchanged else ''
        result.append(f'{path}    {note}{_details(item, raw)}')
    return result
