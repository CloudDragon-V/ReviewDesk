"""Local, advisory planning from redacted requirement blocks and existing AST facts."""

import re
from collections import defaultdict

_IDENTIFIER = re.compile(r'[a-zA-Z_][a-zA-Z_0-9]*')
_FILE = re.compile(r'(?<![\w./-])[\w./-]+\.pyw?(?!\w)', re.ASCII | re.IGNORECASE)
_CONSTRAINT = re.compile(
    r'约束|限制|必须|不得|不能|不要|禁止|不许|不改变|保持|保留|兼容|仅|只允许|最多|至少|'
    r'不超过|不低于|默认|未指定|(?<!\d)\d+(?:\.\d+)?[%％折]|\b(?:must|never|only|without)\b', re.IGNORECASE)
_OUTCOME = re.compile(
    r'验收|预期|期望|返回|输出|打印|展示|显示|抛出|提示|得到|应为|'
    r'\b(?:returns?|outputs?|prints?|shows?|raises?|expected)\b', re.IGNORECASE)


def _short(text: str, limit: int = 180) -> str:
    return text if len(text) <= limit else text[:limit] + '…'


def _clauses(text: str) -> tuple[str, list[str], list[str]]:
    """Preserve the author's wording, including conditions attached to an outcome."""
    parts = [p.strip() for p in re.split(r'[。；;\n]+|，(?=约束|限制|必须|不得|不能|禁止|验收|预期|未指定|默认)', text)
             if p.strip()]
    constraints = [p for p in parts if _CONSTRAINT.search(p)]
    acceptance = [p for p in parts if _OUTCOME.search(p)]
    goals = [p for p in parts if not _CONSTRAINT.search(p) and not _OUTCOME.search(p)]
    explicit = [m[1] for p in parts if (m := re.match(r'^(?:目标|需求|意图)\s*[：:]\s*(.+)', p))]
    intent = '；'.join(explicit or goals) or (parts or [text])[0]
    return _short(intent or text), [_short(p) for p in constraints], [_short(p) for p in acceptance]


def _targets(block: dict, local: list[dict], by_name: dict, paths: list[str]) -> tuple[list[dict], bool]:
    """Prefer named symbols. Otherwise use the enclosing or immediately following definition."""
    text = block['text']
    names = _IDENTIFIER.findall(_FILE.sub(' ', text))
    names.extend(re.findall(r'`(\w+)`', text))
    if '主函数' in text:
        names.append('main')
    named, ambiguous = [], False
    for name in dict.fromkeys(names):
        matches = by_name.get(name, [])
        if len(matches) > 1 and paths:
            matches = [s for s in matches if s['path'] in paths] or matches
        if len(matches) > 1:
            ambiguous = True
        named.extend(matches[:4])
        if len(named) >= 4:
            break
    if named:
        return named[:4], ambiguous
    start, end = block['start_line'], block['end_line']
    enclosing = [s for s in local if s['start_line'] <= start <= s['end_line']]
    following = [s for s in local if s['evidence_start_line'] == end + 1]
    if following and (not enclosing or enclosing[-1]['kind'] == 'class'):
        return following[:1], False
    return enclosing[-1:], False


def _conflict(text: str) -> str:
    if '升序' in text and '降序' in text:
        return '同时提到升序和降序，请明确各字段或模式的排序方向。'
    if (re.search(r'(?:不改|不变|保持|保留|不得修改|不能修改).{0,8}(?:签名|接口|参数)', text)
            and re.search(r'(?:新增|增加|删除|移除|添加).{0,8}参数', text)):
        return '保留接口与增删参数可能冲突，请确认允许调整的函数签名。'
    return ''


