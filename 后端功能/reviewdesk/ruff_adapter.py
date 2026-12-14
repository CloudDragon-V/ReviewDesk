"""Optional, read-only Ruff checks on disposable copies of sanitized snapshots."""

import json
import os
import ntpath
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from .analysis import MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, MAX_FINDINGS, PYTHON_SUFFIXES
from .knowledge import _relative_path
from .context import redact_secrets, source_lines
from .models import Finding, SourceFile
from .quality_dimensions import annotate_static_finding

RUFF_VERSION = "0.17.2"
_RULES = {
    "F821": ("correctness", "high", "使用了未定义的名称", "核对名称拼写、导入和声明，确认该名称在使用前可访问。"),
    "F822": ("correctness", "medium", "导出列表包含未定义名称", "核对 __all__ 中的导出名称及相应定义。"),
    "F823": ("correctness", "high", "局部变量可能在赋值前使用", "核对局部绑定与控制流，保证读取前已赋值。"),
    "F841": ("redundancy", "low", "局部变量赋值后未使用", "确认是否遗漏了使用逻辑；删除赋值前保留表达式的必要副作用。"),
    "B007": ("redundancy", "low", "循环变量在循环体内未使用", "确认循环变量是否遗漏使用；仅用于重复次数时可使用下划线名称表达意图。"),
    "B018": ("redundancy", "low", "表达式结果未被使用", "检查是否遗漏赋值、返回或函数调用，并考虑表达式的副作用。"),
}


def ruff_executable() -> Path | None:
    """Use only the bundled or installed package binary, never a project PATH entry."""
    if getattr(sys, "frozen", False):
        executable = Path(sys._MEIPASS) / "tools" / ("ruff.exe" if os.name == "nt" else "ruff")
        return executable if executable.is_file() else None
    try:
        from ruff import find_ruff_bin
        executable = Path(find_ruff_bin())
        return executable if executable.is_file() else None
    except (ImportError, OSError):
        return None


# Keep published review counts comparable. The editor's before/after checks also include these rules.
_SUGGESTIONS = {code: rule[3] for code, rule in _RULES.items()} | {
    "B006": "将可变默认值改为 None，在函数体中判断 is None 后新建容器，避免多次调用共享状态。",
    "B008": "默认参数中的函数调用只在定义时执行一次。需要每次重新计算时，改用 None 并在函数体内调用。",
    "C901": "先用测试覆盖各分支，再用提前返回减少嵌套，将可独立验证的分支提取成函数。",
    "F401": "检查导入是否用于对外导出或注册副作用。确认没有用途后再移除。",
    "PERF101": "无需快照且迭代期间不修改原对象时，可直接遍历原对象，去掉额外的 list(...)。",
    "PERF102": "只用键或值时改为直接遍历字典或调用 .values()，省去成对解包。",
    "PERF203": "若多个循环步骤可共用错误处理，将捕获移到循环外。需要逐项恢复时保留原处理。",
    "PERF401": "只做筛选或转换时可改成列表推导式，核对元素顺序和副作用。",
    "PERF402": "仅复制可迭代对象时使用 list(...)，已有列表可使用 extend(...)。",
    "PERF403": "仅根据迭代结果构造字典时可使用字典推导式，核对重复键的覆盖行为。",
    "invalid-syntax": "先检查括号、冒号与缩进，再重新进行静态检查。",
}
_MAX_OUTPUT = 2_000_000
_ANNOTATED = re.compile(
    r'''(?im)(\b[\w-]*(?:password|passwd|api_?key|secret|token|private_?key)[\w-]*\s*:[^=\r\n]+=\s*[rubf]{0,2})(["'])([^\r\n]*?)\2''')


def _sanitize(text):
    # Static type checkers can echo a literal without its annotated assignment context.
    return _ANNOTATED.sub(r'\1\2<REDACTED>\2', redact_secrets(text))


def _write_snapshot(root, files):
    """Accept only canonical, non-aliasing Python paths. Never copy project configuration."""
    if not isinstance(files, dict) or len(files) > MAX_FILES:
        raise ValueError()
    by_path, names, size = {}, set(), 0
    for name, content in files.items():
        if (_relative_path(name) != name or Path(name).suffix.lower() not in PYTHON_SUFFIXES
                or any(ntpath.isreserved(part) for part in name.split('/'))
                or name.casefold() in names or not isinstance(content, str) or '\x00' in content):
            raise ValueError()
        names.add(name.casefold())
        length = len(content.encode('utf-8'))
        size += length
        if length > MAX_FILE_BYTES or size > MAX_TOTAL_BYTES:
            raise ValueError()
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        cleaned = _sanitize(content)
        with target.open('x', encoding='utf-8', newline='') as out:
            out.write(cleaned)
        by_path[target] = (name, source_lines(cleaned), cleaned.endswith(('\r', '\n')))
    return by_path


def _batches(files):
    # Directory scans silently skip e.g. dist/. Pass explicit relative paths, keeping
    # each command below the Windows UTF-16 limit even with spaces and non-BMP names.
    batch, size = [], 0
    for path in files:
        cost = len(path.encode('utf-16-le')) // 2 + 5
        if size + cost > 24000:
            yield batch
            batch, size = [], 0
        batch.append('./' + path)
        size += cost
    if batch:
        yield batch


