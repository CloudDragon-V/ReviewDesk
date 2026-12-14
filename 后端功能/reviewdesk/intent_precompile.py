"""Natural-language source markers and exact, in-memory generation previews.

All input is an immutable source snapshot. This module never opens a project
directory, imports its modules, writes its files, or executes its code.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
import hashlib
import io
import ntpath
import re
import tokenize
import warnings

from .analysis import MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, PYTHON_SUFFIXES
from .generation_resources import validate_resource
from .knowledge import _relative_path
from .languages import get_adapter
from .models import SourceFile
from .repo_map import rank_files
from .project_sources import prepare_uploaded_sources


MAX_BLOCKS = 32
MAX_REQUIREMENT_CHARS = 8000
MAX_EDITS = 40


class ProposalCompileError(ValueError):
    """A structurally valid replacement produced code that cannot compile."""


def _files(files: dict[str, str]) -> dict[str, str]:
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError(f"预编译需要 1 至 {MAX_FILES} 个 Python 源码文件。")
    checked, seen, size = {}, set(), 0
    for path, text in files.items():
        clean = _relative_path(path)
        if clean != path or not clean.lower().endswith(PYTHON_SUFFIXES):
            raise ValueError("预编译路径必须是规范的项目内 Python 相对路径。")
        if clean.casefold() in seen:
            raise ValueError("源码路径存在大小写冲突。")
        if not isinstance(text, str) or '\x00' in text:
            raise ValueError(f"源码必须是无空字节的文本：{path}")
        try:
            length = len(text.encode('utf-8'))
        except UnicodeError:
            raise ValueError(f"源码包含无效 Unicode：{path}") from None
        if length > MAX_FILE_BYTES:
            raise ValueError(f"源码超过单文件 256 KiB 上限：{path}")
        size += length
        if size > MAX_TOTAL_BYTES:
            raise ValueError("源码超过项目 8 MiB 上限。")
        checked[clean] = text
        seen.add(clean.casefold())
    return checked


def _lines(text: str) -> list[str]:
    """Python physical lines; Unicode separators inside strings are not newlines."""
    return [line for line in re.findall(r'[^\r\n]*(?:\r\n|\r|\n|$)', text) if line]


def _openers(text: str, path: str) -> Iterator[tuple[int, str, bool]]:
    """Yield whole-line comment markers in a single Python token stream."""
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    lines = normalized.split('\n')
    depth, strings, logical_start = 0, 0, True
    try:
        for token in tokenize.generate_tokens(io.StringIO(normalized).readline):
            token_name = tokenize.tok_name.get(token.type, '')
            if token_name in {'FSTRING_START', 'TSTRING_START'}:
                strings += 1
                logical_start = False
                continue
            if token_name in {'FSTRING_END', 'TSTRING_END'}:
                strings = max(0, strings - 1)
                continue
            if strings:
                continue
            if token.type == tokenize.COMMENT:
                row, col = token.start
                marker = token.string.strip()
                if (not lines[row - 1][:col].strip() and marker.startswith('##')
                        and (marker == '##' or marker.endswith('##'))):
                    yield row, marker, logical_start and depth == 0
                continue
            if token.type == tokenize.NEWLINE:
                logical_start = True
                continue
            if token.type in {tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER}:
                continue
            if token.type == tokenize.OP:
                if token.string in '([{':
                    depth += 1
                elif token.string in ')]}':
                    depth = max(0, depth - 1)
            logical_start = False
    except tokenize.TokenError:
        # An unfinished string or parenthesized expression has no further
        # trustworthy marker positions. The static adapter reports its syntax.
        return
    except (IndentationError, SyntaxError) as exc:
        raise ValueError(f"{path}:{getattr(exc, 'lineno', 1)} 缩进或词法不完整，无法可靠识别后续需求块。") from None


def _ending(line: str) -> str:
    return '\r\n' if line.endswith('\r\n') else '\n' if line.endswith('\n') else '\r' if line.endswith('\r') else ''


def _mask_lines(lines: list[str], block: dict) -> None:
    start, end = block['start_line'] - 1, block['end_line']
    for i in range(start, end):
        ending = _ending(lines[i])
        placeholder = ('pass  # pending natural-language requirement' if block.get('statement_position', True)
                       else '# pending natural-language requirement')
        lines[i] = (block['indent'] + placeholder if i == start else '') + ending


def scan_requirements(files: dict[str, str], *,
                      previous: tuple[dict[str, str], list[dict]] | None = None) -> list[dict]:
    """Recognize whole-line ## request ## or standalone ## comment blocks.

    Floor division, comments, ordinary strings, multiline strings and f-string
    bodies are never marker openers. Requirement text itself is not Python.
    Only the editor's background hints pass a previous successful scan.
    All validation and submission paths rescan their own exact inputs.
    """
    return _scan_checked(_files(files), previous)


def _scan_checked(checked: dict[str, str], previous=None) -> list[dict]:
    result = []
    unchanged = defaultdict(list)
    if previous is not None:
        for block in previous[1]:
            unchanged[block['path']].append(block)
    for path, content in checked.items():
        if '##' not in content:
            continue
        if previous is not None and previous[0].get(path) == content:
            if len(result) + len(unchanged[path]) > MAX_BLOCKS:
                raise ValueError(f"一次预编译最多处理 {MAX_BLOCKS} 个需求块。")
            result.extend(dict(block) for block in unchanged[path])
            continue
        original = _lines(content)
        offsets, offset = [], 0
        for line in original:
            offsets.append(offset)
            offset += len(line)
        end = 0
        for start, marker, statement in _openers(content, path):
            # A valid multiline block contains only comments and blank lines.
            # Inner examples and the closing marker are not independent tasks.
            if start <= end:
                continue
            if marker == '##':
                end = next((i + 1 for i in range(start, len(original)) if original[i].strip() == '##'), None)
                if end is None:
                    raise ValueError(f"{path}:{start} 需求块未闭合；请用独占一行的 ## 结束。")
                parts = []
                for index in range(start, end - 1):
                    line = original[index].rstrip('\r\n').lstrip(' \t')
                    if not line:
                        parts.append('')
                        continue
                    if not line.startswith('#'):
                        raise ValueError(f"{path}:{index + 1} 多行需求正文必须为注释；请在每行文字前加 #。")
                    line = line[1:]
                    parts.append(line[1:] if line.startswith(' ') else line)
                text = '\n'.join(parts).strip()
            else:
                end, text = start, marker[2:-2].strip()
            if not text:
                raise ValueError(f"{path}:{start} 需求块不能为空。")
            if len(text) > MAX_REQUIREMENT_CHARS:
                raise ValueError(f"{path}:{start} 单个需求块超过 {MAX_REQUIREMENT_CHARS} 字符。")
            if len(result) >= MAX_BLOCKS:
                raise ValueError(f"一次预编译最多处理 {MAX_BLOCKS} 个需求块。")
            raw = ''.join(original[start - 1:end])
            identity = hashlib.sha256(f'{path}:{start}:{raw}'.encode('utf-8')).hexdigest()[:16]
            block = {'id': 'intent-' + identity, 'path': path, 'start_line': start, 'end_line': end,
                     'text': text, 'raw': raw, 'offset': offsets[start - 1],
                     'end_offset': offsets[start - 1] + len(raw),
                     'statement_position': statement,
                     'indent': original[start - 1][:len(original[start - 1]) - len(original[start - 1].lstrip(' \t'))]}
            result.append(block)
    return result


def mask_requirements(files: dict[str, str], blocks: list[dict] | None = None) -> dict[str, str]:
    """Return same-line-count, analysis-only placeholders; never generated code."""
    checked = _files(files)
    actual = _scan_checked(checked)
    if blocks is not None and blocks != actual:
        raise ValueError("需求块与当前源码不一致，请重新扫描后预编译。")
    return _mask_checked(checked, actual)


def _mask_checked(checked: dict[str, str], actual: list[dict]) -> dict[str, str]:
    """Only for markers just scanned from this exact local snapshot."""
    result = dict(checked)
    by_path = defaultdict(list)
    for block in actual:
        by_path[block['path']].append(block)
    for path, entries in by_path.items():
        lines = _lines(result[path])
        for entry in entries:
            _mask_lines(lines, entry)
        result[path] = ''.join(lines)
    return result


def _program(files: dict[str, str]) -> dict:
    return get_adapter('python').analyze([
        SourceFile(path, text, hashlib.sha256(text.encode('utf-8')).hexdigest())
        for path, text in sorted(files.items())
    ])


def _notebook(files: dict[str, str], program: dict, requirements: list[dict]) -> str:
    lines = ['# 项目记事本', '', '由当前源码静态生成；不代表运行结果或功能验证。',
             f"Python 文件 {len(files)} 个；待实现需求 {len(requirements)} 个。", '', '## 文件与接口']
    by_path = defaultdict(list)
    for symbol in program['symbols']:
        if symbol['kind'] != 'module':
            by_path[symbol['path']].append(symbol['signature'])
    for path in sorted(files):
        signatures = by_path[path]
        lines.append(f"- {path}: " + ('；'.join(signatures[:6]) or '无已解析函数/类'))
        if len(signatures) > 6:
            lines.append(f"  另有 {len(signatures) - 6} 个接口未列出。")
        if sum(len(s) + 1 for s in lines) > 3900:
            lines.append('其余接口因记事本长度限制省略；完整结构仍可查看。')
            break
    names = {s['id']: s['qualified_name'] for s in program['symbols']}
    calls = sorted((c for c in program['calls'] if c.get('resolved') and c.get('target')),
                   key=lambda c: (c['path'], c['line'], c['source'], c['target']))
    lines.extend(['', '## 静态调用'])
    lines.extend(f"- {names.get(c['source'], c['source'])} → {names.get(c['target'], c['target'])}" for c in calls[:12])
    if requirements:
        lines.extend(['', '## 待实现需求'])
        ordered = sorted(requirements, key=lambda r: (r['path'], r['start_line']))
        lines.extend(f"- {r['path']}:{r['start_line']} {r['text'][:180]}" for r in ordered[:8])
    lines.extend(['', '## 分析边界'])
    if requirements:
        lines.append('- 需求块临时替换为 pass 以分析周边代码；占位不代表已实现。')
    lines.append('- 静态调用无法覆盖全部动态分派、回调和运行时行为。')
    lines.extend('- ' + warning[:250] for warning in sorted(program.get('limitations', []))[:5])
    text = '\n'.join(lines) + '\n'
    return text if len(text) <= 6000 else text[:5940] + '\n[记事本已截短，完整源码未因此截断]\n'


def build_notebook(files: dict[str, str]) -> str:
    checked = _files(files)
    blocks = _scan_checked(checked)
    return _notebook(checked, _program(_mask_checked(checked, blocks)), blocks)


def annotate_program(program: dict, sources: list[SourceFile]) -> None:
    """Keep the bounded notebook with each saved Python revision, including drafts."""
    files = {source.path: source.content for source in sources}
    try:
        checked = _files(files)
        blocks = _scan_checked(checked)
        facts = _program(_mask_checked(checked, blocks)) if blocks else program
        program['generation_memory'] = _notebook(checked, facts, blocks)
        program['generation_state'] = {
            'status': 'pending_requirements' if blocks else 'no_requirements',
            'pending': len(blocks),
        }
    except ValueError as exc:
        # A half-typed block must remain saveable in the ordinary editor.
        program['generation_memory'] = '# 项目记事本\n需求标记尚未完整，修正后保存或重新扫描即可更新。\n'
        program['generation_state'] = {'status': 'invalid_requirements', 'pending': None, 'message': str(exc)}


def select_context(files: dict[str, str], blocks: list[dict], budget: int = 24000,
                   active_path: str = '', include_paths: list[str] | None = None) -> dict:
    """Return the bounded generation context without retaining the analysis."""
    context, _ = prepare_context(files, blocks, budget, active_path, include_paths)
    return context


def prepare_context(files: dict[str, str], blocks: list[dict], budget: int = 24000,
                    active_path: str = '', include_paths: list[str] | None = None,
                    project_memory: str = '') -> tuple[dict, dict]:
    """Share one masked static analysis between context selection and local planning."""
    checked = _files(files)
    actual = _scan_checked(checked)
    if blocks != actual:
        raise ValueError("需求块已变化，请重新扫描。")
    if type(budget) is not int or not 1 <= budget <= MAX_TOTAL_BYTES:
        raise ValueError("上下文字符预算无效。")
    if active_path and active_path not in checked:
        raise ValueError("活动文件不在源码快照内。")
    program = _program(_mask_checked(checked, actual))
    memory = _notebook(checked, program, actual)
    if project_memory:
        memory += '\n' + project_memory
    ranking = rank_files(checked, blocks, program, active_path, include_paths)
    used = len(memory) + sum(len(block['text']) for block in blocks)
    selected, omitted = {}, []
    for row in ranking:
        path = row['path']
        if used + len(checked[path]) <= budget:
            selected[path] = checked[path]
            used += len(checked[path])
            row['selected'] = True
        elif row['required']:
            raise ValueError("预算不足以完整包含需求文件、活动文件、手动补充文件与记事本，请减少必选内容或增加字符预算。")
        else:
            omitted.append(path)
    return {'files': selected, 'memory': memory, 'source_chars': sum(map(len, checked.values())),
            'context_chars': used, 'omitted_files': omitted, 'context_map': ranking}, program


def _changes(before_files: dict, after_files: dict, before: dict, after: dict) -> list[dict]:
    def index(program):
        groups = defaultdict(list)
        for symbol in program['symbols']:
            if symbol['kind'] != 'module':
                groups[(symbol['path'], symbol['qualified_name'], symbol['kind'])].append(symbol)
        return groups
    old, new = index(before), index(after)
    result = []
    # Keep only the two versions of the current file. Keys are sorted by path.
    before_lines = after_lines = None
    current_path = None

    def add(left, right):
        nonlocal current_path, before_lines, after_lines
        if left and right:
            path = left['path']
            if path != current_path:
                current_path = path
                before_lines = _lines(before_files[path])
                after_lines = _lines(after_files[path])
            if (before_lines[left['start_line'] - 1:left['end_line']] ==
                    after_lines[right['start_line'] - 1:right['end_line']]):
                return
        item = right or left
        old_params = {p['name']: p for p in left['parameters']} if left else {}
        new_params = {p['name']: p for p in right['parameters']} if right else {}
        parameters = []
        for name in sorted(old_params.keys() | new_params.keys()):
            if old_params.get(name) == new_params.get(name):
                continue
            def describe(p):
                if p is None:
                    return '无'
                return f"{p['name']}: {p['annotation'] or '未标注类型'}; 默认值 {p['default'] or '无'}; {p['description']}"
            parameters.append(f"{name}: {describe(old_params.get(name))} → {describe(new_params.get(name))}")
        if set(old_params) == set(new_params) and list(old_params) != list(new_params):
            parameters.append('参数顺序：' + ', '.join(old_params) + ' → ' + ', '.join(new_params))
        result.append({'kind': 'added' if left is None else 'removed' if right is None else
                       'signature_changed' if left['signature'] != right['signature'] else 'body_changed',
                       'path': item['path'], 'name': item['qualified_name'],
                       'before_signature': left['signature'] if left else '',
                       'after_signature': right['signature'] if right else '', 'parameters': parameters})
    for key in sorted(old.keys() | new.keys()):
        left, right = old.get(key, []), new.get(key, [])
        if len(left) <= 1 and len(right) <= 1:
            add(left[0] if left else None, right[0] if right else None)
        else:
            # Repeated qualified names cannot safely be paired using line IDs.
            for entry in left:
                add(entry, None)
            for entry in right:
                add(None, entry)
    return result


def make_proposal(files: dict[str, str], response: dict, allowed_paths=None, *,
                  desktop_resources: bool = False) -> dict:
    """Validate edits and keep optional desktop resources outside the Python snapshot."""
    checked = _files(files)
    requirements = _scan_checked(checked)
    if (not isinstance(response, dict) or not isinstance(response.get('summary'), str)
            or not response['summary'].strip() or len(response['summary']) > 8000):
        raise ValueError("生成结果缺少有效的 summary。")
    raw_edits = response.get('edits')
    if isinstance(raw_edits, list) and not raw_edits:
        raise ValueError("模型没有返回可应用的代码改动。请补充实现所需的项目上下文或明确需求后重新生成。")
    if not isinstance(raw_edits, list) or not 1 <= len(raw_edits) <= MAX_EDITS:
        raise ValueError(f"生成结果应包含 1 至 {MAX_EDITS} 项文件改动。")
    allowed = set(checked) if allowed_paths is None else set(allowed_paths)
    grouped = defaultdict(list)
    created = {}
    resources: set[str] = set()
    resource_bytes = 0
    for edit in raw_edits:
        if not isinstance(edit, dict) or any(not isinstance(edit.get(k), str) for k in ('path', 'old', 'new', 'reason')):
            raise ValueError("每项修改必须含字符串 path、old、new、reason。")
        path = _relative_path(edit['path'])
        action = edit.get('action', 'replace')
        if action not in ('replace', 'create'):
            raise ValueError("文件改动 action 只能是 replace（修改）或 create（新建）。")
        if path != edit['path']:
            raise ValueError("文件改动路径必须是规范的项目内相对路径。")
        old, new = edit['old'], edit['new']
        if action == 'create':
            if old or len(new) > MAX_FILE_BYTES or len(edit['reason']) > 8000:
                raise ValueError(f"新建文件应提供空 old 和完整 new 内容，且不能超过长度上限：{path}")
            if desktop_resources is True and not path.lower().endswith(PYTHON_SUFFIXES):
                validate_resource(path, new)
                resource_bytes += len(new.encode('utf-8'))
                if resource_bytes > MAX_TOTAL_BYTES:
                    raise ValueError("本次生成的资源文件合计超过 8 MiB 上限。")
                resources.add(path)
            elif not path.lower().endswith(PYTHON_SUFFIXES) or ntpath.isreserved(path):
                raise ValueError("新建文件必须使用有效的 Python 文件路径，例如 items.py 或 data/items.py。")
            key = path.casefold()
            occupied = {item.casefold() for item in (*checked, *created)}
            if any(key == item or key.startswith(item + '/') or item.startswith(key + '/') for item in occupied):
                raise ValueError(f"新建文件路径已被占用，或与项目中的文件、目录发生冲突：{path}")
            created[path] = edit
            continue
        if path not in checked or path not in allowed:
            raise ValueError(f"修改路径不在本次发送的源码内：{edit['path']}")
        if not old or old == new or max(len(old), len(new)) > MAX_FILE_BYTES or len(edit['reason']) > 8000:
            raise ValueError(f"替换为空、无实际变化或超过长度上限：{path}")
        start = checked[path].find(old)
        if start < 0 or checked[path].find(old, start + 1) >= 0:
            raise ValueError(f"old 必须在原始源码中精确出现一次：{path}")
        end = start + len(old)
        if any(start < previous_end and end > previous_start for previous_start, previous_end, _ in grouped[path]):
            raise ValueError(f"同文件替换重叠或依赖前一次替换：{path}")
        grouped[path].append((start, end, edit))
    after_files, edits = dict(checked), []
    for path in sorted(grouped.keys() | created.keys()):
        if path in resources:
            edits.append({'action': 'create', 'path': path, 'before': '',
                          'after': created[path]['new'], 'reason': created[path]['reason']})
            continue
        entries = grouped.get(path, [])
        before = checked.get(path, '')
        after = before
        if path in created:
            after = created[path]['new']
        for start, end, edit in sorted(entries, key=lambda e: e[0], reverse=True):
            after = after[:start] + edit['new'] + after[end:]
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', SyntaxWarning)
                compile(after, path, 'exec', dont_inherit=True)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            raise ProposalCompileError(f"生成后的 Python 编译检查失败：{path}:{getattr(exc, 'lineno', 1)}。源码尚未写入。") from None
        after_files[path] = after
        edits.append({'action': 'create' if path in created else 'replace',
                      'path': path, 'before': before, 'after': after,
                      'reason': (created[path]['reason'] if path in created else
                                 '\n'.join(edit['reason'] for _, _, edit in entries))})
    _files(after_files)
    created_sources = created.keys() - resources
    if created_sources:
        # Reuse import exclusions and package detection, including newly created
        # __init__.py files. The caller keeps exact source bytes in its proposal.
        sources, _ = prepare_uploaded_sources([{'path': p, 'content': c} for p, c in after_files.items()])
        if not created_sources.issubset({source.path for source in sources}):
            raise ValueError("新建文件不能位于隐藏、依赖、构建产物或敏感配置路径中，且必须符合项目容量限制。")
    remaining = _scan_checked(after_files)
    if remaining:
        first = remaining[0]
        raise ValueError(f"生成后仍有未实现需求块：{first['path']}:{first['start_line']}；本次预编译必须处理全部需求。")
    return {'summary': response['summary'], 'requirements': requirements, 'edits': edits}


def compare_programs(before_files: dict[str, str], after_files: dict[str, str]) -> dict:
    """Compute matching graph, parameter and notebook deltas for two snapshots.

    There need not be a requirement in the earlier version. Callers publishing
    derived fields must pass fully redacted snapshots, rather than attempting
    to redact isolated expressions after their assignment context is lost.
    """
    before, after = _files(before_files), _files(after_files)
    before_blocks, after_blocks = _scan_checked(before), _scan_checked(after)
    masked_before = _mask_checked(before, before_blocks)
    masked_after = _mask_checked(after, after_blocks)
    before_program, after_program = _program(masked_before), _program(masked_after)
    return {'symbol_changes': _changes(masked_before, masked_after, before_program, after_program),
            'program_before': before_program, 'program_after': after_program,
            'memory_before': _notebook(before, before_program, before_blocks),
            'memory_after': _notebook(after, after_program, after_blocks),
            'warnings': list(dict.fromkeys(['调用关系与参数变化来自静态分析，不代表运行时状态。',
                                           *before_program.get('limitations', []), *after_program.get('limitations', [])]))}


DEMO_FILES = {
    'models.py': 'from dataclasses import dataclass\n\n\n@dataclass\nclass Finding:\n    message: str\n    risk: str\n',
    'result_view.py': 'from models import Finding\n\n\ndef visible_findings(findings: list[Finding]) -> list[Finding]:\n    return findings\n',
    'controller.py': 'from models import Finding\nfrom result_view import visible_findings\n\n\n##\n# 为审查结果增加按风险级别筛选，并让调用方传入所选风险；未指定风险时展示全部结果。\n##\ndef show_results(findings: list[Finding]) -> list[Finding]:\n    return visible_findings(findings)\n',
}


def demo_response(files: dict[str, str]) -> dict:
    checked = _files(files)
    if checked != DEMO_FILES:
        raise ValueError("离线演示仅支持原始的三文件风险筛选示例；请重新导入演示，或使用模型生成处理当前项目。")
    changed = {
        'models.py': DEMO_FILES['models.py'] + '\n\ndef matches_risk(finding: Finding, risk: str | None = None) -> bool:\n    return risk is None or finding.risk == risk\n',
        'result_view.py': 'from models import Finding, matches_risk\n\n\ndef visible_findings(findings: list[Finding], risk: str | None = None) -> list[Finding]:\n    return [finding for finding in findings if matches_risk(finding, risk)]\n',
        'controller.py': '''from models import Finding
from result_view import visible_findings


# 支持按风险级别筛选；未指定风险时展示全部结果。
def show_results(findings: list[Finding], risk: str | None = None) -> list[Finding]:
    return visible_findings(findings, risk)


if __name__ == "__main__":
    sample = [Finding("输入未经校验", "high"), Finding("命名不清晰", "low")]
    print("全部结果:", len(show_results(sample)))
    print("高风险:", len(show_results(sample, "high")))
    print("低风险:", len(show_results(sample, "low")))
''',
    }
    reasons = {'models.py': '新增复用的风险匹配函数。', 'result_view.py': '增加可选风险参数并调用匹配函数筛选结果。',
               'controller.py': '将风险参数传给展示层。直接运行此文件可查看全部、高风险和低风险的结果数量。'}
    return {'summary': '离线固定示例：完成风险筛选需求，联动三个文件的参数和调用。',
            'edits': [{'path': path, 'old': checked[path], 'new': after, 'reason': reasons[path]} for path, after in changed.items()]}
