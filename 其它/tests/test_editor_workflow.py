"""Editor HTTP saves against real files, revisions, encoding and format tooling."""

import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reviewdesk import editor_workflow, source_write_guard
from reviewdesk.web_api import create_app


class EditorWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        frontend = self.root / 'web'
        frontend.mkdir()
        (frontend / 'index.html').write_text('<html>Editor test</html>', encoding='utf-8')
        self.key_patch = patch('reviewdesk.storage.CredentialStore.get_key', return_value='')
        self.key_patch.start()
        self.app = create_app(self.root / 'data', frontend)
        self.client = TestClient(self.app, base_url='http://127.0.0.1')
        self.client.__enter__()
        self.workspace = self.app.state.workspace
        self.headers = {'X-ReviewDesk-Token': self.client.get('/api/bootstrap').json()['token']}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.key_patch.stop()
        self.temp.cleanup()

    def post(self, path, payload):
        return self.client.post('/api' + path, json=payload, headers=self.headers)

    def finish(self, response, status='succeeded'):
        self.assertEqual(response.status_code, 200, response.text)
        identifier = response.json()['job_id']
        for _ in range(1000):
            job = self.workspace.store.get_job(identifier)
            if job['status'] not in {'queued', 'running'}:
                self.assertEqual(job['status'], status, job)
                return job
            time.sleep(.01)
        self.fail('Editor job timed out')

    def uploaded(self, content='x = 1\n'):
        return self.finish(self.post('/import', {'project_name': 'Editor test', 'new_project': True,
            'files': [{'path': 'app.py', 'content': content}, {'path': 'helper.py', 'content': 'value = 3\n'}]}))['result']

    def local(self, raw=b'x = 1\n', name='project'):
        folder = self.root / name
        folder.mkdir()
        path = folder / 'app.py'
        path.write_bytes(raw)
        result = self.finish(self.post('/import-folder', {'project_name': name, 'path': str(folder)}))['result']
        return path, result

    def opened(self, result):
        response = self.post('/editor/open', {'revision_id': result['revision_id'], 'path': 'app.py'})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def save(self, opened, content, status='succeeded'):
        payload = {key: opened[key] for key in ('revision_id', 'path', 'expected_sha256', 'disk_sha256')}
        return self.finish(self.post('/editor/save', dict(payload, content=content)), status)

    def add(self, revision, *files):
        return self.post('/revisions/' + revision['revision_id'] + '/files', {'files': [
            {'path': path, 'content_base64': base64.b64encode(raw).decode('ascii')} for path, raw in files]})

    def remove(self, revision, path):
        return self.post('/revisions/' + revision['revision_id'] + '/files/delete', {'path': path})

    def test_remove_uploaded_keeps_history_and_empty_project_can_be_reused(self):
        original = self.uploaded()
        removed = self.finish(self.remove(original, 'app.py'))['result']
        self.assertEqual((removed['removed_paths'], removed['save_target']), (['app.py'], 'workspace'))
        self.assertEqual([s['path'] for s in self.workspace.get_revision(removed['revision_id'])['sources']],
                         ['helper.py'])
        self.assertEqual(len(self.workspace.get_revision(original['revision_id'])['sources']), 2)
        self.assertEqual(self.remove(original, 'helper.py').status_code, 400)
        self.assertEqual(self.remove(removed, '../helper.py').status_code, 400)
        empty = self.finish(self.remove(removed, 'helper.py'))['result']
        self.assertEqual(self.workspace.get_revision(empty['revision_id'])['sources'], [])
        refreshed = self.finish(self.post('/projects/' + empty['project_id'] + '/refresh', {}))['result']
        self.assertEqual(refreshed['revision_id'], empty['revision_id'])
        added = self.finish(self.add(empty, ('helper.py', b'new = True\n')))['result']
        self.assertEqual(added['project_id'], original['project_id'])

    def test_remove_local_nested_file_recycles_only_that_file_and_retains_project(self):
        main, initial = self.local()
        nested = main.parent / 'src'
        nested.mkdir()
        target = nested / 'app.py'
        target.write_bytes('# coding: gbk\r\nvalue = "中文"'.encode('gbk'))
        original = self.finish(self.post('/projects/' + initial['project_id'] + '/refresh', {}))['result']
        recycled = self.root / 'mock-recycle'
        with patch('reviewdesk.editor_workflow.recycle_file', side_effect=lambda path: path.rename(recycled)) as trash:
            removed = self.finish(self.remove(original, 'src/app.py'))['result']
        trash.assert_called_once_with(target)
        self.assertEqual((removed['removed_paths'], removed['save_target']), (['src/app.py'], 'file'))
        self.assertTrue(recycled.exists())
        self.assertFalse(target.exists())
        self.assertTrue(main.is_file())
        self.assertEqual(self.workspace.get_revision(removed['revision_id'])['source_path'], str(main.parent))
        self.assertEqual(len(self.workspace.get_revision(original['revision_id'])['sources']), 2)
        with patch('reviewdesk.editor_workflow.recycle_file', side_effect=lambda path: path.rename(self.root / 'last')):
            empty = self.finish(self.remove(removed, 'app.py'))['result']
        refreshed = self.finish(self.post('/projects/' + empty['project_id'] + '/refresh', {}))['result']
        self.assertEqual(refreshed['revision_id'], empty['revision_id'])
        self.finish(self.add(empty, ('fresh.py', b'')))
        self.assertTrue((main.parent / 'fresh.py').is_file())

    def test_remove_rechecks_disk_changes_after_submission(self):
        path, original = self.local(b'api_key = "first-fixture-value"\n')
        gate = threading.Event()
        self.workspace.submit('test', lambda job: gate.wait(5) and {})
        with patch('reviewdesk.editor_workflow.recycle_file') as trash:
            try:
                response = self.remove(original, 'app.py')
                path.write_bytes(b'api_key = "changed-fixture-value"\n')
            finally:
                gate.set()
            self.assertIn('外部修改', self.finish(response, 'failed')['error'])
            path.write_bytes(b'changed = True\n')
            self.assertEqual(self.remove(original, 'app.py').status_code, 400)
            trash.assert_not_called()
        self.assertEqual(path.read_bytes(), b'changed = True\n')

    def test_recycle_failure_preserves_raw_file_and_latest_revision(self):
        raw = '# coding: gbk\r\napi_key = "fixture-中文-value"\r\n'.encode('gbk')
        target, original = self.local(raw)
        retained = self.root / 'mock-recycle'

        def interrupted(path):
            path.rename(retained)
            raise OSError('回收失败')

        with patch('reviewdesk.editor_workflow.recycle_file', side_effect=interrupted):
            self.finish(self.remove(original, 'app.py'), 'failed')
        self.assertEqual(target.read_bytes(), raw)
        self.assertEqual(retained.read_bytes(), raw)
        self.assertEqual(self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'],
                         original['revision_id'])
        with patch.object(self.workspace.knowledge, 'save_revision', side_effect=ValueError('index failure')), \
             patch('reviewdesk.editor_workflow.recycle_file') as trash:
            self.finish(self.remove(original, 'app.py'), 'failed')
            trash.assert_not_called()

    def test_failed_delete_commit_restores_only_an_unoccupied_path(self):
        connect = self.workspace.knowledge._connection

        @contextmanager
        def fail_commit(*args, **kwargs):
            with connect(*args, **kwargs) as connection:
                yield connection
                if kwargs.get('write'):
                    raise OSError('数据库提交失败')

        for externally_replaced in (False, True):
            with self.subTest(externally_replaced=externally_replaced):
                target, original = self.local(name=f'commit-{externally_replaced}')
                recycled = self.root / f'bin-{externally_replaced}'

                def recycle(path):
                    path.rename(recycled)
                    if externally_replaced:
                        path.write_bytes(b'new external file')

                with patch.object(self.workspace.knowledge, '_connection', side_effect=fail_commit), \
                     patch('reviewdesk.editor_workflow.recycle_file', side_effect=recycle):
                    self.finish(self.remove(original, 'app.py'), 'failed')
                self.assertEqual(recycled.read_bytes(), b'x = 1\n')
                self.assertEqual(target.read_bytes(), b'new external file' if externally_replaced else b'x = 1\n')
                self.assertEqual(self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'],
                                 original['revision_id'])

    def test_append_upload_and_empty_file_preserves_project_history_and_editor(self):
        original = self.uploaded()
        additions = [('extra.py', b'def appended():\n    return 2\n'), ('empty.py', b'')]
        result = self.finish(self.add(original, *additions))['result']
        self.assertEqual(result['added_paths'], ['extra.py', 'empty.py'])
        self.assertEqual((result['project_id'], result['path'], result['save_target']),
                         (original['project_id'], 'extra.py', 'workspace'))
        self.assertEqual(len(self.workspace.get_revision(original['revision_id'])['sources']), 2)
        latest = self.workspace.get_revision(result['revision_id'])
        self.assertEqual([item['path'] for item in latest['sources']], ['app.py', 'empty.py', 'extra.py', 'helper.py'])
        self.assertTrue(any(s['name'] == 'appended' for s in latest['program']['symbols']))
        opened = self.post('/editor/open', {'revision_id': result['revision_id'], 'path': 'empty.py'}).json()
        self.assertEqual(opened['content'], '')
        self.save(opened, 'new_name = 42\n')
        self.assertIn('历史版本', self.finish(self.add(original, ('stale.py', b'')), 'failed')['error'])

    def test_append_local_preserves_raw_bytes_rejects_existing_and_rolls_back(self):
        path, original = self.local()
        samples = [('utf8bom.py', '# 中文\r\n'.encode('utf-8-sig')),
                   ('legacy.py', '# coding: gbk\r\nname = "中文"\r\n'.encode('gbk'))]
        result = self.finish(self.add(original, *samples))['result']
        self.assertEqual(result['save_target'], 'file')
        for name, raw in samples:
            self.assertEqual((path.parent / name).read_bytes(), raw)
            opened = self.post('/editor/open', {'revision_id': result['revision_id'], 'path': name})
            self.assertEqual(opened.status_code, 200, opened.text)
            self.assertIn('中文', opened.json()['content'])
        self.assertEqual(self.workspace.get_revision(result['revision_id'])['source_path'], str(path.parent))
        conflict = path.parent / 'external.py'
        conflict.write_bytes(b'external = True\n')
        self.finish(self.add(result, ('created_first.py', b''), (conflict.name, b'')), 'failed')
        self.assertEqual(conflict.read_bytes(), b'external = True\n')
        self.assertFalse((path.parent / 'created_first.py').exists())
        with patch.object(self.workspace.knowledge, 'save_revision', side_effect=ValueError('index unavailable')):
            self.finish(self.add(result, ('rollback.py', b'a = 1\n')), 'failed')
        self.assertFalse((path.parent / 'rollback.py').exists())
        self.assertEqual(self.workspace.knowledge.get_project(result['project_id'])['latest_revision_id'], result['revision_id'])

    def test_append_rejects_invalid_names_duplicate_collision_and_limits(self):
        original = self.uploaded()
        for name in ('CON.py', 'NUL.py', '../outside.py', 'dir/file.py', 'data.json', 'secret_token.py'):
            with self.subTest(name=name):
                self.assertEqual(self.add(original, (name, b'')).status_code, 400)
        self.assertEqual(self.add(original, ('b.py', b''), ('B.py', b'')).status_code, 400)
        self.assertEqual(self.add(original, ('bin.py', b'\x00')).status_code, 400)
        self.assertIn('已有', self.finish(self.add(original, ('APP.py', b'')), 'failed')['error'])
        with patch('reviewdesk.editor_workflow.MAX_FILES', 2):
            self.assertIn('最多', self.finish(self.add(original, ('more.py', b'')), 'failed')['error'])
        with patch('reviewdesk.editor_workflow.MAX_TOTAL_BYTES', 2):
            self.assertIn('8 MiB', self.finish(self.add(original, ('more.py', b'')), 'failed')['error'])

    def test_append_rejects_stale_local_sources_without_reloading_each_file(self):
        main, initial = self.local()
        original = self.finish(self.add(initial, ('second.py', b'y = 1\n')))['result']
        second = main.parent / 'second.py'
        second.write_bytes(b'y = 3\n')
        with patch.object(self.workspace, 'get_revision', wraps=self.workspace.get_revision) as read:
            failed = self.finish(self.add(original, ('helper.py', b'z = 2\n')), 'failed')
        read.assert_called_once_with(original['revision_id'])
        self.assertIn('重新扫描', failed['error'])
        self.assertFalse((main.parent / 'helper.py').exists())
        self.assertEqual(second.read_bytes(), b'y = 3\n')
        self.assertEqual(self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'],
                         original['revision_id'])

    def test_competing_additions_use_latest_revision_as_their_base(self):
        path, original = self.local()
        first = self.add(original, ('first.py', b''))
        second = self.add(original, ('second.py', b''))
        winner = self.finish(first)['result']
        self.assertIn('历史版本', self.finish(second, 'failed')['error'])
        self.assertTrue((path.parent / 'first.py').is_file())
        self.assertFalse((path.parent / 'second.py').exists())
        self.assertEqual(self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'], winner['revision_id'])

    def test_append_conflicting_publish_keeps_external_edit(self):
        from reviewdesk.models import SourceFile
        path, original = self.local()
        save_revision = self.workspace.knowledge.save_revision
        before = self.workspace.get_revision(original['revision_id'])
        original_sources = [SourceFile(item['path'], item['content'], item['sha256']) for item in before['sources']]

        def competing_write(*args, **kwargs):
            save_revision(before['project_name'], original_sources, before['program'],
                          project_id=before['project_id'], force_new=True)
            (path.parent / 'externally_changed.py').write_bytes(b'changed in another program')
            return save_revision(*args, **kwargs)

        with patch.object(self.workspace.knowledge, 'save_revision', side_effect=competing_write):
            job = self.finish(self.add(original, ('rollback.py', b''), ('externally_changed.py', b'')), 'failed')
        self.assertIn('版本已变化', job['error'])
        self.assertFalse((path.parent / 'rollback.py').exists())
        self.assertEqual((path.parent / 'externally_changed.py').read_bytes(), b'changed in another program')

    def test_uploaded_save_keeps_old_snapshot_and_other_files(self):
        original = self.uploaded()
        opened = self.opened(original)
        self.assertEqual(opened['save_target'], 'workspace')
        self.assertIsNone(opened['disk_sha256'])
        saved = self.save(opened, 'def changed():\n    return 2\n')['result']
        self.assertNotEqual(original['revision_id'], saved['revision_id'])
        self.assertEqual(saved['project_id'], original['project_id'])
        old = self.workspace.get_revision(original['revision_id'])
        new = self.workspace.get_revision(saved['revision_id'])
        self.assertEqual(old['sources'][0]['content'], 'x = 1\n')
        self.assertEqual(new['sources'][1]['content'], 'value = 3\n')
        self.assertTrue(any(item['name'] == 'changed' for item in new['program']['symbols']))

    def test_local_save_preserves_raw_secret_while_snapshot_is_redacted(self):
        content = 'api_key = "fixture-secret-value"\nx = 1\n'
        path, original = self.local(content.encode())
        opened = self.opened(original)
        self.assertEqual(opened['content'], content)
        self.assertEqual(opened['save_target'], 'file')
        self.assertNotIn('fixture-secret-value', self.workspace.get_revision(original['revision_id'])['sources'][0]['content'])
        saved = self.save(opened, content.replace('x = 1', 'x = 2'))['result']
        self.assertEqual(path.read_text(), content.replace('x = 1', 'x = 2'))
        self.assertNotIn('fixture-secret-value', json.dumps(self.workspace.get_revision(saved['revision_id'])))
        self.assertEqual(self.opened(saved)['content'], path.read_text())

    def test_bom_crlf_and_pep263_encoding_are_preserved(self):
        cases = [('bom', 'utf-8-sig', '# 中文\r\nx = 1\r\n'),
                 ('gbk', 'gbk', '# coding: gbk\r\nname = "中文"\r\n')]
        for name, encoding, content in cases:
            with self.subTest(name=name):
                path, original = self.local(content.encode(encoding), name)
                opened = self.opened(original)
                edited = opened['content'].replace('\r\n', '\n') + 'y = 2\n'
                self.save(opened, edited)
                self.assertEqual(path.read_bytes(), (content + 'y = 2\r\n').encode(encoding))

    def test_unencodable_edit_preserves_original_file(self):
        raw = '# coding: gbk\r\nx = 1\r\n'.encode('gbk')
        path, original = self.local(raw)
        job = self.save(self.opened(original), '# coding: gbk\nx = "😀"\n', 'failed')
        self.assertIn('编码', job['error'])
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'], original['revision_id'])

    def test_empty_and_syntax_error_edits_can_be_saved(self):
        original = self.uploaded()
        empty = self.save(self.opened(original), '')['result']
        self.assertEqual(self.opened(empty)['content'], '')
        invalid = self.save(self.opened(empty), 'def incomplete(\n')['result']
        revision = self.workspace.get_revision(invalid['revision_id'])
        self.assertEqual(revision['sources'][0]['content'], 'def incomplete(\n')
        self.assertTrue(revision['program']['limitations'] or revision['findings'])

    def test_reverting_to_old_content_creates_latest_revision(self):
        original = self.uploaded('x = 1\n')
        second = self.save(self.opened(original), 'x = 2\n')['result']
        restored = self.save(self.opened(second), 'x = 1\n')['result']
        self.assertEqual(len({original['revision_id'], second['revision_id'], restored['revision_id']}), 3)
        self.assertEqual(self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'], restored['revision_id'])
        self.assertEqual(self.opened(restored)['content'], 'x = 1\n')
        self.assertEqual(self.workspace.get_revision(second['revision_id'])['sources'][0]['content'], 'x = 2\n')

    def test_refresh_after_reverting_edit_keeps_latest_editable_revision(self):
        for location in ('upload', 'folder'):
            with self.subTest(location=location):
                original = self.uploaded() if location == 'upload' else self.local(name='refresh')[1]
                second = self.save(self.opened(original), 'x = 2\n')['result']
                restored = self.save(self.opened(second), 'x = 1\n')['result']
                with patch('reviewdesk.understanding.PythonAdapter.analyze', side_effect=AssertionError('AST ran')):
                    refreshed = self.finish(self.post('/projects/' + original['project_id'] + '/refresh', {}))['result']
                self.assertEqual(refreshed['revision_id'], restored['revision_id'])
                self.assertTrue(refreshed['unchanged'])
                self.assertEqual(self.opened(refreshed)['content'], 'x = 1\n')

    def test_external_restore_of_historical_content_creates_new_latest_revision(self):
        path, original = self.local()
        second = self.save(self.opened(original), 'x = 2\n')['result']
        path.write_bytes(b'x = 1\n')
        refreshed = self.finish(self.post('/projects/' + original['project_id'] + '/refresh', {}))['result']
        self.assertEqual(len({original['revision_id'], second['revision_id'], refreshed['revision_id']}), 3)
        self.assertEqual(self.opened(refreshed)['content'], 'x = 1\n')

    def test_switch_files_reads_one_source_per_open_and_no_analysis_payload(self):
        first = self.uploaded()
        second = self.uploaded('x = 42\n')
        store = self.workspace.knowledge
        connect = store._connection
        sources = []

        def count_rows(cursor, values):
            row = sqlite3.Row(cursor, values)
            self.assertNotIn('program_json', row.keys())
            if 'content' in row.keys():
                sources.append(row['path'])
            return row

        @contextmanager
        def traced_connection():
            with connect() as connection:
                connection.row_factory = count_rows
                yield connection

        with patch.object(store, '_connection', traced_connection):
            for result, path, expected in ((first, 'helper.py', 'value = 3\n'),
                                           (second, 'app.py', 'x = 42\n'),
                                           (first, 'app.py', 'x = 1\n')):
                opened = self.workspace.open_editor(result['revision_id'], path)
                self.assertEqual(opened['content'], expected)
                self.assertEqual(opened['save_target'], 'workspace')
                self.assertIsNone(opened['disk_sha256'])
        self.assertEqual(sources, ['helper.py', 'app.py', 'app.py'])

    def test_history_and_unknown_paths_cannot_be_written(self):
        original = self.uploaded()
        opened = self.opened(original)
        latest = self.save(opened, 'x = 2\n')['result']
        self.assertEqual(self.post('/editor/open', {'revision_id': original['revision_id'], 'path': 'app.py'}).status_code, 400)
        for path in ('../outside.py', 'C:/outside.py', 'missing.py', 'helper.py/../app.py'):
            response = self.post('/editor/open', {'revision_id': latest['revision_id'], 'path': path})
            self.assertEqual(response.status_code, 400, response.text)
        payload = {key: opened[key] for key in ('revision_id', 'path', 'expected_sha256', 'disk_sha256')}
        self.assertEqual(self.post('/editor/save', dict(payload, content='old draft\n')).status_code, 400)

    def test_external_change_blocks_open_and_save(self):
        path, original = self.local()
        opened = self.opened(original)
        path.write_text('external = 9\n')
        response = self.post('/editor/open', {'revision_id': original['revision_id'], 'path': 'app.py'})
        self.assertEqual(response.status_code, 400)
        payload = {key: opened[key] for key in ('revision_id', 'path', 'expected_sha256', 'disk_sha256')}
        self.assertEqual(self.post('/editor/save', dict(payload, content='x = 2\n')).status_code, 400)
        self.assertEqual(path.read_text(), 'external = 9\n')

    def test_disk_hash_detects_external_change_hidden_by_redaction(self):
        path, original = self.local(b'api_key = "first-fixture-value"\n')
        opened = self.opened(original)
        path.write_bytes(b'api_key = "second-fixture-value"\n')
        payload = {key: opened[key] for key in ('revision_id', 'path', 'expected_sha256', 'disk_sha256')}
        self.assertEqual(self.post('/editor/save', dict(payload, content=opened['content']+'x=2\n')).status_code, 400)
        self.assertIn(b'second-fixture-value', path.read_bytes())

    def test_queued_save_rechecks_file_before_writing(self):
        path, original = self.local()
        opened = self.opened(original)
        gate = threading.Event()
        self.workspace.submit('test', lambda job: gate.wait(5) and {})
        try:
            payload = {key: opened[key] for key in ('revision_id', 'path', 'expected_sha256', 'disk_sha256')}
            response = self.post('/editor/save', dict(payload, content='x=2\n'))
            path.write_text('external = 9\n')
        finally:
            gate.set()
        self.finish(response, 'failed')
        self.assertEqual(path.read_text(), 'external = 9\n')

    def test_failed_index_restores_original_file_and_revision(self):
        path, original = self.local()
        opened = self.opened(original)
        with patch.object(self.workspace.knowledge, 'save_revision', side_effect=RuntimeError('test failure')):
            failed = self.save(opened, 'x = 2\n', 'failed')
        self.assertIn('原代码已保留', failed['error'])
        self.assertEqual(path.read_bytes(), b'x = 1\n')
        self.assertEqual(self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'], original['revision_id'])
        self.assertFalse(list(path.parent.glob('.reviewdesk-edit-*')))

    @unittest.skipUnless(os.name == 'nt', 'Windows handle sharing')
    def test_save_rechecks_disk_after_acquiring_file_guard(self):
        path, original = self.local()
        opened = self.opened(original)
        acquire = source_write_guard.SourceWriteGuard.__enter__

        def external_first(guard):
            path.write_bytes(b'x = 3\n')
            return acquire(guard)

        with patch.object(source_write_guard.SourceWriteGuard, '__enter__', external_first):
            failed = self.save(opened, 'x = 2\n', 'failed')
        self.assertIn('外部修改', failed['error'])
        self.assertEqual(path.read_bytes(), b'x = 3\n')
        self.assertEqual(self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id'],
                         original['revision_id'])

    @unittest.skipUnless(os.name == 'nt', 'Windows handle sharing')
    def test_save_denies_external_writes_during_staging_and_sqlite_commit(self):
        """A separate Python process must not overwrite either the original or its replacement."""
        database = self.workspace.knowledge.path.resolve()
        connect = sqlite3.connect
        sync = os.fsync
        script = (
            'import sys\nfrom pathlib import Path\n'
            'try: Path(sys.argv[1]).write_bytes(b"x = 3\\n")\n'
            'except PermissionError: print("blocked")\n'
            'else: print("overwritten")\n'
        )

        def compete(phase):
            result = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(path)],
                                    capture_output=True, text=True, check=True, timeout=5,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            observed.append((phase, result.stdout.strip()))

        def sync_and_compete(fd):
            sync(fd)
            if list(path.parent.glob('.reviewdesk-edit-*')):
                compete('staging')

        class ObservedConnection(sqlite3.Connection):
            def commit(connection):
                if connection.in_transaction and connection.total_changes:
                    compete('commit')
                    if fail:
                        raise sqlite3.OperationalError('simulated COMMIT failure')
                return super().commit()

        def observed_connect(filename, *args, **kwargs):
            if Path(filename).resolve() == database:
                kwargs['factory'] = ObservedConnection
            return connect(filename, *args, **kwargs)

        for fail in (False, True):
            with self.subTest(commit_failure=fail):
                path, original = self.local(name=f'edit-{fail}')
                opened = self.opened(original)
                observed = []
                with patch.object(os, 'fsync', sync_and_compete), patch.object(sqlite3, 'connect', observed_connect):
                    job = self.save(opened, 'x = 2\n', 'failed' if fail else 'succeeded')
                self.assertEqual(observed, [('staging', 'blocked'), ('commit', 'blocked')])
                latest = self.workspace.knowledge.get_project(original['project_id'])['latest_revision_id']
                self.assertEqual(latest, original['revision_id'] if fail else job['result']['revision_id'])
                self.assertEqual(path.read_bytes(), b'x = 1\n' if fail else b'x = 2\n')
                self.assertEqual(self.workspace.get_revision(latest)['sources'][0]['content'], path.read_text())
                self.assertFalse(list(path.parent.glob('.reviewdesk-*')))
                path.write_bytes(b'x = 4\n')  # Handles have been released in both cases.

    def test_save_rejects_competing_revision_before_file_replacement(self):
        from reviewdesk.models import SourceFile
        path, original = self.local()
        opened = self.opened(original)
        before = self.workspace.get_revision(original['revision_id'])
        sources = [SourceFile(item['path'], item['content'], item['sha256']) for item in before['sources']]
        save_revision = self.workspace.knowledge.save_revision

        def publish_competing_revision(*args, **kwargs):
            save_revision(before['project_name'], sources, before['program'],
                          project_id=before['project_id'], force_new=True)
            return save_revision(*args, **kwargs)

        with patch.object(self.workspace.knowledge, 'save_revision', side_effect=publish_competing_revision), \
             patch.object(editor_workflow, '_replace_file', wraps=editor_workflow._replace_file) as replace:
            failed = self.save(opened, 'x = 2\n', 'failed')
        self.assertIn('版本已变化', failed['error'])
        replace.assert_not_called()
        self.assertEqual(path.read_bytes(), b'x = 1\n')
        self.assertEqual(len(self.workspace.knowledge.list_revisions(original['project_id'])), 2)

    def test_link_replacement_is_rejected(self):
        path, original = self.local()
        outside = self.root / 'outside.py'
        outside.write_text('outside = 1\n')
        path.unlink()
        try:
            path.symlink_to(outside)
        except OSError:
            self.skipTest('Creating symbolic links requires Windows permission')
        response = self.post('/editor/open', {'revision_id': original['revision_id'], 'path': 'app.py'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(outside.read_text(), 'outside = 1\n')

    @unittest.skipUnless(os.name == 'nt', 'Windows junction test')
    def test_junction_replacement_is_rejected_without_touching_target(self):
        import _winapi
        path, original = self.local()
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'app.py').write_bytes(b'x = 1\n')
        path.unlink()
        path.parent.rmdir()
        _winapi.CreateJunction(str(outside), str(path.parent))
        try:
            response = self.post('/editor/open', {'revision_id': original['revision_id'], 'path': 'app.py'})
            self.assertEqual(response.status_code, 400)
            self.assertIn('目录联接', response.json()['detail'])
            self.assertEqual(self.remove(original, 'app.py').status_code, 400)
            self.assertEqual((outside / 'app.py').read_bytes(), b'x = 1\n')
        finally:
            os.rmdir(path.parent)

    def test_format_uses_ruff_and_leaves_invalid_input_unmodified(self):
        response = self.post('/editor/format', {'content': 'data={"a":1,"b":2}\n'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['content'], 'data = {"a": 1, "b": 2}\n')
        invalid = self.post('/editor/format', {'content': 'def broken(\n'})
        self.assertEqual(invalid.status_code, 400)
        self.assertNotIn('def broken', invalid.text)
        with patch('reviewdesk.editor_workflow.subprocess.run', side_effect=subprocess.TimeoutExpired('ruff', 15)):
            self.assertEqual(self.post('/editor/format', {'content': 'x=1'}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
