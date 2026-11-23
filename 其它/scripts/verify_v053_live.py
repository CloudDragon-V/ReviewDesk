"""Exercise the 0.5.3 packaged app with local demonstration records."""

import json
from pathlib import Path
import time
from urllib.request import Request, urlopen


BASE = 'http://127.0.0.1:8092'
OUTPUT = Path(__file__).resolve().parents[1] / 'verification'
token = ''


def call(path, payload=None):
    body = None if payload is None else json.dumps(payload).encode('utf-8')
    headers = {'X-ReviewDesk-Token': token, 'Content-Type': 'application/json'}
    with urlopen(Request(BASE + path, data=body, headers=headers), timeout=30) as response:
        return json.load(response)


def finish(job):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        result = call('/api/jobs/' + job['job_id'])
        if result['status'] not in {'queued', 'running'}:
            assert result['status'] == 'succeeded', result
            return result['result']
        time.sleep(.2)
    raise TimeoutError('Local demonstration task timed out')


bootstrap = call('/api/bootstrap')
token = bootstrap['token']
assert bootstrap['version'] == '0.5.3'
demo = finish(call('/api/demo', {}))
revision_id = demo['revision_id']
revision = call('/api/revisions/' + revision_id)
hashes = {source['path']: source['sha256'] for source in revision['sources']}
records = []
for value, label in [(10, '基准测量'), (8, '目标测量')]:
    records.append(call('/api/revisions/' + revision_id + '/evidence', {
        'kind': 'benchmark', 'status': 'passed', 'exit_code': 0,
        'source_hashes': hashes, 'environment': {'runtime': '0.5.3 功能演示'},
        'summary': label + '：用于检查比较界面的示例数据',
        'metrics': {'name': '示例耗时', 'unit': 'ms', 'workload': '相同演示输入', 'values': [value]},
    }))
comparison = call('/api/benchmark-comparison', {
    'base_evidence_id': records[0]['id'], 'target_evidence_id': records[1]['id'], 'goal': 'lower',
})
assert comparison['comparable'], comparison
assert comparison['comparison_basis'] == 'repeat_measurements'
assert comparison['changes']['median']['percent_change'] == -20
assert comparison['base']['summary']['n'] == 1
assert comparison['base']['summary']['stdev'] is None
assert all(record['metrics']['repeats'] == 1 for record in records)
review = finish(call('/api/review', {'revision_id': revision_id, 'use_ai': False, 'use_ruff': True}))
manual = finish(call('/api/manual', {'revision_id': revision_id, 'use_ai': False}))
report = {
    'version': bootstrap['version'], 'project_id': revision['project_id'], 'revision_id': revision_id,
    'local_review': review, 'local_manual': manual, 'single_measurement_comparison': comparison,
    'repeats_inferred': True, 'tests_required': False, 'warmup_required': False,
    'fixture': 'Synthetic measurement values 10 ms and 8 ms check the comparison workflow.',
}
(OUTPUT / 'v053-live-validation.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({'version': bootstrap['version'], 'review_completed': True, 'manual_completed': True,
                  'comparison': comparison['outcome'], 'sample_count': 1, 'percent_change': -20}, ensure_ascii=False))
