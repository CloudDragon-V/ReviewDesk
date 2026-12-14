"""Interpreter discovery never launches candidates. Only explicitly trusted Python is exercised."""

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewdesk_desktop import interpreters as api


@unittest.skipUnless(os.name == 'nt', 'Windows Python environments')
class InterpreterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def candidate(self, name: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'not an executable')
        return path

    def test_discovery_is_passive_unique_and_handles_nested_projects(self):
        active = self.candidate('one/.venv/Scripts/python.exe')
        (active.parents[1] / 'pyvenv.cfg').touch()
        recent = self.candidate('two/python.exe')
        local = self.candidate('.venv/Scripts/python.exe')
        (local.parents[1] / 'pyvenv.cfg').touch()
        nested = self.candidate('three/.venv/Scripts/python.exe')
        conda = self.candidate('anaconda3/envs/data/python.exe')
        (conda.parent / 'conda-meta').mkdir()
        registered = self.candidate('custom/python.exe')
        self.candidate('WindowsApps/python.exe')
        with (patch.object(api, '_registered', return_value=[registered]),
              patch.object(api.Path, 'home', return_value=self.root),
              patch.dict(os.environ, {'PATH': str(self.root / 'WindowsApps')}),
              patch.object(api.modules, '_execute', side_effect=AssertionError),
              patch('subprocess.Popen', side_effect=AssertionError)):
            rows = api.discover(self.root, str(active), [str(recent), str(active), 'missing'])
        paths = [Path(row['path']) for row in rows]
        self.assertEqual([active, recent], paths[:2])
        self.assertEqual(len(paths), len(set(paths)))
        self.assertTrue({local, nested, registered, conda} <= set(paths))
        self.assertNotIn(self.root / 'WindowsApps/python.exe', paths)
        self.assertEqual('虚拟环境', rows[0]['kind'])
        self.assertEqual('Conda', rows[paths.index(conda)]['kind'])

    def test_rejects_aliases_arguments_and_invalid_binary(self):
        fake = self.candidate('bad/python.exe')
        alias = self.candidate('WindowsApps/python.exe')
        with patch.object(api.modules, '_execute', side_effect=AssertionError):
            for path in ('python.exe', str(fake), str(alias), sys.executable + ' -c pass'):
                with self.assertRaises(ValueError):
                    api.probe(path)

    def test_environment_never_overwrites_or_uses_relative_paths(self):
        existing = self.candidate('env/.keep')
        with patch.object(api.modules, '_execute', side_effect=AssertionError):
            for target in ('env', str(existing.parent), str(self.root / '..' / 'outside'), str(self.root / 'CON')):
                with self.assertRaises(ValueError):
                    api.create_venv(sys.executable, target)
        self.assertEqual(b'not an executable', existing.read_bytes())

    def test_timeout_leaves_unrelated_files_intact(self):
        target = self.root / 'empty'
        target.mkdir()

        def fail(exe, operation, args, timeout):
            self.assertEqual(('create', [str(target)], 150), (operation, args, timeout))
            (target / 'user.txt').touch()
            raise ValueError('超时')

        with patch.object(api.modules, '_execute', side_effect=fail), self.assertRaisesRegex(ValueError, '超时'):
            api.create_venv(sys.executable, str(target))
        self.assertTrue((target / 'user.txt').exists())

    def test_create_and_verify_offline_with_trusted_test_python(self):
        target = self.root / '本地 Python' / '.venv'
        created = api.create_venv(sys.executable, str(target))
        self.assertEqual(str(target / 'Scripts/python.exe'), created['path'])
        self.assertEqual(created['path'], created['python'])
        self.assertEqual(struct.calcsize('P') * 8, created['bits'])
        self.assertEqual(sys.version.split()[0], created['version'])
        self.assertTrue(created['pip'] and created['virtual'])
        self.assertEqual('虚拟环境', created['kind'])
        self.assertEqual(created, api.probe(created['path']))
