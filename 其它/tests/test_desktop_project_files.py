"""Offline Windows and portable project-resource tests with synthetic project data."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewdesk import project_files as resources
from reviewdesk.analysis import scan_project


def _link_directory(link: Path, destination: Path) -> None:
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(destination), str(link))
    else:
        link.symlink_to(destination, target_is_directory=True)


class ProjectFilesTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / '项目'
        self.root.mkdir()
        self.data = self.base / 'workspace'

    def test_bound_project_and_private_copies_have_separate_roots(self):
        self.assertEqual(self.root, resources.root_for(self.data, 'p1', str(self.root)))
        self.assertFalse(self.data.exists())
        one = resources.root_for(self.data, 'p1', None)
        two = resources.root_for(self.data, 'p2', None)
        self.assertEqual(self.data / 'project-files' / 'p1', one)
        resources.save_file(one, 'folder\\数据.json', '{"x": 1}', '')
        self.assertEqual(['folder/数据.json'], [f['path'] for f in resources.scan_files(one)])
        self.assertEqual([], resources.scan_files(two))
        self.assertEqual([], resources.scan_files(self.root))
        self.assertEqual([self.data / 'project-files'], list(self.data.iterdir()))
        for invalid in ('..', '../outside', '', 'CON', 'folder/name', 'a:b'):
            with self.assertRaises(ValueError):
                resources.root_for(self.data, invalid, None)
        with self.assertRaises(ValueError):
            resources.root_for(self.data, 'bound', str(self.base / 'missing'))
        self.assertFalse((self.base / 'missing').exists())

    def test_resource_scan_excludes_python_generated_files_and_custom_environments(self):
        text = ['types.pyi', 'book.ipynb', 'pyproject.toml', 'config.json', 'a.yaml', 'a.yml',
                '.env', '.env.example', '.env.production', 'app.ini', 'README.md', 'text.txt',
                'data.csv', 'data.tsv', 'code.sql', 'index.html', 'app.js', 'base.css', 'run.sh',
                'run.bat', 'run.ps1', '.gitignore', 'Dockerfile', 'requirements.txt', 'Pipfile']
        for path in text:
            (self.root / path).write_bytes(b'local-only')
        (self.root / 'main.py').write_bytes(b'print(1)')
        for path in ('window.PYW', 'x.pyc', '.reviewdesk-edit-test', '.git/key', '.venv/dep.json',
                     'venv/unused.csv', 'lib/__pycache__/cache.txt', 'node_modules/js.json',
                     'my-runtime/pyvenv.cfg', 'my-runtime/lib/private.ini', 'dist/something.zip'):
            target = self.root / path
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(b'ignored')
        rows = resources.scan_files(self.root)
        self.assertEqual(sorted(text, key=str.casefold), [f['path'] for f in rows])
        self.assertTrue(all(f == {'path': f['path'], 'size': 10, 'kind': 'text'} for f in rows))
        self.assertEqual('local-only', resources.read_file(self.root, '.env')['content'])
        self.assertEqual(['main.py', 'window.PYW'], [f.path for f in scan_project(self.root).files])
        with patch.object(resources, 'MAX_FILES', 2):
            self.assertEqual(2, len(resources.scan_files(self.root)))
        for path in ('my-runtime/lib/private.ini', '.git/key', 'main.py', 'window.PYW'):
            with self.assertRaises(ValueError):
                resources.file_path(self.root, path)

    def test_edit_digest_and_exact_encoding_and_line_endings(self):
        for i, encoding in enumerate(('utf-8', 'utf-8-sig', 'gbk', 'utf-16-le', 'utf-16-be')):
            name = f'示例{i}.csv'
            target = self.root / name
            prefix = '\ufeff' if encoding.startswith('utf-16') else ''
            raw = (prefix + '日期\r\n第二行\n第三行\r').encode(encoding)
            target.write_bytes(raw)
            doc = resources.read_file(self.root, name)
            self.assertEqual(('日期\n第二行\n第三行\n', '\r\n', encoding),
                             (doc['content'], doc['newline'], doc['encoding']))
            self.assertEqual(hashlib.sha256(raw).hexdigest(), doc['sha256'])
            updated = resources.save_file(self.root, name, '日期\n修改\n第三行\n第四行\n', doc['sha256'])
            self.assertEqual((prefix + '日期\r\n修改\n第三行\r第四行\r\n').encode(encoding), target.read_bytes())
            self.assertEqual(updated, resources.read_file(self.root, name))
            self.assertNotEqual(updated['sha256'], doc['sha256'])
            if encoding == 'gbk':
                with self.assertRaisesRegex(ValueError, '编码'):
                    resources.save_file(self.root, name, '🙂', updated['sha256'])
                self.assertEqual(updated, resources.read_file(self.root, name))

    def test_external_changes_missing_and_duplicate_names_never_overwrite(self):
        doc = resources.save_file(self.root, 'draft.md', 'content', '')
        path = self.root / 'draft.md'
        path.write_bytes(b'changed')
        for stale in ('', doc['sha256'], 'bad-digest'):
            with self.assertRaises(ValueError):
                resources.save_file(self.root, 'draft.md', 'mine', stale)
            self.assertEqual(b'changed', path.read_bytes())
        with self.assertRaises(ValueError):
            resources.save_file(self.root, 'missing.md', 'new', doc['sha256'])
        self.assertFalse((self.root / 'missing.md').exists())
        self.assertEqual([path], list(self.root.iterdir()))

    def test_cross_platform_traversal_reserved_names_and_binary_text_rejected(self):
        for name in ('', '.', '..', '../outside.txt', 'folder\\..\\outside.txt', 'a//b.txt',
                     '/x.txt', '\\\\server\\x.txt', 'C:evil.txt', 'x.txt:stream', 'nul.txt',
                     'aux .txt', 'folder./x.txt', 'folder /x.txt', 'x\x00.txt', 'stage.py',
                     'x.PyW', '.venv/unsafe.toml', 'a.bin', 'b.jpg', '.git/HEAD'):
            with self.assertRaises(ValueError, msg=name):
                resources.save_file(self.root, name, 'bad', '')
        self.assertEqual([], list(self.root.iterdir()))
        (self.root / 'invalid.txt').write_bytes(b'\0binary')
        with self.assertRaises(ValueError):
            resources.read_file(self.root, 'invalid.txt')
        with patch.object(resources, 'MAX_TEXT_BYTES', 3), self.assertRaises(ValueError):
            resources.read_file(self.root, 'invalid.txt')

    def test_junctions_and_file_aliases_cannot_escape_or_edit_source(self):
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'external.txt').write_bytes(b'unchanged')
        _link_directory(self.root / 'link', outside)
        self.data.mkdir()
        _link_directory(self.data / 'project-files', outside)
        with self.assertRaises(ValueError):
            resources.root_for(self.data, 'project', None)
        with self.assertRaises(ValueError):
            resources.root_for(self.data, 'project', str(self.root / 'link'))
        with self.assertRaises(ValueError):
            resources.read_file(self.root, 'link/external.txt')
        with self.assertRaises(ValueError):
            resources.save_file(self.root, 'link/evil.txt', 'wrong', '')
        with self.assertRaises(ValueError):
            resources.import_files(self.root, [str(self.root / 'link' / 'external.txt')])
        source = self.root / 'main.py'
        source.write_bytes(b'print(2)')
        (self.root / 'alias.txt').hardlink_to(source)
        with self.assertRaises(ValueError):
            resources.read_file(self.root, 'alias.txt')
        self.assertEqual([], resources.scan_files(self.root))
        self.assertEqual([outside / 'external.txt'], list(outside.iterdir()))
        self.assertEqual(b'unchanged', (outside / 'external.txt').read_bytes())
        self.assertEqual(b'print(2)', source.read_bytes())

    def test_batch_import_preflights_and_preserves_original_bytes(self):
        values = {'logo.PNG': b'\x89PNG\x00', 'data.sqlite3': b'SQLite format 3\0',
                  'data.csv': '原始内容\r\n'.encode('gbk'), 'weights.bin': bytes(range(256))}
        files = [str(self.base / name) for name in values]
        for name, raw in values.items():
            (self.base / name).write_bytes(raw)
        py = self.base / 'entry.py'
        py.write_bytes(b'print(123)')
        for invalid in ([*files, str(py)], [*files, files[0]], ['relative-path.txt']):
            with self.assertRaises(ValueError):
                resources.import_files(self.root, invalid)
        with patch.object(resources, 'MAX_TOTAL_BYTES', 40), self.assertRaises(ValueError):
            resources.import_files(self.root, files)
        self.assertEqual([], list(self.root.iterdir()))
        self.assertEqual(list(values), resources.import_files(self.root, files))
        for name, raw in values.items():
            self.assertEqual(raw, (self.base / name).read_bytes())
            self.assertEqual(raw, resources.file_path(self.root, name).read_bytes())
        self.assertEqual({'logo.PNG': 'image', 'data.sqlite3': 'binary', 'data.csv': 'text',
                          'weights.bin': 'binary'}, {f['path']: f['kind'] for f in resources.scan_files(self.root)})
        with self.assertRaises(ValueError):
            resources.read_file(self.root, 'weights.bin')
        (self.base / 'logo.PNG').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            resources.import_files(self.root, files)
        self.assertEqual(values['logo.PNG'], (self.root / 'logo.PNG').read_bytes())

    @unittest.skipUnless(os.name == 'nt', 'Windows file handle ownership')
    def test_late_destination_claim_wins_and_earlier_copies_roll_back(self):
        paths = [self.base / 'first.md', self.base / 'last.md']
        for source in paths:
            source.write_bytes(b'original')
        publish = resources.SourceWriteGuard.publish

        def competing_publish(guard, target, data):
            if target.name == 'last.md':
                target.write_bytes(b'external')
            return publish(guard, target, data)

        with (
            patch.object(resources.SourceWriteGuard, 'publish', competing_publish),
            self.assertRaises(ValueError),
        ):
            resources.import_files(self.root, list(map(str, paths)))
        self.assertEqual([self.root / 'last.md'], list(self.root.iterdir()))
        self.assertEqual(b'external', (self.root / 'last.md').read_bytes())
        self.assertTrue(all(p.read_bytes() == b'original' for p in paths))

