"""Real child-process tests using only constructed temporary Python fixtures."""
import ctypes
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from reviewdesk.execution_workflow import MAX_OUTPUT_BYTES
from reviewdesk import runtime_process
from reviewdesk.web_api import create_app
from reviewdesk.workbench import Workbench


def process_alive(pid):
    if os.name == 'nt':
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='reviewdesk-execution-test-')))
        self.workspace = Workbench(self.root / 'workspace')
        self.addCleanup(self.workspace.close)
        self.manager = self.workspace.execution()
        self.enterContext(patch('reviewdesk.storage.CredentialStore.get_key', return_value=''))

    def finish_job(self, job_id):
        for _ in range(1000):
            job = self.workspace.store.get_job(job_id)
            if job['status'] not in {'running', 'queued'}:
                self.assertEqual(job['status'], 'succeeded', job)
                return job['result']
            time.sleep(.01)
        self.fail('Fixture import timed out')

    def imported(self, files):
        return self.finish_job(self.workspace.import_files('Execution fixture',
            [{'path': path, 'content': text} for path, text in files.items()], new_project=True))['revision_id']

    def done(self, identifier):
        for _ in range(1000):
            result = self.manager.get(identifier)
            if result['status'] != 'running':
                return result
            time.sleep(.01)
        self.fail('Constructed run failed to finish')

    def test_compile_never_executes_and_drafts_are_not_saved(self):
        sentinel = self.root / 'must-not-exist'
        revision = self.imported({'main.py': f'from pathlib import Path\nPath({str(sentinel)!r}).touch()\n'})
        self.assertEqual('passed', self.manager.compile(revision)['status'])
        opened = self.workspace.open_editor(revision, 'main.py')
        draft = {**opened, 'content': 'return 123\n'}
        result = self.manager.compile(revision, [draft])
        self.assertEqual('failed', result['status'])
        self.assertTrue(result['includes_drafts'])
        self.assertEqual(1, result['diagnostics'][0]['line'])
        self.assertEqual(opened['content'], self.workspace.open_editor(revision, 'main.py')['content'])
        self.assertFalse(sentinel.exists())

    def test_pending_and_malformed_requirements_block_run(self):
        for content in ('## 返回结果 ##\nprint(1)\n', '##\n# 尚未闭合\n'):
            revision = self.imported({'main.py': content})
            self.assertFalse(self.manager.compile(revision)['ok'])
            with self.assertRaises(ValueError):
                self.manager.start(revision, 'main.py')
        self.assertFalse(self.manager.has_active())

    def test_uploaded_multifile_args_stdin_and_cleanup(self):
        files = {'pkg/main.py': 'import sys\nfrom helper import value\nprint(value)\nprint(repr(sys.argv[1:]))\nprint(sys.stdin.read())\n',
                 'helper.py': 'value = "跨文件正常"\n'}
        revision = self.imported(files)
        identifier = self.manager.start(revision, 'pkg/main.py', args=['a b', '中文', '; echo NOT_SHELL'], stdin='输入内容\n')
        result = self.done(identifier)
        self.assertEqual('succeeded', result['status'], result)
        self.assertEqual(0, result['exit_code'])
        self.assertIn('跨文件正常', result['stdout'])
        self.assertIn("'a b', '中文', '; echo NOT_SHELL'", result['stdout'])
        self.assertIn('输入内容', result['stdout'])
        self.assertEqual('workspace_copy', result['source_mode'])
        self.assertFalse(Path(result['cwd']).exists())

    def test_uploaded_encoding_and_full_64k_stdin(self):
        revision = self.imported({'main.py': '# coding: gbk\nimport sys\nprint("中文编码正确")\nprint(len(sys.stdin.read().encode("utf-8")))\n'})
        result = self.done(self.manager.start(revision, 'main.py', stdin='汉'*21845+'x'))
        self.assertEqual('succeeded', result['status'], result)
        self.assertIn('中文编码正确', result['stdout'])
        self.assertIn('65536', result['stdout'])
        revision = self.imported({'main.py': '# coding: ascii\nprint("无法编码的中文")\n'})
        with self.assertRaisesRegex(ValueError, '编码'):
            self.manager.start(revision, 'main.py')

    def test_job_assignment_failure_never_releases_user_code(self):
        sentinel = self.root / 'assignment-must-not-run'
        revision = self.imported({'main.py': f'from pathlib import Path\nPath({str(sentinel)!r}).touch()\n'})
        with patch('reviewdesk.runtime_process.ProcessTree', side_effect=OSError('test assign failure')):
            with self.assertRaises(ValueError):
                self.manager.start(revision, 'main.py')
        self.assertFalse(sentinel.exists())
        self.assertFalse(self.manager.has_active())

    @unittest.skipUnless(os.name == 'nt', 'Windows process ownership contract')
    def test_suspended_launch_assigns_job_before_resume_and_resume_failure_is_closed(self):
        sentinel = self.root / 'resume-must-not-run'
        revision = self.imported({'main.py': f'from pathlib import Path\nPath({str(sentinel)!r}).touch()\n'})
        real_popen, real_tree = runtime_process.subprocess.Popen, runtime_process.ProcessTree
        real_resume = runtime_process._resume_initial_thread
        order, children = [], []

        def popen(*args, **kwargs):
            self.assertTrue(kwargs['creationflags'] & runtime_process.CREATE_SUSPENDED)
            process = real_popen(*args, **kwargs)
            children.append(process)
            order.append('created_suspended')
            return process

        def tree(process):
            owned = real_tree(process)
            order.append('job_assigned')
            return owned

        def resume(process):
            self.assertEqual(['created_suspended', 'job_assigned'], order)
            real_resume(process)
            order.append('resumed')

        with patch.object(runtime_process.subprocess, 'Popen', side_effect=popen), \
                patch.object(runtime_process, 'ProcessTree', side_effect=tree), \
                patch.object(runtime_process, '_resume_initial_thread', side_effect=resume):
            result = self.done(self.manager.start(revision, 'main.py'))
        self.assertEqual('succeeded', result['status'], result)
        self.assertEqual(['created_suspended', 'job_assigned', 'resumed'], order)
        self.assertTrue(sentinel.exists())
        sentinel.unlink()
        with patch.object(runtime_process.subprocess, 'Popen', side_effect=popen), \
                patch.object(runtime_process, '_resume_initial_thread', side_effect=OSError('test resume failure')):
            with self.assertRaises(ValueError):
                self.manager.start(revision, 'main.py')
        self.assertFalse(sentinel.exists())
        self.assertIsNotNone(children[-1].poll())
        self.assertTrue(all(stream.closed for stream in (children[-1].stdin, children[-1].stdout, children[-1].stderr)))

        def tree_with_close_error(process):
            owned = real_tree(process)
            original_close = owned.close

            def close():
                original_close()
                raise OSError('test close error after releasing the job')

            owned.close = close
            return owned

        with patch.object(runtime_process.subprocess, 'Popen', side_effect=popen), \
                patch.object(runtime_process, 'ProcessTree', side_effect=tree_with_close_error), \
                patch.object(runtime_process, '_resume_initial_thread', side_effect=OSError('test resume failure')):
            with self.assertRaises(ValueError):
                self.manager.start(revision, 'main.py')
        self.assertFalse(sentinel.exists())
        self.assertIsNotNone(children[-1].poll())
        self.assertTrue(all(stream.closed for stream in (children[-1].stdin, children[-1].stdout, children[-1].stderr)))

    @unittest.skipUnless(os.name == 'nt', 'Windows frozen DLL directory contract')
    def test_frozen_dll_restore_failure_cleans_suspended_child(self):
        real_popen = runtime_process.subprocess.Popen
        children = []

        def popen(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            return child

        kernel = Mock()
        kernel.GetDllDirectoryW.return_value = 0
        kernel.SetDllDirectoryW.side_effect = [1, 0]
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(runtime_process.ctypes, 'WinDLL', return_value=kernel), \
                patch.object(runtime_process.subprocess, 'Popen', side_effect=popen):
            with self.assertRaises(OSError):
                runtime_process.spawn_owned([sys.executable, '-I', '-S', '-c', 'print("must not run")'],
                                            cwd=str(self.root), env={})
        self.assertEqual(1, len(children))
        self.assertIsNotNone(children[0].poll())
        self.assertTrue(all(stream.closed for stream in (children[0].stdin, children[0].stdout, children[0].stderr)))

    def test_provider_environment_is_not_forwarded_or_output_persisted(self):
        revision = self.imported({'main.py': 'import os\nprint(os.environ.get("OPENAI_API_KEY"))\nprint("output-session-only-9981")\n'})
        # patch.dict(os.environ) clears/restores the *whole* environment. On
        # Windows that loses inherited empty GIT_CONFIG_VALUE_* entries in the
        # native child environment, even if os.environ still shows them.
        previous = os.environ.get('OPENAI_API_KEY')
        try:
            os.environ['OPENAI_API_KEY'] = 'synthetic-do-not-forward'
            result = self.done(self.manager.start(revision, 'main.py'))
        finally:
            if previous is None:
                os.environ.pop('OPENAI_API_KEY', None)
            else:
                os.environ['OPENAI_API_KEY'] = previous
        self.assertEqual('succeeded', result['status'])
        self.assertEqual('None', result['stdout'].splitlines()[0])
        self.assertNotIn('synthetic-do-not-forward', result['stdout'])
        self.assertNotIn('stdout', json.dumps(self.workspace.store.list_jobs(10)))
        self.assertIn('compile_python_version', self.manager.runtime_info())

    def test_local_cwd_resources_and_raw_values_without_copy(self):
        project = self.root / 'local-project'
        project.mkdir()
        (project / 'resource.txt').write_text('local resource', encoding='utf-8')
        content = 'from pathlib import Path\nPASSWORD = "synthetic-local-value"\nprint(Path("resource.txt").read_text())\nprint(Path(__file__).resolve())\nprint(PASSWORD)\n'
        (project / 'main.py').write_text(content, encoding='utf-8')
        revision = self.finish_job(self.workspace.import_folder('Local fixture', str(project)))['revision_id']
        result = self.done(self.manager.start(revision, 'main.py'))
        self.assertEqual('succeeded', result['status'], result)
        self.assertEqual('local_folder', result['source_mode'])
        self.assertEqual(str(project), result['cwd'])
        self.assertIn('local resource', result['stdout'])
        self.assertIn(str(project / 'main.py'), result['stdout'])
        self.assertIn('synthetic-local-value', result['stdout'])
        self.assertEqual(content, (project / 'main.py').read_text(encoding='utf-8'))
        self.assertFalse((project / '__pycache__').exists())

    def test_live_output_failure_and_bounded_output(self):
        revision = self.imported({'main.py': 'import time,sys\nprint("ready", flush=True)\ntime.sleep(.4)\nprint("error", file=sys.stderr)\nsys.exit(7)\n'})
        identifier = self.manager.start(revision, 'main.py')
        for _ in range(100):
            result = self.manager.get(identifier)
            if 'ready' in result['stdout']:
                break
            time.sleep(.01)
        self.assertEqual('running', result['status'])
        result = self.done(identifier)
        self.assertEqual('failed', result['status'])
        self.assertEqual(7, result['exit_code'])
        self.assertIn('error', result['stderr'])
        revision = self.imported({'main.py': 'import sys\nprint("x" * 200000)\nprint("y" * 200000, file=sys.stderr)\n'})
        result = self.done(self.manager.start(revision, 'main.py'))
        self.assertEqual('succeeded', result['status'], result)
        self.assertTrue(result['truncated'])
        self.assertLessEqual(len(result['stdout'].encode()), MAX_OUTPUT_BYTES)
        self.assertLessEqual(len(result['stderr'].encode()), MAX_OUTPUT_BYTES)

    def test_timeout_and_stop_kill_descendants_and_concurrent_run_is_rejected(self):
        source = 'import subprocess,sys,time\nchild = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time;time.sleep(60)"])\nprint(child.pid, flush=True)\ntime.sleep(60)\n'
        revision = self.imported({'main.py': source})
        for action in ('timeout', 'stop'):
            identifier = self.manager.start(revision, 'main.py', timeout_seconds=1 if action == 'timeout' else 30)
            with self.assertRaises(ValueError):
                self.manager.start(revision, 'main.py')
            for _ in range(100):
                current = self.manager.get(identifier)
                if current['stdout'].strip():
                    break
                time.sleep(.01)
            child_pid = int(current['stdout'].strip())
            self.assertTrue(process_alive(child_pid))
            listed = self.manager.list_runs()
            self.assertEqual(identifier, listed['active_id'])
            self.assertTrue(listed['runs'][0]['project_id'])
            result = self.manager.stop(identifier) if action == 'stop' else self.done(identifier)
            self.assertEqual('cancelled' if action == 'stop' else 'timed_out', result['status'], result)
            self.assertFalse(process_alive(child_pid), 'descendant must not survive its managed tree')
            self.assertFalse(self.manager.has_active())
            self.assertFalse(Path(result['cwd']).exists())

    def test_normal_exit_also_reaps_background_descendants(self):
        source = 'import subprocess,sys\nchild = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time;time.sleep(60)"])\nprint(child.pid, flush=True)\n'
        revision = self.imported({'main.py': source})
        result = self.done(self.manager.start(revision, 'main.py'))
        self.assertEqual('succeeded', result['status'], result)
        self.assertFalse(process_alive(int(result['stdout'].strip())))

    @unittest.skipUnless(os.name == 'nt', 'Windows venv redirector regression')
    def test_external_venv_redirector_and_grandchild_are_owned(self):
        interpreter = Path(__file__).resolve().parents[1] / '.venv' / 'Scripts' / 'python.exe'
        if not interpreter.is_file():
            self.skipTest('Project Windows virtual environment not available')
        inner = 'import os,subprocess,sys,time,json; p=subprocess.Popen([sys.executable,"-I","-S","-c","import time;time.sleep(60)"]); print(json.dumps([os.getpid(),p.pid]),flush=True); time.sleep(60)'
        source = ('import subprocess,sys,json,time\n'
                  f'p=subprocess.Popen([sys.executable,"-I","-S","-c",{inner!r}],stdout=subprocess.PIPE,text=True)\n'
                  'print(json.dumps([p.pid,*json.loads(p.stdout.readline())]),flush=True)\ntime.sleep(60)\n')
        revision = self.imported({'main.py': source})
        identifier = self.manager.start(revision, 'main.py', interpreter_path=str(interpreter))
        for _ in range(300):
            snapshot = self.manager.get(identifier)
            if snapshot['stdout'].strip():
                break
            time.sleep(.01)
        pids = json.loads(snapshot['stdout'])
        self.assertTrue(all(process_alive(pid) for pid in pids))
        result = self.manager.stop(identifier)
        self.assertEqual('cancelled', result['status'], result)
        self.assertTrue(all(not process_alive(pid) for pid in pids), 'venv launcher, interpreter and grandchild must all stop')

    def test_close_stops_active_and_cleans_workspace_copy(self):
        revision = self.imported({'main.py': 'import time\nprint("started", flush=True)\ntime.sleep(60)\n'})
        identifier = self.manager.start(revision, 'main.py')
        self.manager.close()
        result = self.manager.get(identifier)
        self.assertEqual('cancelled', result['status'])
        self.assertFalse(Path(result['cwd']).exists())
        with self.assertRaises(ValueError):
            self.manager.start(revision, 'main.py')

    def test_paths_interpreters_limits_and_external_python(self):
        revision = self.imported({'main.py': 'print("ok")\n'})
        for entry in ('../main.py', 'C:/main.py', '/main.py', 'main.py:stream', 'absent.py'):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.manager.start(revision, entry)
        for interpreter in ('python.exe', 'cmd.exe /c whoami', str(self.root / 'missing.exe'),
                            os.path.join(os.environ.get('SYSTEMROOT', 'C:\\Windows'), 'System32', 'cmd.exe')):
            with self.subTest(interpreter=interpreter), self.assertRaises(ValueError):
                self.manager.start(revision, 'main.py', interpreter_path=interpreter)
        for options in ({'args': ['x']*33}, {'stdin': 'x'*65537}, {'timeout_seconds': 301}, {'timeout_seconds': float('nan')}):
            with self.subTest(options=list(options)), self.assertRaises(ValueError):
                self.manager.start(revision, 'main.py', **options)
        if os.name == 'nt':
            result = self.done(self.manager.start(revision, 'main.py', interpreter_path=sys.executable))
            self.assertEqual('succeeded', result['status'], result)

    def test_invalid_python_and_local_external_edits_do_not_run(self):
        revision = self.imported({'main.py': 'return 1\n'})
        self.assertEqual('failed', self.manager.compile(revision)['status'])
        with self.assertRaises(ValueError):
            self.manager.start(revision, 'main.py')
        project = self.root / 'changed-project'
        project.mkdir()
        target = project / 'main.py'
        target.write_text('print(1)\n', encoding='utf-8')
        revision = self.finish_job(self.workspace.import_folder('Local change', str(project)))['revision_id']
        target.write_text('print(2)\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.manager.start(revision, 'main.py')


class ExecutionHttpTests(unittest.TestCase):
    def test_auth_recovery_and_shutdown_guard(self):
        with tempfile.TemporaryDirectory(prefix='reviewdesk-execution-http-') as folder:
            root = Path(folder)
            web = root / 'web'
            web.mkdir()
            (web / 'index.html').write_text('test', encoding='utf-8')
            with patch('reviewdesk.storage.CredentialStore.get_key', return_value=''):
                app = create_app(root / 'data', web, shutdown=lambda: None)
                with TestClient(app, base_url='http://127.0.0.1') as client:
                    headers = {'X-ReviewDesk-Token': client.get('/api/bootstrap').json()['token']}
                    self.assertEqual(403, client.get('/api/execution/runs').status_code)
                    workspace = app.state.workspace
                    job_id = workspace.import_files('HTTP fixture', [{'path': 'main.py', 'content': 'import time\ntime.sleep(60)\n'}])
                    for _ in range(1000):
                        job = workspace.store.get_job(job_id)
                        if job['status'] not in {'queued', 'running'}:
                            break
                        time.sleep(.01)
                    self.assertEqual('succeeded', job['status'], job)
                    revision = job['result']['revision_id']
                    self.assertEqual(200, client.post('/api/execution/compile', json={'revision_id': revision}, headers=headers).status_code)
                    response = client.post('/api/execution/start', json={'revision_id': revision, 'entry_path': 'main.py'}, headers=headers)
                    self.assertEqual(200, response.status_code, response.text)
                    identifier = response.json()['run_id']
                    listing = client.get('/api/execution/runs', headers=headers).json()
                    self.assertEqual(identifier, listing['active_id'])
                    rejected = client.post('/api/shutdown', json={}, headers=headers)
                    self.assertEqual(400, rejected.status_code)
                    self.assertIn('仍在运行', rejected.json()['detail'])
                    stopped = client.post('/api/execution/runs/' + identifier + '/stop', json={}, headers=headers)
                    self.assertEqual(200, stopped.status_code, stopped.text)
                    self.assertEqual('cancelled', stopped.json()['status'])
                    self.assertFalse(client.get('/api/bootstrap').json()['execution_active'])


if __name__ == '__main__':
    unittest.main()
