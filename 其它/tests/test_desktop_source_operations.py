"""Exercise native file actions using an isolated workspace and a temporary linked project."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewdesk.project_files import root_for
from reviewdesk.workbench import Workbench


class SourceOperationsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = Workbench(self.root / 'workspace')
        self.addCleanup(self.work.close)

    def finish(self, identifier, *, success=True):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            job = self.work.store.get_job(identifier)
            if job['status'] in ('failed', 'succeeded'):
                self.assertEqual(job['status'], 'succeeded' if success else 'failed', job)
                return job.get('result') if success else job['error']
            time.sleep(.015)
        self.fail('Timed out waiting for a project operation')

    def project(self, linked=False):
        if linked:
            root = self.root / '本机项目'
            root.mkdir()
            (root / 'main.py').write_bytes('# coding: gbk\r\ns = "中文"\r\n'.encode('gbk'))
            key = self.work.import_folder('project', str(root))
        else:
            key = self.work.import_files('copy', [{'path': 'main.py', 'content': 'print(12)\n'}], new_project=True)
        result = self.finish(key)
        self.project_id = result['project_id']
        if not linked:
            root = root_for(self.work.directory, self.project_id, None)
        return result['revision_id'], root

    def change(self, revision, *args, **kwargs):
        identifier = self.work.manage_source(revision, *args, **kwargs)
        return self.finish(identifier)['revision_id']

    def files(self, revision):
        return {row['path']: row['content'] for row in self.work.get_revision(revision)['sources']}

    def test_copy_snapshot_operations_and_private_resource_directory(self):
        original, root = self.project()
        (root / '包').mkdir()
        py = '包/sub/__init__.py'
        created = self.change(original, 'create', py, content='# Python 包\n')
        copied = self.change(created, 'copy', py, '包/副本.py')
        moved = self.change(copied, 'move', '包/副本.py', 'example.pyw')
        self.assertEqual(self.files(original), {'main.py': 'print(12)\n'})
        self.assertIn('包/副本.py', self.files(copied))
        self.assertEqual(self.files(moved), {'main.py': 'print(12)\n', py: '# Python 包\n',
                                             'example.pyw': '# Python 包\n'})
        self.assertTrue((root / '包/sub').is_dir())
        self.assertFalse((root / py).exists())
        self.assertFalse((root / 'example.pyw').exists())
        self.finish(self.work.manage_source(original, 'create', 'late.py'), success=False)
        self.assertEqual(self.work.knowledge.get_project(self.project_id)['latest_revision_id'], moved)

    @unittest.skipUnless(os.name == 'nt', 'Windows file ownership is required')
    def test_linked_nested_create_copy_and_move_keep_original_bytes(self):
        original, root = self.project(linked=True)
        original_bytes = (root / 'main.py').read_bytes()
        created = self.change(original, 'create', 'src/包/__init__.py', content='# 测试\n')
        self.assertEqual((root / 'src/包/__init__.py').read_bytes(), '# 测试\n'.encode())
        copied = self.change(created, 'copy', 'main.py', 'src/包/备份.py')
        moved = self.change(copied, 'move', 'src/包/备份.py', 'scripts/运行.pyw')
        self.assertEqual((root / 'main.py').read_bytes(), original_bytes)
        self.assertFalse((root / 'src/包/备份.py').exists())
        self.assertEqual((root / 'scripts/运行.pyw').read_bytes(), original_bytes)
        self.assertEqual(self.work.open_editor(moved, 'scripts/运行.pyw')['content'], original_bytes.decode('gbk'))

    def test_paths_web_contract_and_workspace_conflicts(self):
        revision, root = self.project()
        for path in ('../escape.py', 'C:/escape.py', '.venv/code.py', 'x/CON.py', 'abc/readme.md', 'lib/.git/job.py'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.work.manage_source(revision, 'create', path)
        with self.assertRaises(ValueError):
            self.work.append_files(revision, [{'path': 'pkg/root.py', 'content_base64': ''}])
        (root / 'env2').mkdir()
        (root / 'env2/pyvenv.cfg').touch()
        (root / 'data.txt').write_bytes(b'data')
        (root / 'z.py').write_bytes(b'untouched')
        for path in ('MAIN.PY', 'main.py/sub.py', 'env2/lib/file.py', 'data.txt/one.py', 'z.py'):
            with self.subTest(path=path):
                self.finish(self.work.manage_source(revision, 'create', path), success=False)
        self.assertFalse((root / 'env2/lib').exists())
        self.assertEqual((root / 'data.txt').read_bytes(), b'data')
        self.assertEqual((root / 'z.py').read_bytes(), b'untouched')

    @unittest.skipUnless(os.name == 'nt', 'Windows file ownership is required')
    def test_commit_failure_restores_original_name_and_removes_only_new_empty_parents(self):
        revision, root = self.project(linked=True)
        source = root / 'main.py'
        before = source.read_bytes()
        def fail(*_args, before_commit, **_kwargs):
            before_commit()
            self.assertTrue((root / 'new/sub/a.py').exists())
            raise RuntimeError('Injected commit failure')
        with patch.object(self.work.knowledge, 'save_revision', side_effect=fail):
            for args in (('create', 'new/sub/a.py'), ('copy', 'main.py', 'new/sub/a.py'),
                         ('move', 'main.py', 'new/sub/a.py')):
                with self.subTest(action=args[0]):
                    error = self.finish(self.work.manage_source(revision, *args), success=False)
                    self.assertIn('Injected commit failure', error)
                    self.assertEqual(source.read_bytes(), before)
                    self.assertFalse((root / 'new').exists())

    def test_external_edit_after_planning_preserves_source(self):
        revision, root = self.project(linked=True)
        source = root / 'main.py'
        save = self.work.knowledge.save_revision
        def race(*args, **kwargs):
            source.write_bytes(b'other = 1\n')
            return save(*args, **kwargs)
        with patch.object(self.work.knowledge, 'save_revision', side_effect=race):
            self.finish(self.work.manage_source(revision, 'move', 'main.py', 'renamed.py'), success=False)
        self.assertEqual(source.read_bytes(), b'other = 1\n')
        self.assertFalse((root / 'renamed.py').exists())
        self.assertEqual(self.work.knowledge.get_project(self.project_id)['latest_revision_id'], revision)
