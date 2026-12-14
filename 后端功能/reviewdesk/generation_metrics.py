"""Local, bounded evidence for generation experiments. No source or exception text in attempts."""

from collections import defaultdict
from hashlib import sha256
import json
import logging
import time
from typing import Callable

from .models import utc_now

WINDOW = 100


def _attempt(prepared: dict, response: dict | None, elapsed: int) -> dict:
    stage = 'proposal' if response is not None else prepared.get('_stage', 'request')
    usage = (response or {}).get('usage') or prepared.get('_receipt') or {}
    receipt = usage.get('actual') is True
    checks = (response or {}).get('checks') or {}
    stats = prepared['stats']
    # Same source and requirement text identify a task even when context/model differ.
    key = sha256()
    for path, code in sorted(prepared['frozen']['files'].items()):
        key.update(sha256(path.encode()).digest())
        key.update(sha256(code.encode()).digest())
    return {
        'task': key.hexdigest()[:16], 'mode': prepared['mode'],
        'model': prepared['model'] if prepared['mode'] != 'demo' else '',
        'stage': stage, 'duration_ms': elapsed,
        'compiled': True if stage in ('proposal', 'checks') else False if stage == 'compile' else None,
        'new': len(checks.get('new', [])) if checks.get('complete') else None,
        'estimated': stats.get('estimated_tokens'), 'full': stats.get('full_estimated_tokens'),
        'input': usage.get('prompt_tokens') if receipt else None,
        'output': usage.get('completion_tokens') if receipt else None,
        'cost_usd': usage.get('estimated_cost_usd') if receipt and prepared['mode'] == 'ai' else None,
    }


def measured_generation(workspace, prepared: dict, job: str, generate: Callable[[str], dict]) -> dict:
    """Observe completed and failed attempts independently of transient job cleanup."""
    start = time.monotonic()
    result = None
    try:
        result = generate(job)
        return result
    finally:
        try:
            data = _attempt(prepared, result, round((time.monotonic() - start) * 1000))
            with workspace.knowledge._connection(write=True) as db:
                db.execute('INSERT INTO generation_attempts VALUES (?,?,?,?)', (
                    job, prepared['frozen']['revision_id'], utc_now(), json.dumps(data, ensure_ascii=False)))
        except Exception:
            # Losing telemetry must never resubmit a paid request or discard a usable proposal.
            logging.warning('Generation statistics unavailable for this attempt.')
            if result is not None:
                result.setdefault('warnings', []).append('本次评价指标未写入，生成结果仍可核对和应用。')


def _runs(db, project: str) -> dict:
    records = defaultdict(list)
    previous = {}
    rows = db.execute('''SELECT a.* FROM acceptance_runs a JOIN revisions r ON r.id=a.revision_id
        WHERE r.project_id=? ORDER BY a.created_at DESC,a.rowid DESC LIMIT ?''', (project, WINDOW * 3))
    for item in reversed(rows.fetchall()):
        values = tuple(row['passed'] is True for row in json.loads(item['results_json']))
        suite = item['suite_id']
        old = previous.get(suite)
        previous[suite] = values
        comparable = old is not None and len(old) == len(values)
        records[item['revision_id']].append({
            'suite': suite, 'passed': sum(values), 'total': len(values),
            'fixed': sum(b and not a for a, b in zip(old, values)) if comparable else None,
            'regressed': sum(a and not b for a, b in zip(old, values)) if comparable else None,
        })
    return records


def evaluation(workspace, revision_id: str) -> dict:
    """Pair observed attempts with saved revisions and their latest per-version acceptance run."""
    with workspace.knowledge._connection() as db:
        source = db.execute('SELECT project_id FROM revisions WHERE id=?', (revision_id,)).fetchone()
        if not source:
            raise ValueError('找不到对应的项目版本。')
        project = source['project_id']
        tests = _runs(db, project)
        # Scan only short IDs and the two indexes, never deserialize entire AST snapshots.
        versions = db.execute('''SELECT r.id, r.created_at, a.attempt_id, a.changed_files, h.texts_json, h.paths_json
            FROM revisions r
            LEFT JOIN applied_attempt_index a ON a.revision_id=r.id
            LEFT JOIN applied_requirements h ON h.revision_id=r.id
            WHERE r.project_id=? AND (a.attempt_id IS NOT NULL OR h.revision_id IS NOT NULL)
            ORDER BY r.created_at DESC,r.rowid DESC LIMIT ?''', (project, WINDOW))
        applied, legacy = {}, []
        for version in versions:
            history = tests.get(version['id'], [])
            record = {'version': version['id'], 'files': version['changed_files'] or
                      len(json.loads(version['paths_json'] or '[]')), 'tests': history[-1] if history else None,
                      'requirements': [r[:400] for r in json.loads(version['texts_json'] or '[]')[:10]],
                      'applied_at': version['created_at']}
            if version['attempt_id']:
                applied[version['attempt_id']] = record
            else:
                legacy.append(record)
        rows = db.execute('''SELECT a.* FROM generation_attempts a JOIN revisions r ON r.id=a.revision_id
            WHERE r.project_id=? ORDER BY a.created_at DESC,a.rowid DESC LIMIT ?''', (project, WINDOW))
        attempts = [dict(json.loads(row['data_json']), **applied.pop(row['id'], {}),
                         time=row['created_at'], source=row['revision_id']) for row in rows]
        legacy.extend(applied.values())
    return {'revision_id': revision_id, 'attempts': attempts, 'historical': legacy, 'window': WINDOW}

