"""Verify private wheel installation with a self-contained Windows Python runtime."""

import os
import runpy
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from reviewdesk import bundled_environment as bundled
from reviewdesk import module_manager as modules
from reviewdesk.intent_precompile import _program
from reviewdesk.models import SourceFile
from reviewdesk.workbench import Workbench

_OTHER = Path(__file__).resolve().parents[1]
_RUNTIME = Path(os.getenv('REVIEWDESK_TEST_RUNTIME', _OTHER / '运行文件/v092/_internal/python-runtime'))
_PROJECT = 'a' * 32


def _wheel(directory: Path) -> Path:
    wheel = directory / 'offline_probe-1.0-py3-none-any.whl'
    info = 'offline_probe-1.0.dist-info/'
    with zipfile.ZipFile(wheel, 'x') as archive:
        archive.writestr('offline_probe.py', 'ANSWER = 42\n')
        archive.writestr(info + 'WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        archive.writestr(info + 'METADATA', 'Metadata-Version: 2.1\nName: offline-probe\nVersion: 1.0\n')
        archive.writestr(info + 'RECORD', ''.join(name + ',,\n' for name in [*archive.namelist(), info + 'RECORD']))
    return wheel


@unittest.skipUnless(os.name == 'nt', 'Windows CPython only')
class BundledEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.stage = self.root / 'app' / '_internal'
        (self.stage / 'licenses').mkdir(parents=True)
        self.library = self.root / '临时 项目库'
        self.enterContext(patch.object(sys, '_MEIPASS', str(self.stage), create=True))
        self.enterContext(patch.object(sys, 'frozen', True, create=True))

    def test_build_stages_pip_license_notices_and_untouched_wheel(self):
        builder = runpy.run_path(str(_OTHER / 'scripts/build_desktop.py'))
        record = builder['collect_pip'](self.stage)
        self.assertEqual(record['name'], 'pip')
        licenses = [self.stage / 'licenses' / path for path in record['files']]
        self.assertTrue(all(path.stat().st_size for path in licenses))
        self.assertTrue(any('pip-LICENSE' in path.name for path in licenses))
        self.assertTrue(any('requests-LICENSE' in path.name for path in licenses))
        wheel = next((self.stage / 'wheels').glob('*.whl'))
        stock = Path(sys.base_prefix) / 'Lib/ensurepip/_bundled' / wheel.name
        self.assertEqual(wheel.read_bytes(), stock.read_bytes())
        self.assertFalse(bundled.available())
        runtime = self.stage / 'python-runtime'
        runtime.mkdir()
        for name in ('python.exe', 'python314.zip', 'python314.dll'):
            (runtime / name).touch()
        self.assertTrue(bundled.available())
        with patch.object(sys, 'frozen', False):
            self.assertFalse(bundled.available())
            with self.assertRaisesRegex(ValueError, '本机 Python'):
                bundled.create_bundled(self.library, _PROJECT, confirmed=True)
        self.assertFalse(self.library.exists())

    def test_reject_unconfirmed_invalid_install_location_and_existing_target(self):
        with self.assertRaisesRegex(ValueError, '确认'):
            bundled.create_bundled(self.library, _PROJECT, confirmed=False)
        with patch.object(bundled, '_payload', return_value=(self.stage / 'python-runtime', self.stage / 'pip.whl')):
            with self.assertRaises(ValueError):
                bundled.create_bundled(self.library, '../bad', confirmed=True)
            with self.assertRaisesRegex(ValueError, '安装目录'):
                bundled.create_bundled(self.stage, _PROJECT, confirmed=True)
            self.assertFalse(self.library.exists())
            target = modules.project_python(self.library, _PROJECT)
            target.parent.mkdir(parents=True)
            target.write_bytes(b'this is an existing interpreter')
            with self.assertRaisesRegex(ValueError, '已存在'):
                bundled.create_bundled(self.library, _PROJECT, confirmed=True)
            self.assertEqual(target.read_bytes(), b'this is an existing interpreter')

    def test_invalid_payload_does_not_overwrite_or_leave_a_partial_environment(self):
        runtime = self.stage / 'python-runtime'
        runtime.mkdir()
        (runtime / 'python314.zip').write_bytes(b'broken')
        with (patch.object(bundled, '_payload', return_value=(runtime, self.stage / 'pip.whl')),
              self.assertRaisesRegex(ValueError, '损坏')):
            bundled.create_bundled(self.library, _PROJECT, confirmed=True)
        self.assertFalse(modules.project_python(self.library, _PROJECT).parent.parent.exists())
        self.assertEqual((runtime / 'python314.zip').read_bytes(), b'broken')

    @unittest.skipUnless((_RUNTIME / 'python314.zip').is_file(), 'Read-only desktop runtime fixture unavailable')
    def test_isolated_install_then_managed_run_without_a_system_python(self):
        builder = runpy.run_path(str(_OTHER / 'scripts/build_desktop.py'))
        builder['collect_pip'](self.stage)
        pip = next((self.stage / 'wheels').glob('*.whl'))
        original = (_RUNTIME / 'python314._pth').read_bytes()
        self.enterContext(patch.object(bundled, '_payload', return_value=(_RUNTIME, pip)))
        self.enterContext(patch('os.environ', dict(os.environ, PATH=str(Path(os.environ['SystemRoot']) / 'System32'),
                                                   APPDATA=str(self.root), LOCALAPPDATA=str(self.root))))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        work = Workbench(self.library)
        self.addCleanup(work.close)
        source = ('import offline_probe, sys\n'
                  'print(offline_probe.ANSWER, sys.prefix != sys.base_prefix)\n')
        revision = work.knowledge.save_revision('离线验证', [SourceFile('main.py', source)],
                                                _program({'main.py': source}), new_project=True)
        info = bundled.create_bundled(work.directory, revision['project_id'], confirmed=True)
        self.assertTrue(info['virtual'] and info['pip'])
        self.assertEqual(Path(info['python']), modules.project_python(work.directory, revision['project_id']))
        installed = modules.install_package(info['python'], wheel=str(_wheel(self.root)), confirmed=True)
        self.assertIn(['offline-probe', '1.0', 'offline_probe'], installed['packages'])
        manager = work.execution()
        identifier = manager.start(revision['revision_id'], 'main.py', info['python'], timeout_seconds=10)
        deadline = time.monotonic() + 15
        while manager.has_active() and time.monotonic() < deadline:
            time.sleep(.03)
        result = manager.get(identifier)
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(result['stdout'].strip(), '42 True')
        self.assertEqual((_RUNTIME / 'python314._pth').read_bytes(), original)
        self.assertFalse((_RUNTIME / 'Lib' / 'site-packages' / 'offline_probe.py').exists())