def _diagnostic(tool, item, by_path):
    filename, code, start, end, severity, message, suggestion = item
    # Look up exact generated names without resolving untrusted tool output on the filesystem.
    path, lines, trailing_newline = by_path[Path(filename)]
    if trailing_newline and start == end == (len(lines) + 1, 1) and code == 'invalid-syntax':
        # An EOF diagnostic can land just after the final physical line.
        start = end = (len(lines), len(lines[-1]) + 1)
    line, column = start
    end_line, end_column = end
    if (not all(type(n) is int and n > 0 for n in (*start, *end)) or start > end
            or end_line > len(lines) or column > len(lines[line - 1]) + 1
            or end_column > len(lines[end_line - 1]) + 1
            or not re.fullmatch(r'[a-zA-Z0-9-]{1,100}', code)
            or severity not in ('info', 'warning', 'error') or not isinstance(message, str) or not message):
        raise ValueError()
    return dict(tool=tool, code=code, path=path, line=line, column=column, end_line=end_line,
                end_column=end_column, severity=severity, message=redact_secrets(message)[:600], suggestion=suggestion)


def check_snapshot(tool, executable, files, options, unpack, parse):
    """Run one installed static checker with bounded output and no ambient project settings."""
    if not files:
        return [], []
    if executable is None:
        return [], [f'{tool} 检查器未安装或未随软件打包，未进行该项检查。']
    try:
        with tempfile.TemporaryDirectory(prefix='reviewdesk-check-') as folder, tempfile.TemporaryFile() as output:
            root = Path(folder).resolve()
            by_path = _write_snapshot(root, files)
            if tool == 'ty':
                (root / 'ty.toml').write_bytes(b'')
            env = {k: v for k, v in os.environ.items() if k.upper() in ('WINDIR', 'SYSTEMROOT')}
            env.update({k: str(root) for k in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR')})
            env['RAYON_NUM_THREADS'] = '2'
            deadline, remaining, items = time.monotonic() + 20, _MAX_OUTPUT, []
            for batch in _batches(files):
                output.seek(0)
                output.truncate()
                proc = subprocess.run([str(executable), 'check', *options, *batch], cwd=root, env=env,
                                      stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                                      timeout=deadline - time.monotonic(), check=False,
                                      creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                if proc.returncode not in (0, 1):
                    return [], [f'{tool} 检查未完成，请检查工具版本与输入范围。']
                output.seek(0)
                raw = output.read(remaining + 1)
                remaining -= len(raw)
                if remaining < 0:
                    return [], [f'{tool} 输出超过本地容量，未采用不完整结果。']
                try:
                    rows = unpack(json.loads(raw))
                    if not isinstance(rows, list) or (proc.returncode == 1 and not rows):
                        raise ValueError()
                    items.extend(rows)
                except (ValueError, TypeError, KeyError, IndexError, RecursionError):
                    return [], [f'{tool} 输出格式无效，未采用检查结果。']
    except subprocess.TimeoutExpired:
        return [], [f'{tool} 检查超时，请缩小检查范围。']
    except (ValueError, OSError, RecursionError):
        return [], [f'{tool} 检查不可用，请核对 Python 文件路径、容量和工具安装。']
    diagnostics = []
    for item in items[:MAX_FINDINGS]:
        try:
            diagnostics.append(_diagnostic(tool, parse(item), by_path))
        except (KeyError, ValueError, TypeError, IndexError, AttributeError):
            continue
    notes = [] if len(diagnostics) == len(items) else [f'部分 {tool} 诊断位置无效或超过 {MAX_FINDINGS} 条，未采用。']
    return diagnostics, notes


def _parse_ruff(item):
    code = item['code']
    start, end = item['location'], item['end_location']
    level = 'error' if code in ('F821', 'F822', 'F823', 'invalid-syntax') else 'warning'
    if code.startswith('PERF'):
        level = 'info'
    return (item['filename'], code, (start['row'], start['column']), (end['row'], end['column']),
            level, item['message'], _SUGGESTIONS[code])


def _run(files, selection):
    options = ['--isolated', '--no-cache', '--no-fix', '--no-respect-gitignore',
               '--target-version', 'py314', '--output-format', 'json', '--select', selection]
    return check_snapshot('Ruff', ruff_executable(), files, options, lambda rows: rows, _parse_ruff)


def diagnose(files: dict[str, str]) -> tuple[list[dict], list[str]]:
    """Check the editor snapshot, including complexity and performance rules."""
    return _run(files, ','.join([*_RULES, 'B006', 'B008', 'C901', 'F401', 'PERF']))


def check_sources(sources: list[SourceFile]) -> tuple[list[Finding], list[str]]:
    """Preserve the original rule selection and evidence format for saved reviews."""
    files = {source.path: source.content for source in sources}
    items, notes = _run(files, ','.join(_RULES))
    evidence, findings = {}, []
    for item in items:
        code, path = item['code'], item['path']
        if code not in _RULES:
            continue
        if path not in evidence:
            evidence[path] = source_lines(_sanitize(files[path]))
        start, end = item['line'], item['end_line']
        if item['end_column'] == 1 and end > start:
            end -= 1
        category, severity, title, recommendation = _RULES[code]
        findings.append(annotate_static_finding(Finding(
            path, start, end, category, severity, title, "\n".join(evidence[path][start - 1:min(end, start + 2)])[:600],
            recommendation, source="ruff", rule_id=code, confidence=0.9)))
    return findings, notes
