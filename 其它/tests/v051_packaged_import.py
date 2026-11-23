"""Real frozen-app/browser 1500-file import acceptance, using only synthetic text."""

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
    parser.add_argument('--output', type=Path, default=ROOT / '其它/verification/v051-ui')
    parser.add_argument('--report', type=Path, default=ROOT / '其它/verification/v051-import-verification.json')
    args = parser.parse_args()
    executable = args.executable.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    node = shutil.which('node') or str(Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe')
    if not Path(node).is_file():
        raise RuntimeError('Node is required only for this browser test driver.')
    with tempfile.TemporaryDirectory(prefix='reviewdesk-v051-import-') as temporary:
        directory = Path(temporary)
        sources = directory / 'synthetic-sources'
        sources.mkdir()
        sentinel = directory / 'REVIEWED_SOURCE_WAS_EXECUTED'
        files = []
        for index in range(1501):
            path = sources / f'file{index:04d}.py'
            content = f'def entry_{index}():\n    return {index}\n'
            if index == 0:
                content += f'from pathlib import Path\nPath({str(sentinel)!r}).write_text("unexpected")\n'
            path.write_text(content, encoding='utf-8')
            files.append(str(path))
        fixture = directory / 'fixture.json'
        fixture.write_text(json.dumps({'files': files, 'sentinel': str(sentinel)}), encoding='utf-8')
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
                if not token or bootstrap['version'] != '0.5.1':
                    raise RuntimeError('Expected an isolated 0.5.1 frozen service.')
                subprocess.run([node, str(ROOT / '前端功能/web/tests/v051-import-smoke.cjs')], check=True, timeout=240,
                               env={**os.environ, 'REVIEWDESK_TEST_URL': url, 'REVIEWDESK_TEST_FIXTURE': str(fixture),
                                    'REVIEWDESK_TEST_OUTPUT': str(output)})
                result = json.loads((output / 'browser-results.json').read_text(encoding='utf-8'))
                with closing(sqlite3.connect(data / 'knowledge.db')) as db:
                    count = db.execute('SELECT COUNT(*) FROM source_files WHERE revision_id=?', (result['revision_id'],)).fetchone()[0]
                    last = db.execute('SELECT content FROM source_files WHERE revision_id=? AND path=?',
                                      (result['revision_id'], result['last_file'])).fetchone()
                assert count == 1500 and last and 'entry_1499' in last[0]
                assert not sentinel.exists()
                result.update(application_version=bootstrap['version'], application_build=bootstrap.get('build_id'),
                              executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                              frozen_executable=str(executable), sqlite_persisted_files=count,
                              sqlite_last_source_preserved=True, isolated_userdata=True,
                              frozen_child_python_path_unavailable=True, system_only_path=child_environment['PATH'],
                              api_called=False, source_executed=False, other_physical_computer_tested=False)
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
                print('V051_FROZEN_IMPORT_OK: 1500 selected/imported/persisted; 1501 rejected; no model requests')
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
