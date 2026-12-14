"""Exercise the current real backend as input without using credentials or model APIs."""

from pathlib import Path
import json
import statistics
import sys
import tempfile
import time
from unittest.mock import patch
import zipfile
import io

from release_metadata import ROOT, metadata

sys.path.insert(0, str(ROOT / '后端功能'))
from reviewdesk.workbench import Workbench, APP_VERSION, BUILD_ID
from reviewdesk.context import source_lines


def finished(workspace: Workbench, identifier: str) -> dict:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        job = workspace.store.get_job(identifier)
        if job['status'] not in ('queued', 'running'):
            if job['status'] != 'succeeded':
                raise RuntimeError(str(job))
            return job['result']
        time.sleep(.01)
    raise RuntimeError('Verification timed out')


def timings(function) -> dict:
    values = []
    for _ in range(20):
        started = time.perf_counter()
        function()
        values.append((time.perf_counter() - started) * 1000)
    return {'count': 20, 'mean_ms': round(statistics.mean(values), 2),
            'p95_ms': round(sorted(values)[18], 2)}


def main() -> None:
    result = {'version': APP_VERSION, 'build_id': BUILD_ID, 'api_called': False}
    with tempfile.TemporaryDirectory(prefix='reviewdesk-v03-real-') as directory, \
            patch('reviewdesk.storage.CredentialStore.get_key', return_value=''), \
            patch('reviewdesk.api.DeepSeekClient.complete', side_effect=AssertionError('Network disabled')):
        workspace = Workbench(Path(directory))
        try:
            started = time.perf_counter()
            imported = finished(workspace, workspace.import_folder('ReviewDesk backend', str(ROOT/'后端功能/reviewdesk')))
            result['import_ms'] = round((time.perf_counter()-started)*1000, 2)
            revision = workspace.get_revision(imported['revision_id'])
            result.update(files=len(revision['sources']), lines=sum(len(source_lines(s['content'])) for s in revision['sources']),
                          symbols=len(revision['program']['symbols']))
            started = time.perf_counter()
            refreshed = finished(workspace, workspace.refresh_project(imported['project_id']))
            result['unchanged_refresh_ms'] = round((time.perf_counter()-started)*1000, 2)
            assert refreshed['unchanged'] and refreshed['revision_id'] == imported['revision_id']
            result['unchanged_refresh_reused_revision'] = True
            result['search'] = timings(lambda: workspace.knowledge.search(imported['revision_id'], '源码 分析 变量 调用'))
            result['history'] = timings(lambda: workspace.knowledge.list_revisions(imported['project_id']))
            for detail in ('summary', 'detailed'):
                started = time.perf_counter()
                saved = finished(workspace, workspace.generate_manual({'revision_id': imported['revision_id'], 'detail': detail}))
                manual = workspace.store.get_manual(saved['manual_id'])
                result[detail] = {'ms': round((time.perf_counter()-started)*1000, 2),
                                  'characters': manual['character_count'], 'parts': len(manual['parts'])}
                assert manual['markdown'] and len(manual['markdown']) < 2_000_000
                if detail == 'summary':
                    assert len(manual['markdown']) < 100_000
                elif manual['parts']:
                    with zipfile.ZipFile(io.BytesIO(workspace.store.manual_bundle(manual['id']))) as archive:
                        assert archive.testzip() is None and len(archive.namelist()) == len(manual['parts']) + 1
                    result['detailed']['zip_crc_ok'] = True
            reviewed = finished(workspace, workspace.generate_review({'revision_id': imported['revision_id'], 'use_ai': False}))
            review = workspace.get_review(reviewed['review_id'])
            assert review['report']['mode'] == 'local'
            # A clean project can have no Ruff diagnostics. Check a known error
            # instead of depending on the wording of an informational note.
            fixture = finished(workspace, workspace.import_files('Ruff CRLF', [
                {'path': 'main.py', 'content': 'x = 1\r\nprint(missing)\r\ny = 2\r\n'}], new_project=True))
            checked = finished(workspace, workspace.generate_review(
                {'revision_id': fixture['revision_id'], 'use_ai': False}))
            exported = json.loads(workspace.review_download(checked['review_id'], 'json'))
            assert [(f['start_line'], f['evidence']) for f in exported['findings']
                    if f['source'] == 'ruff' and f['rule_id'] == 'F821'] == [(2, 'print(missing)')]
            result['review'] = {'findings': len(review['report']['findings']), 'ruff_verified': True,
                                'md_exported': bool(workspace.review_download(review['id'], 'md')),
                                'json_exported': bool(json.loads(workspace.review_download(review['id'], 'json')))}
            result['ok'] = True
        finally:
            workspace.close()
    output = ROOT / '其它/verification' / f"{metadata()['tag']}-real-project-smoke.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
