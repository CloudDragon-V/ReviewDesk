"""Windows真实外部进程竞争回归；临时项目、离线模型，不调用付费API。"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import queue
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from reviewdesk import generation_workflow as generation
from reviewdesk import knowledge
from reviewdesk import source_write_guard
from reviewdesk.models import Usage
from reviewdesk.workbench import Workbench


# 子进程不导入产品、不共享mock，也不依赖应用线程锁。只在测试临时目录操作。
EXTERNAL_PROCESS = r'''
import json
import mmap
from pathlib import Path
import os
import sys

action, target, other = sys.argv[1:4]
target, other = Path(target), Path(other)
payload = b'EXTERNAL_WRITER = 9001\n'
if action == 'hold_mapping':
    stream = target.open('r+b')
    mapping = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_WRITE)
    stream.close()
    try:
        print(json.dumps({'ready': True}), flush=True)
        sys.stdin.readline()
    finally:
        mapping.close()
    raise SystemExit(0)
if action == 'hold_writer':
    with target.open('r+b') as stream:
        print(json.dumps({'ready': True}), flush=True)
        sys.stdin.readline()
    raise SystemExit(0)
try:
    if action == 'overwrite':
        target.write_bytes(payload)
    elif action == 'replace':
        other.write_bytes(payload)
        os.replace(other, target)
    elif action == 'rename':
        target.rename(other)
    elif action == 'create':
        target.write_bytes(payload)
    else:
        raise ValueError('unknown test action')
except OSError as error:
    print(json.dumps({'succeeded': False, 'error_type': type(error).__name__,
                      'winerror': error.winerror, 'errno': error.errno}), flush=True)
else:
    print(json.dumps({'succeeded': True}), flush=True)
'''


@unittest.skipUnless(os.name == 'nt', 'Windows共享模式保护需要本机Windows内核')
class GenerationWriteGuardTests(unittest.TestCase):
    """同步点只负责安排竞争；文件写/换名及拒绝均由真实操作系统执行。"""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='reviewdesk-write-guard-')))
        self.folder = self.root / 'project'
        self.folder.mkdir()
        self.initial = {'a.py': '## 将A改为2 ##\nA = 1\n', 'b.py': 'B = 1\n',
                        'pkg/keep.py': 'KEEP = 1\n'}
        for name, content in self.initial.items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8', newline='')
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))
        self.enterContext(patch('urllib.request.OpenerDirector.open',
                                side_effect=AssertionError('回归禁止真实网络请求')))
        self.workspace = Workbench(self.root / 'data')
        self.addCleanup(self.workspace.close)
        self.workspace.openai_session_key = 'offline-write-guard-fixture'
        imported = self.wait(self.workspace.import_folder('外部写竞争夹具', str(self.folder)))
        self.base = imported['result']
        self.base_revision = self.workspace.get_revision(self.base['revision_id'])
        self.expected = dict(self.initial, **{'a.py': 'A = 2\n', 'b.py': 'B = 2\n'})
        preview = generation.preview_generation(self.workspace, revision_id=self.base['revision_id'],
                                                 active_path='a.py', mode='ai', model='gpt-6.2-sol')
        response = {'summary': '离线写入竞争回归', 'edits': [
            {'path': name, 'old': self.initial[name], 'new': content,
             'action': 'replace', 'reason': '离线测试夹具'}
            for name, content in self.expected.items() if content != self.initial[name]]}
        usage = Usage(model='gpt-6.2-sol', provider='openai', actual=False,
                      note='离线模拟，无API', estimated_cost_cny='0')
        with patch.object(generation.OpenAIClient, 'complete', return_value=(response, usage)):
            job = self.wait(generation.start_generation(self.workspace, preview['preview_id']))
        self.proposal = job['result']

    def wait(self, identifier, expected='succeeded'):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.workspace.store.get_job(identifier)
            if job['status'] not in {'queued', 'running'}:
                if expected is not None:
                    self.assertEqual(expected, job['status'], job.get('error'))
                return job
            time.sleep(.005)
        self.fail('离线任务10秒内未完成')

    def apply(self, expected='succeeded'):
        return self.wait(generation.apply_generation(self.workspace, self.proposal['proposal_id'],
                                                     self.base['revision_id']), expected)

    def external(self, action, target, other=None):
        """真实独立解释器操作；超时抛出并杀死子进程，错误代码可供断言。"""
        other = other or self.root/'external-payload.py'
        result = subprocess.run([sys.executable, '-I', '-B', '-c', EXTERNAL_PROCESS,
                                 action, str(target), str(other)],
                                capture_output=True, text=True, encoding='utf-8', timeout=8,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout)

    @contextmanager
    def holding_writer(self, target, action='hold_writer'):
        """已有真实可写句柄：子进程确认open成功后才让应用尝试获取保护。"""
        process = subprocess.Popen([sys.executable, '-I', '-B', '-c', EXTERNAL_PROCESS,
                                    action, str(target), str(self.root/'unused')],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW)
        ready = queue.Queue()
        reader = threading.Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True)
        reader.start()
        try:
            self.assertEqual({'ready': True}, json.loads(ready.get(timeout=8)))
            yield
        finally:
            if process.poll() is None:
                try:
                    process.communicate('\n', timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=3)
            self.assertEqual(0, process.returncode)

    def assert_sharing_denied(self, result):
        self.assertFalse(result['succeeded'], '外部写者实际成功，OS写入保护没有生效')
        # CRT的open/write可能只保留EACCES，不像Win32 rename保留winerror。
        self.assertTrue(result.get('winerror') in {5, 32, 33} or
                        (result.get('error_type') == 'PermissionError' and
                         result.get('errno') == errno.EACCES), result)

    def disk(self):
        return {path.relative_to(self.folder).as_posix(): path.read_text(encoding='utf-8')
                for path in sorted(self.folder.rglob('*.py'))}

    def assert_success_consistent(self, job):
        revision = self.workspace.get_revision(job['result']['revision_id'])
        stored = {source['path']: source['content'] for source in revision['sources']}
        self.assertEqual(self.expected, stored)
        self.assertEqual(stored, self.disk(), '成功发布快照与全部磁盘源码不同')
        self.assertEqual(2, len(self.workspace.knowledge.list_revisions(self.base['project_id'])))
        self.assertEqual(self.base_revision, self.workspace.get_revision(self.base['revision_id']))

    def assert_no_publication(self):
        self.assertEqual(self.base['revision_id'],
                         self.workspace.knowledge.get_project(self.base['project_id'])['latest_revision_id'])
        self.assertEqual(1, len(self.workspace.knowledge.list_revisions(self.base['project_id'])))
        self.assertEqual(self.base_revision, self.workspace.get_revision(self.base['revision_id']))

    @contextmanager
    def at_database_commit(self, callback, *, fail=False):
        """在真正SQLite COMMIT前同步，不能只测before_commit回调的开始。"""
        real_connect = sqlite3.connect
        database = self.workspace.knowledge.path.resolve()
        calls = []

        class ObservedConnection(sqlite3.Connection):
            def commit(connection):
                if connection.in_transaction and connection.total_changes:
                    calls.append(True)
                    callback()
                    if fail:
                        raise sqlite3.OperationalError('offline injected actual COMMIT failure')
                return super().commit()

        def connect(path, *args, **kwargs):
            if Path(path).resolve() == database:
                kwargs['factory'] = ObservedConnection
            return real_connect(path, *args, **kwargs)

        with patch.object(knowledge.sqlite3, 'connect', side_effect=connect):
            yield calls

    @contextmanager
    def at_first_replace(self, callback):
        """保留EWF016/017原同步位置，但竞争者是独立操作系统进程。"""
        original = generation._replace_file
        calls = []

        def replace(target, raw, mode):
            if not calls:
                calls.append(True)
                callback()
            return original(target, raw, mode)

        with patch.object(generation, '_replace_file', side_effect=replace):
            yield calls

    def test_external_write_at_old_EWF017_window_is_blocked_by_kernel(self):
        """场景：最终摘要后第一次替换前；操作：外部进程覆盖a.py；期望：内核拒绝且新版本完整。"""
        observed = []
        with self.at_first_replace(lambda: observed.append(self.external('overwrite', self.folder/'a.py'))) as calls:
            job = self.apply()
        self.assertEqual([True], calls)
        self.assert_sharing_denied(observed[0])
        self.assert_success_consistent(job)

    def test_directory_rename_at_old_EWF016_window_is_blocked_by_kernel(self):
        """场景：最终校验后未编辑目录竞争；操作：外部进程rename pkg；期望：拒绝且快照与磁盘相同。"""
        observed = []
        with self.at_first_replace(lambda: observed.append(self.external('rename', self.folder/'pkg', self.root/'displaced-pkg'))) as calls:
            job = self.apply()
        self.assertEqual([True], calls)
        self.assert_sharing_denied(observed[0])
        self.assert_success_consistent(job)

    def test_unchanged_source_is_also_protected_from_external_overwrite(self):
        """场景：keep.py未在提案中编辑；操作：提交期间外部覆盖；期望：保护覆盖全部快照源码。"""
        observed = []
        with self.at_first_replace(lambda: observed.append(self.external('overwrite', self.folder/'pkg/keep.py'))) as calls:
            job = self.apply()
        self.assertEqual([True], calls)
        self.assert_sharing_denied(observed[0])
        self.assert_success_consistent(job)

    def test_external_new_source_before_final_inventory_rejects_and_preserves_file(self):
        """场景：锁目录后仍可能新增.py；操作：首次写时新增外部源码；期望：最终清单拒绝且回滚不删外部文件。"""
        observed = []
        external_path = self.folder/'pkg/external.py'
        with self.at_first_replace(lambda: observed.append(self.external('create', external_path))) as calls:
            self.apply(expected='failed')
        self.assertEqual([True], calls)
        self.assertTrue(observed[0]['succeeded'], '该场景必须真正产生目录内新增文件')
        expected = dict(self.initial, **{'pkg/external.py':'EXTERNAL_WRITER = 9001\n'})
        self.assertEqual(expected, self.disk())
        self.assert_no_publication()

    def test_preexisting_writer_on_unedited_source_prevents_snapshot_publication(self):
        """场景：未编辑文件已有外部可写句柄；操作：应用其它文件修改；期望：拒绝不稳定快照。"""
        with self.holding_writer(self.folder/'pkg/keep.py'):
            try:
                job = self.apply(expected=None)
            except (ValueError, OSError):
                job = None
            if job is not None:
                self.assertEqual('failed', job['status'])
        self.assertEqual(self.initial, self.disk())
        self.assert_no_publication()

    def test_writable_mapping_outliving_original_handle_prevents_apply(self):
        """场景：外部原句柄已关闭但可写mapping仍在；操作：再应用；期望：拒绝且文件和数据库未动。"""
        with self.holding_writer(self.folder/'a.py', action='hold_mapping'):
            try:
                job = self.apply(expected=None)
            except (ValueError, OSError):
                job = None
            if job is not None:
                self.assertEqual('failed', job['status'])
        self.assertEqual(self.initial, self.disk())
        self.assert_no_publication()
        self.assertTrue(self.external('overwrite', self.folder/'a.py')['succeeded'])

    def test_new_empty_parent_directory_is_pinned_against_external_rename(self):
        """场景：新增模块父目录尚为空；操作：锁定后外部rename；期望：真实拒绝且退出guard后可移动。"""
        paths = {self.folder/name: name != 'pkg/keep.py' for name in self.initial}
        empty = self.folder/'new-empty-parent'
        destination = self.root/'moved-empty-parent'
        with source_write_guard.SourceWriteGuard(self.folder, paths) as guard:
            empty.mkdir()
            guard.lock_directory(empty)
            observed = self.external('rename', empty, destination)
            self.assert_sharing_denied(observed)
            self.assertTrue(empty.is_dir())
            self.assertFalse(destination.exists())
        self.assertTrue(self.external('rename', empty, destination)['succeeded'], '目录句柄退出后未释放')
        self.assertEqual(self.initial, self.disk())
        self.assert_no_publication()

    def test_readonly_edit_target_is_rejected_before_any_change(self):
        """场景：待改源码带Windows只读属性；操作：应用双文件提案；期望：预先拒绝且字节、权限、版本完整。"""
        target = self.folder/'a.py'
        self.addCleanup(lambda: os.chmod(target, stat.S_IREAD | stat.S_IWRITE))
        os.chmod(target, stat.S_IREAD)
        self.assertTrue(target.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        try:
            job = self.apply(expected=None)
        except (ValueError, OSError):
            job = None
        if job is not None:
            self.assertEqual('failed', job['status'])
        self.assertEqual(self.initial, self.disk())
        self.assertTrue(target.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        self.assertEqual([], list(self.folder.rglob('.reviewdesk-backup-*')))
        self.assertEqual([], list(self.folder.rglob('.reviewdesk-edit-*')))
        self.assert_no_publication()

    def test_external_claim_in_rename_gap_keeps_external_file_and_original_backup(self):
        """场景：原件移为备份后目标名被抢占；操作：独立进程创建目标；期望：不覆盖外部文件且保留可恢复原件。"""
        original = source_write_guard._OwnedFile.rename
        observed = []
        target = self.folder/'a.py'

        def rename(owned, destination):
            result = original(owned, destination)
            if destination.name.startswith('.reviewdesk-backup-') and not observed:
                observed.append(self.external('create', target))
            return result

        with patch.object(source_write_guard._OwnedFile, 'rename', new=rename):
            job = self.apply(expected='failed')
        self.assertEqual(1, len(observed))
        self.assertTrue(observed[0]['succeeded'], '必须真实抢占已空出的目标名')
        self.assertEqual(b'EXTERNAL_WRITER = 9001\n', target.read_bytes())
        backups = list(self.folder.glob('.reviewdesk-backup-*'))
        self.assertEqual(1, len(backups), '未能原位回滚时必须保留原件')
        self.assertEqual(self.initial['a.py'].encode('utf-8'), backups[0].read_bytes())
        self.assertEqual([], list(self.folder.rglob('.reviewdesk-edit-*')), '失败的暂存文件应清理')
        self.assertEqual(self.initial['b.py'], (self.folder/'b.py').read_text(encoding='utf-8'))
        self.assert_no_publication()
        self.assertTrue(job.get('error'), '回滚不完整必须显式报错')
        self.assertTrue(self.external('overwrite', target)['succeeded'], '异常后文件句柄未释放')
        self.assertTrue(self.external('rename', self.folder/'pkg', self.root/'gap-released-pkg')['succeeded'])

    def test_external_overwrite_is_denied_through_actual_sqlite_commit(self):
        """场景：COMMIT前外部覆盖目标；操作：真实子进程写入；期望：拒绝、提交一致且随后释放。"""
        observed = []
        with self.at_database_commit(lambda: observed.append(self.external('overwrite', self.folder/'a.py'))) as calls:
            job = self.apply()
        self.assertEqual(1, len(calls))
        self.assertEqual(1, len(observed))
        self.assert_sharing_denied(observed[0])
        self.assert_success_consistent(job)
        self.assertTrue(self.external('overwrite', self.folder/'a.py')['succeeded'], '成功后句柄未释放')

    def test_external_atomic_replace_is_denied_through_actual_sqlite_commit(self):
        """场景：外部以新文件替换目标；操作：真实os.replace；期望：共享删除保护生效且提交一致。"""
        observed = []
        with self.at_database_commit(lambda: observed.append(self.external('replace', self.folder/'a.py'))) as calls:
            job = self.apply()
        self.assertEqual(1, len(calls))
        self.assert_sharing_denied(observed[0])
        self.assert_success_consistent(job)
        self.assertTrue(self.external('replace', self.folder/'a.py')['succeeded'])

    def test_unedited_source_directory_cannot_be_renamed_at_commit(self):
        """场景：未编辑pkg参与最终快照；操作：外部进程rename目录；期望：拒绝且keep源码一致。"""
        observed = []
        destination = self.root/'moved-pkg'
        with self.at_database_commit(lambda: observed.append(self.external('rename', self.folder/'pkg', destination))) as calls:
            job = self.apply()
        self.assertEqual(1, len(calls))
        self.assert_sharing_denied(observed[0])
        self.assertFalse(destination.exists())
        self.assert_success_consistent(job)
        self.assertTrue(self.external('rename', self.folder/'pkg', destination)['succeeded'])

    def test_preexisting_external_writer_prevents_apply_and_publishes_nothing(self):
        """场景：外部writer先取得可写句柄；操作：再应用提案；期望：拒绝且原文件/旧版本不变。"""
        with self.holding_writer(self.folder/'a.py'):
            try:
                job = self.apply(expected=None)
            except (ValueError, OSError):
                job = None
            if job is not None:
                self.assertEqual('failed', job['status'], '已有writer仍应用成功')
        self.assertEqual(self.initial, self.disk())
        self.assert_no_publication()
        self.assertTrue(self.external('overwrite', self.folder/'a.py')['succeeded'])

    def test_commit_failure_rolls_back_and_releases_file_and_directory_handles(self):
        """场景：真实commit边界报错；操作：先验证外部写被拒再注入失败；期望：回滚且所有句柄释放。"""
        observed = []
        with self.at_database_commit(lambda: observed.append(self.external('overwrite', self.folder/'a.py')), fail=True) as calls:
            self.apply(expected='failed')
        self.assertEqual(1, len(calls))
        self.assert_sharing_denied(observed[0])
        self.assertEqual(self.initial, self.disk(), 'COMMIT失败必须恢复全部原字节')
        self.assert_no_publication()
        self.assertTrue(self.external('overwrite', self.folder/'a.py')['succeeded'])
        self.assertTrue(self.external('rename', self.folder/'pkg', self.root/'released-pkg')['succeeded'])

    def test_external_edit_completed_before_guard_is_retained(self):
        """场景：生成后外部先完成编辑；操作：再应用旧提案；期望：拒绝且不覆盖外部字节或发布版本。"""
        self.assertTrue(self.external('overwrite', self.folder/'a.py')['succeeded'])
        try:
            job = self.apply(expected=None)
        except ValueError:
            job = None
        if job is not None:
            self.assertEqual('failed', job['status'])
        self.assertEqual(b'EXTERNAL_WRITER = 9001\n', (self.folder/'a.py').read_bytes())
        self.assertEqual(self.initial['b.py'], (self.folder/'b.py').read_text(encoding='utf-8'))
        self.assert_no_publication()


if __name__ == '__main__':
    unittest.main()
