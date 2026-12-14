"""Manage only synthetic workspace data. Never write to the user's Recycle Bin."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewdesk import project_files as files


class ResourceOperationTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = files.root_for(self.base, 'workspace', None)
        self.sources = ('main.py', 'lib/entry.pyw', 'src/config.json/worker.py')

    def manage(self, action, path, target=''):
        return files.manage_path(self.root, action, path, target, sources=self.sources)

    def test_private_directories_restore_across_scans_and_remain_empty(self):
        self.assertEqual({'path': 'lib/数据/2026'}, self.manage('mkdir', 'lib\\数据\\2026'))
        for folder in ('.venv', '.git', 'env', '__pycache__', 'other'):
            (self.root / folder).mkdir()
        (self.root / 'other/pyvenv.cfg').touch()
        folders = []
        self.assertFalse(files.scan_files(self.root, directories=folders))
        self.assertCountEqual(['lib', 'lib/数据', 'lib/数据/2026'], folders)
        self.manage('move_dir', 'lib/数据/2026', '归档/空白')
        self.assertFalse((self.root / 'lib/数据/2026').exists())
        self.assertTrue((self.root / '归档/空白').is_dir())
        self.manage('delete_dir', '归档/空白')
        self.assertFalse((self.root / '归档/空白').exists())
        self.assertTrue((self.root / '归档').is_dir())

    def test_copy_and_move_keep_bytes_and_never_overwrite(self):
        original = self.root / 'data.bin'
        raw = bytes(range(256))
        original.write_bytes(raw)
        copy = 'lib/原始/数据.dat'
        self.assertEqual({'path': copy}, self.manage('copy', original.name, copy))
        self.assertEqual(raw, (self.root / copy).read_bytes())
        self.assertEqual(raw, original.read_bytes())
        original.write_bytes(b'external')
        for action in ('copy', 'move'):
            with self.assertRaises(ValueError):
                self.manage(action, copy, original.name)
            self.assertEqual(b'external', original.read_bytes())
            self.assertEqual(raw, (self.root / copy).read_bytes())
        name = 'archive/原始.dat'
        self.assertEqual({'path': name}, self.manage('move', copy, name))
        self.assertEqual(raw, (self.root / name).read_bytes())
        self.assertFalse((self.root / copy).exists())
        original.write_bytes(b'')
        self.manage('copy', original.name, 'empty.txt')
        self.assertEqual(b'', (self.root / 'empty.txt').read_bytes())

    def test_recycle_failure_never_falls_back_to_delete(self):
        path = self.root / 'report.log'
        path.write_bytes(b'keep')
        with patch.object(files, 'recycle_file', side_effect=OSError) as recycle:
            with self.assertRaises(ValueError):
                self.manage('delete', path.name)
            recycle.assert_called_once_with(path)
        self.assertEqual(b'keep', path.read_bytes())
        destination = self.base / 'mock-trash'
        with patch.object(files, 'recycle_file', side_effect=lambda p: p.rename(destination)):
            self.manage('delete', path.name)
        self.assertEqual(b'keep', destination.read_bytes())
        self.assertFalse(path.exists())

    def test_directory_operations_refuse_nonempty_sources_and_overlapping_targets(self):
        self.manage('mkdir', 'models')
        self.manage('mkdir', 'training')
        for name in ('models', 'models/sub/path', 'training'):
            with self.assertRaises(ValueError):
                self.manage('move_dir', 'models', name)
        self.assertFalse((self.root / 'models/sub').exists())
        (self.root / 'models/.hidden').write_bytes(b'hidden')
        with self.assertRaises(ValueError):
            self.manage('move_dir', 'models', 'new')
        with self.assertRaises(ValueError):
            self.manage('delete_dir', 'models')
        self.assertFalse((self.root / 'new').exists())
        self.assertEqual(b'hidden', (self.root / 'models/.hidden').read_bytes())
        with self.assertRaises(ValueError):
            self.manage('mkdir', 'models')

    def test_late_directory_change_aborts_without_touching_new_files(self):
        self.manage('mkdir', 'running')
        original = files._move_empty

        def pending_write(source, target):
            (source / 'output.csv').write_bytes(b'fresh')
            original(source, target)

        with patch.object(files, '_move_empty', pending_write), self.assertRaises(ValueError):
            self.manage('move_dir', 'running', 'archive')
        self.assertFalse((self.root / 'archive').exists())
        self.assertEqual(b'fresh', (self.root / 'running/output.csv').read_bytes())

    def test_concurrent_destination_claim_does_not_replace_either_file(self):
        (self.root / 'keep.txt').write_bytes(b'original')
        original = files._move_file

        def compete(guard, source, destination):
            destination.write_bytes(b'new')
            original(guard, source, destination)

        with patch.object(files, '_move_file', compete), self.assertRaises(ValueError):
            self.manage('move', 'keep.txt', 'target.txt')
        self.assertEqual(b'original', (self.root / 'keep.txt').read_bytes())
        self.assertEqual(b'new', (self.root / 'target.txt').read_bytes())

    def test_virtual_sources_and_python_files_cannot_be_treated_as_resources(self):
        (self.root / 'report.md').touch()
        (self.root / 'lib').mkdir()
        with self.assertRaises(ValueError):
            self.manage('delete_dir', 'lib')
        for path in ('LIB/entry.PYW', 'main.PY/sub', 'SRC/CONFIG.json', 'lib', 'worker.py', 'LIB/other.csv'):
            with self.assertRaises(ValueError, msg=path):
                self.manage('copy', 'report.md', path)
        for path in ('MAIN.py', 'main.py/docs', 'src/config.json'):
            with self.assertRaises(ValueError, msg=path):
                self.manage('mkdir', path)
        with self.assertRaises(ValueError):
            files.save_file(self.root, 'main.py/one.txt', '', '', sources=self.sources)
        with self.assertRaises(ValueError):
            files.create_binary(self.root, 'main.py/one.png', b'new', sources=self.sources)
        (self.base / 'lib').write_bytes(b'file')
        with self.assertRaises(ValueError):
            files.import_files(self.root, [str(self.base / 'lib')], sources=self.sources)
        self.assertFalse((self.root / 'main.py').exists())
        self.manage('mkdir', 'lib/good')
        self.manage('copy', 'report.md', 'lib/good/doc.md')

    def test_reject_unsafe_names_links_and_custom_environments(self):
        for bad in ('', '..', '../outside', 'x//y', 'logs:/a', 'CON', '.git', '.venv', '.reviewdesk-edit-x',
                    'x/.env', 'x/pyvenv.cfg', 'conda-meta', 'c:\\elsewhere', '\\\\server\\dir', 'x.'):
            with self.assertRaises(ValueError, msg=bad):
                self.manage('mkdir', bad)
        self.assertEqual([], list(self.root.iterdir()))
        folder = self.base / 'outside'
        folder.mkdir()
        link = self.root / 'link'
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(folder), str(link))
        else:
            link.symlink_to(folder, target_is_directory=True)
        (self.root / 'a.txt').write_bytes(b'abc')
        (self.root / 'hard.txt').hardlink_to(self.root / 'a.txt')
        (self.root / 'custom').mkdir()
        (self.root / 'custom/pyvenv.cfg').touch()
        with patch.object(files, 'recycle_file') as recycle:
            for action, path, dest in (('delete_dir', 'link', ''), ('mkdir', 'link/child', ''),
                                       ('move', 'hard.txt', 'b.txt'), ('copy', 'hard.txt', 'b.txt'),
                                       ('delete', 'hard.txt', ''), ('mkdir', 'custom/local', '')):
                with self.assertRaises(ValueError):
                    self.manage(action, path, dest)
            recycle.assert_not_called()
        self.assertFalse(list(folder.iterdir()))
        self.assertEqual(b'abc', (self.root / 'hard.txt').read_bytes())