def build_plan(blocks: list[dict], program: dict, included: set[str], *, desktop_resources: bool = False) -> dict:
    """Describe likely edits without changing model input, budget, or permission to write."""
    by_id = {s['id']: s for s in program['symbols']}
    by_path, by_name = defaultdict(list), defaultdict(list)
    for symbol in by_id.values():
        if symbol['kind'] != 'module' and not symbol['is_lambda']:
            by_path[symbol['path']].append(symbol)
            by_name[symbol['name']].append(symbol)

    reasons = {b['path']: '包含待实现的需求块' for b in blocks}
    known = {info['path'] for info in program['files']}
    items, steps, risks = [], [], []
    targeted, scopes = {}, defaultdict(list)
    for block in blocks:
        path, text = block['path'], block['text']
        location = f"{path}:{block['start_line']}"
        intent, constraints, acceptance = _clauses(text)
        paths = [p for p in _FILE.findall(text) if p in known]
        for referenced in paths:
            reasons.setdefault(referenced, '需求中明确提及此文件')
        symbols, ambiguous = _targets(block, by_path[path], by_name, paths)
        targets = []
        for s in symbols:
            targeted[s['id']] = s
            reasons.setdefault(s['path'], f"需求提及 {_short(s['name'])}")
            targets.append(f"{s['path']} · {_short(s['name'])}")
        scopes[tuple(sorted(s['id'] for s in symbols)) or (path,)].append((location, text))
        items.append({'id': block['id'], 'path': path, 'start_line': block['start_line'],
                      'intent': intent, 'targets': targets, 'constraints': constraints, 'acceptance': acceptance})
        steps.append(f"在 {targets[0] if len(targets) == 1 else location} 落实“{intent}”。")
        if ambiguous:
            risks.append(f'{location} 存在同名定义，请写明目标文件和函数。')
        if not acceptance:
            risks.append(f'{location} 未提取到明确的验收结果，建议补充样例输入和预期输出。')
        if re.search(r'(?:新建|创建|写入|保存到).{0,60}\.(?:json|csv|txt|ya?ml|xlsx)\b', text, re.IGNORECASE | re.ASCII):
            if desktop_resources:
                risks.append(f'{location} 可新建 JSON、CSV 等文本文件。已有资源不会被覆盖，Excel 等二进制文件需由程序运行时生成。')
            else:
                risks.append(f'{location} 生成补丁仅能创建 Python 文件，请区分源码与运行时输出文件。')

    for group in scopes.values():
        conflict = _conflict('\n'.join(text for _, text in group))
        if conflict:
            risks.append('、'.join(location for location, _ in group) + ' ' + conflict)

    # Only resolved edges are evidence of a call. A type name is a weaker clue.
    links = {}
    for call in program['calls']:
        if not call.get('resolved') or (call['source'] not in targeted and call['target'] not in targeted):
            continue
        caller, callee = by_id[call['source']], by_id[call['target']]
        pair = f"{_short(caller['name'])} → {_short(callee['name'])}"
        for s in (caller, callee):
            reasons.setdefault(s['path'], f'静态调用关系 {pair}')
        if len(links) < 4:
            links[pair] = None
    for s in targeted.values():
        for name in _IDENTIFIER.findall(s['signature']):
            matches = by_name.get(name, [])
            if len(matches) == 1 and matches[0]['kind'] == 'class':
                reasons.setdefault(matches[0]['path'], f"{_short(s['name'])} 签名中出现同名类型 {_short(name)}")
    if links:
        steps.append('核对 ' + '、'.join(links) + ' 的参数与返回值是否一致。')
    outcomes = [case for item in items for case in item['acceptance']]
    if outcomes:
        steps.append('用样例核对“' + '”、“'.join(outcomes[:3]) + '”。')
    else:
        steps.append('补充验收样例，确认生成后的输入和输出符合预期。')
    for info in program['files']:
        if info.get('parse_error') and info['path'] in reasons:
            risks.append(f"{info['path']} 静态解析未完成，关联函数可能有遗漏。")
    omitted = [p for p in reasons if p not in included]
    if omitted:
        risks.append(f"{len(omitted)} 个关联文件未纳入生成上下文，本次无法修改。请检查字符预算。")
    if len(reasons) > 40:
        risks.append(f'共识别 {len(reasons)} 个关联文件，计划只展示前 40 个。')
    files = [{'path': p, 'reason': reason, 'in_context': p in included}
             for p, reason in list(reasons.items())[:40]]
    return {'source': 'local', 'items': items, 'files': files, 'steps': steps, 'risks': risks}
