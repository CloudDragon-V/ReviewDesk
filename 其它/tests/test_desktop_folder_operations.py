"""Exercise atomic folder moves in isolated test workspaces."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewdesk.folder_operations import submit_folder_move
from reviewdesk.project_files import root_for
from reviewdesk.workbench import Workbench


@unittest.skipUnless(os.name == 'nt', 'Windows file ownership is required')
class FolderOperationsTests(unittest.TestCase):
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
        self.fail('Timed out while moving a folder')

    def linked(self):
        root = self.root / '项目'
        package = root / 'src/toolkit'
        package.mkdir(parents=True)
        (package / '__init__.py').write_bytes(b'')
        (package / 'main.py').write_bytes(b'print(1)\r\n')
        (package / 'data.json').write_bytes(b'[]')
        result = self.finish(self.work.import_folder('project', str(root)))
        return result['revision_id'], root

    def test_linked_sources_and_resources_move_together(self):
        revision, root = self.linked()
        result = self.finish(submit_folder_move(self.work, revision, 'src/toolkit', 'app/组件'))
        self.assertNotEqual(result['revision_id'], revision)
        self.assertEqual(result['path'], 'app/组件')
        self.assertFalse((root / 'src/toolkit').exists())
        self.assertEqual((root / 'app/组件/main.py').read_bytes(), b'print(1)\r\n')
        self.assertEqual((root / 'app/组件/data.json').read_bytes(), b'[]')
        self.assertEqual(self.work.open_editor(result['revision_id'], 'app/组件/main.py')['content'], 'print(1)\r\n')

    def test_virtual_and_mixed_packages_resource_only_rename(self):
        result = self.finish(self.work.import_files('copy', [{'path': 'src/lib/main.py', 'content': 'a=1\n'}]))
        root = root_for(self.work.directory, result['project_id'], None)
        virtual = self.finish(submit_folder_move(self.work, result['revision_id'], 'src/lib', 'tools'))
        self.assertFalse((root / 'tools/main.py').exists())
        (root / 'tools/data').mkdir(parents=True)
        (root / 'tools/data/test.csv').write_bytes(b'123')
        moved = self.finish(submit_folder_move(self.work, virtual['revision_id'], 'tools', 'moved'))
        self.assertEqual(self.work.open_editor(moved['revision_id'], 'moved/main.py')['content'], 'a=1\n')
        data = self.finish(submit_folder_move(self.work, moved['revision_id'], 'moved/data', 'moved/samples'))
        self.assertEqual(data['revision_id'], moved['revision_id'])
        self.assertEqual((root / 'moved/samples/test.csv').read_bytes(), b'123')

    def test_block_unindexed_python_environment_and_conflicts(self):
        revision, root = self.linked()
        with self.assertRaises(ValueError):
            submit_folder_move(self.work, revision, 'src', 'src/app')
        (root / 'occupied').mkdir()
        self.finish(submit_folder_move(self.work, revision, 'src', 'occupied'), success=False)
        for name in ('pyvenv.cfg', 'unknown.py'):
            path = root / 'src/toolkit' / name
            path.write_bytes(b'')
            self.finish(submit_folder_move(self.work, revision, 'src', 'dst'), success=False)
            self.assertFalse((root / 'dst').exists())
            self.assertTrue(path.is_file())
            path.unlink()
        os.link(root / 'src/toolkit/main.py', root / 'duplicate')
        self.finish(submit_folder_move(self.work, revision, 'src', 'dst'), success=False)
        self.assertTrue((root / 'src/toolkit/main.py').exists())

    def test_failed_commit_rolls_back_outer_and_nested_directories(self):
        revision, root = self.linked()
        def fail(*_args, before_commit, **_kwargs):
            before_commit()
            self.assertTrue((root / 'new/package/toolkit/data.json').exists())
            raise RuntimeError('Injected failure')
        with patch.object(self.work.knowledge, 'save_revision', side_effect=fail):
            identifier = submit_folder_move(self.work, revision, 'src', 'new/package')
            self.assertIn('Injected failure', self.finish(identifier, success=False))
        self.assertTrue((root / 'src/toolkit/main.py').exists())
        self.assertFalse((root / 'new').exists())
