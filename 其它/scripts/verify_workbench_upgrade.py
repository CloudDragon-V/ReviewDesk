"""Exercise an isolated real 0.4.1 -> 0.5.0 Windows install and data migration."""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
import urllib.request
import winreg

OTHER = Path(__file__).resolve().parents[1]
EVIDENCE = OTHER / 'verification'
INSTALL = EVIDENCE / 'v05-upgrade-app'
DATA = EVIDENCE / 'v05-upgrade-userdata'
REGISTRY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\{A3C99F8B-48EE-4C35-8C32-5F773401F8E7}_is1'


def run(executable: Path, *args: str, env=None) -> None:
    """Run only our selected installer/application, hidden and with a deadline."""
    subprocess.run([str(executable), *args], cwd=EVIDENCE, env=env, check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=180)


def rows(database: str, query: str) -> dict:
    with closing(sqlite3.connect(DATA / database)) as connection:
        return dict(connection.execute(query))


def main() -> None:
    """Never replace an existing normal installation or reuse prior test data."""
    assert INSTALL.resolve().is_relative_to(EVIDENCE.resolve())
    if INSTALL.exists() or DATA.exists():
        raise RuntimeError('Upgrade verification directories already exist; retain them and select a fresh name.')
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY) as key:
            existing = winreg.QueryValueEx(key, 'InstallLocation')[0]
        raise RuntimeError('An existing Reading installation is registered; leave it untouched.')
    except FileNotFoundError:
        pass
    installers = {version: OTHER / '安装包' / f'ReviewDeskReading-{version}-Setup-win-x64.exe'
                  for version in ('0.4.1', '0.5.0')}
    if not all(path.is_file() for path in installers.values()):
        raise RuntimeError('Both frozen installers are required.')
    env = dict(os.environ)
    env['PATH'] = str(Path(os.environ['SystemRoot']) / 'System32') + os.pathsep + os.environ['SystemRoot']
    env['PYTHONPATH'] = r'C:\ReviewDesk-No-Python'
    env.pop('PYTHONHOME', None)
    app = INSTALL / 'ReviewDeskReading.exe'
    legacy = Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'ReviewDesk' / 'ReviewDesk.exe'
    legacy_hash = hashlib.sha256(legacy.read_bytes()).hexdigest() if legacy.exists() else None
    installed = False
    report = {'ok': False, 'api_called': False, 'other_physical_computer_tested': False,
              'verified_at': datetime.now(timezone.utc).isoformat(), 'system_only_path': env['PATH']}
    proc = None
    try:
        for version in ('0.4.1', '0.5.0'):
            run(installers[version], '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER',
                '/NOICONS', f'/DIR={INSTALL}', f'/LOG={EVIDENCE / ("v05-upgrade-" + version + ".log")}')
            installed = True
            smoke = EVIDENCE / f'v05-upgrade-{version}-smoke.json'
            run(app, '--no-browser', '--data-dir', str(DATA), '--smoke-test', str(smoke), env=env)
            result = json.loads(smoke.read_text(encoding='utf-8'))
            assert result['ok'] and result['frozen'] and result['version'] == version and not result['api_called']
            report[version] = result
            if version == '0.4.1':
                previous_reviews = rows('reviews.db', 'select id,report_json from reviews')
                previous_manuals = rows('workbench.db', 'select id,markdown from manuals')
                assert previous_reviews and previous_manuals
                assert all(json.loads(value)['schema_version'] == 1 for value in previous_reviews.values())
            else:
                current_reviews = rows('reviews.db', 'select id,report_json from reviews')
                current_manuals = rows('workbench.db', 'select id,markdown from manuals')
                assert all(current_reviews.get(key) == value for key, value in previous_reviews.items())
                assert all(current_manuals.get(key) == value for key, value in previous_manuals.items())
        proc = subprocess.Popen([str(app), '--no-browser', '--data-dir', str(DATA)],
                                env=env, cwd=EVIDENCE, creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(150):
            try:
                info = json.loads((DATA / 'workbench-instance.json').read_text(encoding='utf-8'))
                base = f"http://127.0.0.1:{info['port']}/api/"
                with urllib.request.urlopen(base + 'bootstrap', timeout=2) as response:
                    bootstrap = json.load(response)
                break
            except (OSError, ValueError):
                time.sleep(.2)
        else:
            raise RuntimeError('Upgraded application did not start.')
        assert bootstrap['version'] == '0.5.0'
        for identifier in previous_reviews:
            request = urllib.request.Request(base + 'reviews/' + identifier,
                       headers={'X-ReviewDesk-Token': bootstrap['token']})
            with urllib.request.urlopen(request, timeout=10) as response:
                restored = json.load(response)['report']
            assert restored['schema_version'] == 1
            assert all(not finding['review_dimensions'] for finding in restored['findings'])
        request = urllib.request.Request(base + 'shutdown', data=b'{}',
                  headers={'Content-Type': 'application/json', 'X-ReviewDesk-Token': bootstrap['token']})
        with urllib.request.urlopen(request, timeout=10):
            pass
        proc.wait(timeout=15)
        assert (DATA / 'reviews.db.v1-backup.sqlite').is_file()
        assert list((DATA / 'backups').glob('workbench-before-v5-*.db'))
        report.update(ok=True, old_reviews_preserved=len(previous_reviews), old_manuals_preserved=len(previous_manuals),
                      historical_json_unchanged=True, old_reports_readable=True, migration_backups_created=True,
                      installer_sha256={v: hashlib.sha256(p.read_bytes()).hexdigest() for v, p in installers.items()})
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)
        if installed and (INSTALL / 'unins000.exe').is_file():
            run(INSTALL / 'unins000.exe', '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
        report['application_removed'] = not app.exists()
        report['user_data_preserved'] = (DATA / 'knowledge.db').exists()
        report['legacy_v01_preserved'] = (hashlib.sha256(legacy.read_bytes()).hexdigest() if legacy.exists() else None) == legacy_hash
        (EVIDENCE / 'v05-upgrade-verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    assert report['application_removed'] and report['user_data_preserved'] and report['legacy_v01_preserved']
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
