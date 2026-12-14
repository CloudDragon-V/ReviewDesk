"""Deterministic file relevance from the masked Python program, without imports or execution."""

import re
from collections import defaultdict


def rank_files(files: dict[str, str], blocks: list[dict], program: dict, active_path: str,
               include_paths: list[str] | None = None) -> list[dict]:
    """Run bounded personalized PageRank over bidirectional, resolved cross-file calls."""
    if include_paths is None:
        include_paths = []
    if (not isinstance(include_paths, list) or len(include_paths) > len(files)
            or any(not isinstance(p, str) or p not in files for p in include_paths)
            or len(set(include_paths)) != len(include_paths)):
        raise ValueError('手动补充的路径必须是当前源码快照内不重复的文件。')
    manual = set(include_paths)
    requested = {block['path'] for block in blocks}
    required = requested | manual | ({active_path} if active_path else set())
    paths = sorted(files)
    reasons = defaultdict(list)
    for path in paths:
        if path in requested:
            reasons[path].append('包含需求块')
        if path == active_path:
            reasons[path].append('活动文件')
        if path in manual:
            reasons[path].append('手动补充')
    names = set(re.findall(r'[A-Za-z_][A-Za-z_0-9]{2,}', '\n'.join(b['text'] for b in blocks)))
    edges, matches = defaultdict(set), {}
    owners = {}
    for symbol in program['symbols']:
        path = owners[symbol['id']] = symbol['path']
        if symbol['kind'] != 'module' and symbol['name'] in names:
            matches.setdefault(path, symbol['name'])
    for call in program['calls']:
        if not call.get('resolved'):
            continue
        left, right = owners[call['source']], owners[call['target']]
        if left != right:
            edges[left].add(right)
            edges[right].add(left)
    neighbors = {p: sorted(edges[p]) for p in paths}
    weights = {p: 4 * (p in required) + (p in matches) for p in paths}
    total = sum(weights.values())
    seeds = {p: weights[p] / total if total else 1 / len(paths) for p in paths}
    scores = seeds
    # Restart at the seed files, including mass from isolated files.
    for _ in range(16):
        restart = .25 + .75 * sum(scores[p] for p in paths if not neighbors[p])
        updated = {p: restart * seeds[p] for p in paths}
        for p, links in neighbors.items():
            if links and scores[p]:
                share = .75 * scores[p] / len(links)
                for other in links:
                    updated[other] += share
        scores = updated
    result = []
    for p in sorted(paths, key=lambda p: (p not in required, -scores[p], len(files[p]), p)):
        if p in matches:
            reasons[p].append(f"需求提及符号 {matches[p][:80]}")
        direct = next((q for q in neighbors[p] if q in required), None)
        if direct:
            reasons[p].append(f'与 {direct} 存在直接调用关系')
        elif not reasons[p]:
            reasons[p].append('通过调用链间接关联' if scores[p] and total else '未发现直接关联，按剩余预算补充')
        result.append({'path': p, 'reason': '，'.join(reasons[p]), 'score': round(scores[p], 8),
                       'required': p in required, 'manual': p in manual, 'selected': False})
    return result
