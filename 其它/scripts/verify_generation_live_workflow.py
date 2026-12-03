"""Opt-in live generation/apply of synthetic code on an isolated loopback instance."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
import time
from urllib.parse import urlparse
import urllib.error
import urllib.request

from verify_generation_live import EVIDENCE, SOURCE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    args = parser.parse_args()
    base = args.url.rstrip('/')
    if urlparse(base).hostname not in {'127.0.0.1', 'localhost'}:
        raise SystemExit('An isolated local verification instance is required.')
    token = ''
    report = {'passed': False, 'model': 'gpt-6-astra', 'synthetic_only': True,
              'automatic_retry': False, 'url': base, 'checked_at': datetime.now(timezone.utc).isoformat()}

    def api(path, payload=None):
        request = urllib.request.Request(base + '/api' + path,
            data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'X-ReviewDesk-Token': token})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read(8_000_000))
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            raise RuntimeError(f'Local API returned HTTP {code}') from None

    def wait(job_id):
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            result = api('/jobs/' + job_id)
            if result['status'] not in {'queued', 'running'}:
                if result.get('usage'):
                    report['usage'] = {key: result['usage'].get(key) for key in
                        ('actual', 'prompt_tokens', 'completion_tokens', 'estimated_cost_usd')}
                if result['status'] != 'succeeded':
                    raise RuntimeError('Synthetic workflow task did not succeed; not retried.')
                return result['result']
            time.sleep(.2)
        raise TimeoutError('Synthetic workflow exceeded verification deadline; not retried.')

    try:
        bootstrap = api('/bootstrap')
        token = bootstrap['token']
        report.update(version=bootstrap['version'], build_id=bootstrap['build_id'])
        if bootstrap['build_id'] != '20261203.4':
            raise RuntimeError('Refusing to send against an old or unrelated backend build.')
        project = wait(api('/import', {'project_name': '合成需求修复验收', 'new_project': True,
            'files': [{'path': 'main.py', 'content': SOURCE}]})['job_id'])
        revision = project['revision_id']
        preview = api('/generation/preview', {'revision_id': revision, 'active_path': 'main.py',
            'model': report['model'], 'max_cost_usd': '10', 'mode': 'ai', 'budget': 24000})
        if len(preview['requirements']) != 1 or not preview['generation_allowed']:
            raise RuntimeError('Synthetic requirement did not produce an eligible local preview.')
        reservation = Decimal(preview['estimated_cost_usd'])
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        ledger_path = EVIDENCE / 'live-api-budget.json'
        ledger = (json.loads(ledger_path.read_text(encoding='utf-8')) if ledger_path.exists()
                  else {'limit_usd': '10', 'requests': []})
        reserved = sum((Decimal(item['reserved_usd']) for item in ledger['requests']), Decimal(0))
        if not reservation.is_finite() or reservation <= 0 or reserved + reservation > Decimal(ledger['limit_usd']):
            raise RuntimeError('Live verification budget ceiling reached; request not sent.')
        ledger['requests'].append({'phase': 'frozen-workflow', 'model': report['model'],
            'reserved_usd': str(reservation), 'time': report['checked_at']})
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding='utf-8')
        report['reserved_usd'] = str(reservation)
        proposal = wait(api('/generation/generate', {'preview_id': preview['preview_id']})['job_id'])
        report['proposal_received'] = bool(proposal.get('proposal_id') and proposal.get('edits'))
        applied = wait(api('/generation/apply', {'proposal_id': proposal['proposal_id'], 'revision_id': revision})['job_id'])
        after = applied['revision_id']
        report['new_revision_created'] = after != revision
        before_source = api('/revisions/' + revision)['sources'][0]['content']
        after_source = api('/revisions/' + after)['sources'][0]['content']
        report['old_revision_preserved'] = before_source == SOURCE
        report['requirement_replaced'] = '##' not in after_source
        report['compiled'] = api('/execution/compile', {'revision_id': after})['ok']
        report['notebook_present'] = bool(api('/generation/notebook/' + after)['memory'])
        journal = api('/projects/' + project['project_id'] + '/journal')['events']
        report['generation_journal_present'] = any(item['kind'] == 'generation' and item['revision_id'] == after for item in journal)
        report['passed'] = all(report.get(key) for key in ('proposal_received', 'new_revision_created',
            'old_revision_preserved', 'requirement_replaced', 'compiled', 'notebook_present', 'generation_journal_present'))
    except Exception as error:
        report['failure_type'] = type(error).__name__
    finally:
        token = ''
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / 'live-frozen-workflow.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False))
    if not report['passed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
