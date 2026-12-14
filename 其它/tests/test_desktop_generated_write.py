"""Exercise offline generation, approval, SQLite and local data publication as one workflow."""

import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewdesk import generation_workflow as generation
from reviewdesk import project_files
from reviewdesk.providers import usage_for_model
from reviewdesk.workbench import Workbench

ORIGINAL = 'ITEMS = [{"name": "茶"}]\n## 把商品保存到 data/items.json，使用加载器读取 ##\n'
DATA = '[{"name":"茶","available":true}]\n'
LOADER = ('import json\nfrom pathlib import Path\n\n'
          'def read_items():\n    path = Path(__file__).parent / "data" / "items.json"\n'
          '    return json.loads(path.read_text(encoding="utf-8"))\n')
RESPONSE = {'summary': '将商品数据保存在 JSON 中。', 'edits': [
    {'action': 'replace', 'path': 'items.py', 'old': ORIGINAL,
     'new': 'from item_loader import read_items\nITEMS = read_items()\n', 'reason': '保留导入接口。'},
    {'action': 'create', 'path': 'data/items.json', 'old': '', 'new': DATA, 'reason': '保存商品数据。'},
    {'action': 'create', 'path': 'item_loader.py', 'old': '', 'new': LOADER, 'reason': '加载 JSON。'},
]}


class GeneratedWriteTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        transport = self.enterContext(patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('offline')))
        self.addCleanup(transport.assert_not_called)
        self.work = Workbench(self.base / 'library')
        self.addCleanup(self.work.close)
        self.work.set_key('offline-generated-write-test', False)

    def wait(self, identifier, expected='succeeded'):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            job = self.work.store.get_job(identifier)
            if job['status'] not in ('queued', 'running'):
                self.assertEqual(expected, job['status'], job.get('error'))
                return job
            time.sleep(.01)
        self.fail('Timed out waiting for the offline generation job')

    def prepare(self, *, linked):
        files = {'items.py': ORIGINAL, 'main.py': 'from items import ITEMS\nprint(ITEMS[0]["name"])\n'}
        if linked:
            folder = self.base / 'source'
            folder.mkdir()
            for name, content in files.items():
                (folder / name).write_text(content, encoding='utf-8', newline='')
            job = self.work.import_folder('关联目录', str(folder))
        else:
            job = self.work.import_files('工作台副本', [{'path': k, 'content': v} for k, v in files.items()],
                                         new_project=True)
        original = self.wait(job)['result']
        self.revision = original['revision_id']
        self.project = original['project_id']
        self.root = project_files.root_for(self.work.directory, self.project, str(self.base / 'source') if linked else None)
        self.target = self.root / 'data/items.json'
        preview = generation.preview_generation(self.work, revision_id=self.revision, active_path='items.py',
                                                desktop_resources=True, uncapped=True)
        with patch.object(generation.DeepSeekClient, 'complete',
                          return_value=(RESPONSE, usage_for_model('deepseek-flash', note='offline mock'))):
            proposal = self.wait(generation.start_generation(self.work, preview['preview_id']))['result']
        self.proposal = proposal['proposal_id']
        resource = next(item for item in proposal['edits'] if item['path'] == 'data/items.json')
        self.assertEqual(DATA, resource['after'])
        self.assertFalse(self.target.exists())

    def apply(self, expected='succeeded'):
        return self.wait(generation.apply_generation(self.work, self.proposal, self.revision), expected)

    def assert_publication(self, linked):
        self.prepare(linked=linked)
        result = self.apply()['result']
        self.assertEqual('file' if linked else 'workspace', result['save_target'])
        self.assertEqual(['data/items.json'], result['resource_paths'])
        self.assertEqual({'item_loader.py', 'data/items.json'}, set(result['created_paths']))
        self.assertEqual({'items.py', *result['created_paths']}, set(result['changed_paths']))
        revision = self.work.get_revision(result['revision_id'])
        self.assertEqual({'items.py', 'item_loader.py', 'main.py'}, {s['path'] for s in revision['sources']})
        self.assertEqual(result['resource_paths'], revision['program']['generation']['resource_paths'])
        self.assertNotIn(DATA, str(revision['program']))
        self.assertEqual(linked, (self.root / 'item_loader.py').exists())
        self.assertEqual(DATA.encode(), self.target.read_bytes())
        execution = self.work.execution()
        run = execution.start(result['revision_id'], 'main.py', desktop=True)
        deadline = time.monotonic() + 15
        while (record := execution.get(run))['status'] == 'running' and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual('succeeded', record['status'], record['stderr'])
        self.assertEqual('茶', record['stdout'].strip())
        self.assertEqual(DATA.encode(), self.target.read_bytes())
        self.assertEqual(linked, (self.root / 'items.py').exists())

    def test_linked_project_reads_new_data_at_runtime(self):
        self.assert_publication(True)

    def test_workspace_keeps_only_data_on_disk_after_execution(self):
        self.assert_publication(False)

    def add_binary(self, payload):
        # Simulate the renderer's cache, with non-text bytes that cannot round-trip via UTF-8.
        path = 'data/items.xlsx'
        cached = self.work.previews[self.proposal]
        cached['proposal']['edits'].append({'action': 'create', 'path': path, 'before': '', 'after': DATA})
        if payload is not None:
            cached['binary_files'] = {path: payload}
        return self.root / path

    def test_approved_binary_is_published_verbatim_alongside_text(self):
        self.prepare(linked=False)
        payload = b'PK\x03\x04\x00\xff\x01'
        book = self.add_binary(payload)
        result = self.apply()['result']
        self.assertIn('data/items.xlsx', result['resource_paths'])
        self.assertEqual(payload, book.read_bytes())
        self.assertEqual(DATA.encode(), self.target.read_bytes())

    def test_missing_binary_cache_never_publishes_json_with_binary_extension(self):
        self.prepare(linked=True)
        book = self.add_binary(None)
        self.apply('failed')
        self.assert_unchanged()
        self.assertFalse(book.exists())
        self.assertFalse(self.target.exists())

    def test_binary_and_text_additions_roll_back_on_later_source_write_failure(self):
        self.prepare(linked=True)
        book = self.add_binary(b'PK\x03\x04\x00\xff\x01')
        observed = []

        def fail(*_):
            observed.append((book.exists(), self.target.exists()))
            raise OSError('simulated source write failure')

        with patch.object(generation, '_replace_file', side_effect=fail):
            self.apply('failed')
        self.assertEqual([(True, True)], observed)
        self.assert_unchanged()
        self.assertFalse(book.parent.exists())

    def assert_unchanged(self):
        self.assertEqual(self.revision, self.work.knowledge.get_project(self.project)['latest_revision_id'])
        self.assertFalse((self.root / 'item_loader.py').exists())
        if (self.root / 'items.py').exists():
            self.assertEqual(ORIGINAL.encode(), (self.root / 'items.py').read_bytes())

    def test_same_name_created_after_preview_is_not_replaced(self):
        self.prepare(linked=True)
        self.target.parent.mkdir()
        self.target.write_bytes(b'external')
        self.apply('failed')
        self.assert_unchanged()
        self.assertEqual(b'external', self.target.read_bytes())

    def test_destination_taken_during_publication_is_preserved_on_rollback(self):
        self.prepare(linked=True)
        publish = generation._publish_new_file

        def competing_writer(path, data):
            if path == self.target:
                path.write_bytes(b'external')
            return publish(path, data)

        with patch.object(generation, '_publish_new_file', side_effect=competing_writer):
            self.apply('failed')
        self.assert_unchanged()
        self.assertEqual(b'external', self.target.read_bytes())

    def test_resource_parent_becomes_an_environment_after_preview(self):
        self.prepare(linked=False)
        self.target.parent.mkdir()
        marker = self.target.parent / 'pyvenv.cfg'
        marker.write_bytes(b'external')
        self.apply('failed')
        self.assert_unchanged()
        self.assertFalse(self.target.exists())
        self.assertEqual(b'external', marker.read_bytes())

    def test_resource_directory_junction_never_writes_outside_project(self):
        self.prepare(linked=False)
        outside = self.base / 'elsewhere'
        outside.mkdir()
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(outside), str(self.target.parent))
        else:
            self.target.parent.symlink_to(outside, target_is_directory=True)
        self.apply('failed')
        self.assert_unchanged()
        self.assertEqual([], list(outside.iterdir()))

    def test_workspace_forbids_non_desktop_or_replacement_resource_proposals(self):
        self.prepare(linked=False)
        cached = self.work.previews[self.proposal]
        cached['frozen']['desktop_resources'] = False
        self.apply('failed')
        self.assert_unchanged()
        self.assertFalse(self.target.exists())
        cached['frozen']['desktop_resources'] = True
        data = next(edit for edit in cached['proposal']['edits'] if edit['path'] == 'data/items.json')
        data['action'] = 'replace'
        self.proposal = self.work._register_preview('generation_proposal', frozen=cached['frozen'],
                                                     proposal=cached['proposal'], audit=cached['audit'])
        self.apply('failed')
        self.assert_unchanged()
        self.assertFalse(self.target.exists())

    def assert_commit_rollback(self, linked):
        self.prepare(linked=linked)
        observed = []
        target = self.target
        original = sqlite3.connect

        class FailingConnection(sqlite3.Connection):
            def commit(db):
                if db.in_transaction and db.total_changes:
                    observed.append(target.is_file())
                    raise sqlite3.OperationalError('injected knowledge database commit failure')
                return super().commit()

        def connect(path, *args, **kwargs):
            if Path(path).resolve() == self.work.knowledge.path.resolve():
                kwargs['factory'] = FailingConnection
            return original(path, *args, **kwargs)

        with patch.object(sqlite3, 'connect', side_effect=connect):
            self.apply('failed')
        self.assertEqual([True], observed)
        self.assert_unchanged()
        self.assertFalse(self.target.parent.exists())
        self.assertFalse(list(self.root.glob('.reviewdesk-*')))

    def test_commit_failure_restores_linked_sources_and_removes_created_files(self):
        self.assert_commit_rollback(True)

    def test_commit_failure_removes_workspace_data_and_new_parent_directories(self):
        self.assert_commit_rollback(False)
