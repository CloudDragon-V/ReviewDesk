"""Frozen-app/browser acceptance for business build packages using synthetic text."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--executable', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=ROOT / '其它/verification/v052-ui')
    parser.add_argument('--report', type=Path, default=ROOT / '其它/verification/v052-build-import-verification.json')
    args = parser.parse_args()
    executable = args.executable.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    node = shutil.which('node') or str(Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe')
    if not Path(node).is_file():
        raise RuntimeError('Node is required only for this browser test driver.')
    with tempfile.TemporaryDirectory(prefix='reviewdesk-v052-build-import-') as temporary:
        directory = Path(temporary)
        sources = directory / 'business-build-sample'
        sentinel = directory / 'REVIEWED_SOURCE_WAS_EXECUTED'
        sentinel_code = f'from pathlib import Path\nPath({str(sentinel)!r}).write_text("unexpected")\n'
        kept = {
            'main.py': 'from src.app.build.models import BuildOrder\nORDER = BuildOrder()\n',
            'src/app/build/__init__.py': sentinel_code,
            'src/app/build/models.py': 'class BuildOrder:\n    quantity = 12\n',
            'src/app/build/migrations.py': 'def migrate_orders():\n    return "manufacturing orders"\n',
        }
        skipped = {
            'build/lib/generated.py': sentinel_code,
            'venv/build/__init__.py': sentinel_code,
            'venv/build/models.py': 'GENERATED_ENVIRONMENT = True\n',
        }
        for relative, content in (kept | skipped).items():
            path = sources / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode('utf-8'))
        fixture = directory / 'fixture.json'
        fixture.write_text(json.dumps({
            'directory': str(sources), 'sentinel': str(sentinel),
            'expected_paths': sorted(kept), 'excluded_paths': sorted(skipped),
            'model_path': 'src/app/build/models.py',
        }), encoding='utf-8')
        data = directory / 'userdata'
        system = Path(os.environ['SystemRoot'])
        child_environment = {**os.environ, 'PATH': os.pathsep.join([str(system / 'System32'), str(system)]),
                             'PYTHONPATH': 'C:/ReviewDesk-No-Python'}
        child_environment.pop('PYTHONHOME', None)
        with (output / 'frozen-process.log').open('wb') as log:
            process = subprocess.Popen([str(executable), '--no-browser', '--data-dir', str(data)],
                                       env=child_environment, stdout=log, stderr=log,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            url = token = None
            try:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(f'Frozen process exited early: {process.returncode}')
                    try:
                        instance = json.loads((data / 'workbench-instance.json').read_text(encoding='utf-8'))
                        url = f"http://127.0.0.1:{instance['port']}"
                        with urllib.request.urlopen(url + '/api/bootstrap', timeout=2) as response:
                            bootstrap = json.load(response)
                        token = bootstrap['token']
                        break
                    except (OSError, ValueError, KeyError):
                        time.sleep(.1)
                if not token or bootstrap['version'] != '0.5.2':
                    raise RuntimeError('Expected an isolated 0.5.2 frozen service.')
                subprocess.run([node, str(ROOT / '前端功能/web/tests/v052-build-import-smoke.cjs')],
                               check=True, timeout=120,
                               env={**os.environ, 'REVIEWDESK_TEST_URL': url, 'REVIEWDESK_TEST_FIXTURE': str(fixture),
                                    'REVIEWDESK_TEST_OUTPUT': str(output)})
                result = json.loads((output / 'browser-results.json').read_text(encoding='utf-8'))
                with closing(sqlite3.connect(data / 'knowledge.db')) as db:
                    persisted = {}
                    for kind, revision in result['revisions'].items():
                        rows = dict(db.execute('SELECT path,content FROM source_files WHERE revision_id=?', (revision,)))
                        if rows != kept:
                            raise AssertionError(f'{kind} SQLite source snapshot differs from expected fixture.')
                        persisted[kind] = len(rows)
                with closing(sqlite3.connect(data / 'workbench.db')) as db:
                    receipts = db.execute('SELECT COUNT(*) FROM usage_receipts').fetchone()[0]
                    kinds = [row[0] for row in db.execute('SELECT kind FROM jobs')]
                if receipts or sentinel.exists():
                    raise AssertionError('Unexpected provider receipt or execution of reviewed source.')
                result.update(application_version=bootstrap['version'], application_build=bootstrap.get('build_id'),
                              executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                              frozen_executable=str(executable), sqlite_persisted_files=persisted,
                              sqlite_exact_source_contents=True, isolated_userdata=True,
                              frozen_child_python_path_unavailable=True, system_only_path=child_environment['PATH'],
                              usage_receipts=receipts, job_kinds=kinds,
                              api_called=False, source_executed=False, other_physical_computer_tested=False)
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                print('V052_FROZEN_BUILD_IMPORT_OK: business package preserved; generated/venv excluded; browser/API/SQLite agree')
            finally:
                if url and token and process.poll() is None:
                    try:
                        request = urllib.request.Request(url + '/api/shutdown', b'{}',
                                  headers={'Content-Type': 'application/json', 'X-ReviewDesk-Token': token})
                        urllib.request.urlopen(request, timeout=5).close()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


if __name__ == '__main__':
    main()
