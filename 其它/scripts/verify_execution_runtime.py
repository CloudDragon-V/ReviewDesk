"""Verify a frozen loopback app using new, synthetic Python projects only."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        raise RuntimeError('This loopback verification does not follow redirects.')


def alive(pid):
    """Query only PIDs emitted by our constructed fixture, without killing by PID."""
    if os.name != 'nt':
        raise RuntimeError('This frozen process-tree acceptance requires Windows.')
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # The PID no longer exists.
            return False
        raise OSError(error, 'Cannot verify fixture process lifetime.')
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise OSError(ctypes.get_last_error(), 'Cannot read fixture process exit code.')
        return code.value == 259
    finally:
        kernel.CloseHandle(handle)


def fixture_sources():
    main = '''import csv, io, json, math, os, sqlite3, ssl, subprocess, sys
from urllib.parse import urlsplit
from helper import value
connection = sqlite3.connect(':memory:')
number = connection.execute('select 42').fetchone()[0]
connection.close()
child = subprocess.check_output([sys.executable, '-I', '-S', '-B', '-c', 'print(6*7)'], text=True).strip()
print(json.dumps({'multifile': value, 'sqlite': number, 'csv': list(csv.reader(io.StringIO('a,b\\n1,2\\n'))),
 'math': math.isqrt(1764), 'urllib_host': urlsplit('https://fixture.invalid/path').hostname,
 'ssl_available': bool(ssl.OPENSSL_VERSION), 'subprocess': child, 'interpreter': sys.executable,
 'prefix': sys.prefix, 'pid': os.getpid(), 'cwd': os.getcwd(), 'path_env': os.environ.get('PATH', ''),
 'site_paths': [p for p in sys.path if p.endswith('site-packages')],
 'provider_environment_names': [k for k in ('OPENAI_API_KEY','DEEPSEEK_API_KEY') if k in os.environ]}, ensure_ascii=False), flush=True)
'''
    grandchild = 'import os,time; print(os.getpid(),flush=True); time.sleep(60)'
    child = ('import json,os,subprocess,sys,time\n'
             f'p=subprocess.Popen([sys.executable,"-I","-S","-B","-c",{grandchild!r}],stdout=subprocess.PIPE,text=True)\n'
             'print(json.dumps({"child_actual_pid":os.getpid(),"grandchild_launcher_pid":p.pid,"grandchild_actual_pid":int(p.stdout.readline())}),flush=True)\n'
             'time.sleep(60)\n')
    tree = ('import json,os,subprocess,sys,time\n'
            f'p=subprocess.Popen([sys.executable,"-I","-S","-B","-c",{child!r}],stdout=subprocess.PIPE,text=True)\n'
            'info=json.loads(p.stdout.readline())\n'
            'print(json.dumps({"entry_pid":os.getpid(),"child_launcher_pid":p.pid,**info}),flush=True)\n'
            'if "exit" not in sys.argv[1:]: time.sleep(60)\n')
    return {'pkg/main.py': main, 'helper.py': 'value = "frozen multi-file fixture"\n', 'tree.py': tree}


class Verification:
    def __init__(self, url, output, venv, expected_version):
        address = urllib.parse.urlsplit(url)
        if (address.scheme != 'http' or address.hostname not in {'127.0.0.1', 'localhost', '::1'}
                or address.username or address.password or address.query or address.fragment
                or address.path not in {'', '/'}):
            raise ValueError('Use an isolated loopback HTTP service URL without credentials.')
        self.url = url.rstrip('/')
        self.output = output.resolve()
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.venv, self.expected_version = venv.resolve(), expected_version
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.token = None
        self.owned = set()
        self.evidence = {'passed': False, 'url': self.url, 'checked_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                         'driver': sys.executable, 'cases': [], 'api_routes': [], 'no_paid_api': True}

    def api(self, path, body=None):
        if not (path in {'/bootstrap', '/import'} or path.startswith(('/jobs/', '/execution/'))):
            raise AssertionError('Only fixture import and local execution endpoints are allowed.')
        headers = {'Content-Type': 'application/json'}
        if self.token:
            headers['X-ReviewDesk-Token'] = self.token
        method = 'POST' if body is not None else 'GET'
        self.evidence['api_routes'].append({'method': method, 'path': path})
        data = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
        request = urllib.request.Request(self.url + '/api' + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read()).get('detail', 'request rejected')
            finally:
                error.close()
            raise RuntimeError(f'Local API {path} returned {error.code}: {detail}') from None

    def wait_job(self, identifier):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            job = self.api('/jobs/' + identifier)
            if job['status'] not in {'queued', 'running'}:
                assert job['status'] == 'succeeded', job.get('error') or job['status']
                return job['result']
            time.sleep(.05)
        raise AssertionError('Fixture import did not finish.')

    def start(self, entry, *, custom=False, args=None, timeout=15):
        body = {'revision_id': self.revision, 'entry_path': entry, 'timeout_seconds': timeout,
                'args': args or [], 'interpreter_path': str(self.venv) if custom else ''}
        identifier = self.api('/execution/start', body)['run_id']
        self.owned.add(identifier)
        return identifier

    def wait_run(self, identifier, *, output=False, timeout=25):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.api('/execution/runs/' + identifier)
            if output and result['stdout'].strip():
                return result
            if result['status'] != 'running':
                if output and not result['stdout'].strip():
                    raise AssertionError('Fixture exited before emitting process evidence: ' + result['stderr'])
                return result
            time.sleep(.05)
        raise AssertionError('Fixture run did not reach the requested state.')

    @staticmethod
    def parsed_stdout(result):
        assert not result['truncated'], 'The bounded fixture must not truncate output.'
        return json.loads(result['stdout'].strip())

    def check_stdlib(self, custom=False):
        identifier = self.start('pkg/main.py', custom=custom)
        result = self.wait_run(identifier)
        assert result['status'] == 'succeeded' and result['exit_code'] == 0, result['stderr']
        data = self.parsed_stdout(result)
        assert data['multifile'] == 'frozen multi-file fixture'
        assert data['sqlite'] == data['math'] == 42 and data['subprocess'] == '42'
        assert data['csv'] == [['a', 'b'], ['1', '2']]
        assert data['urllib_host'] == 'fixture.invalid' and data['ssl_available']
        assert data['provider_environment_names'] == []
        expected = self.venv if custom else self.builtin
        assert Path(data['interpreter']).resolve() == expected.resolve()
        assert Path(result['interpreter']).resolve() == expected.resolve()
        assert data['site_paths'] if custom else not data['site_paths']
        allowed = {os.path.normcase(os.path.join(os.environ['SYSTEMROOT'], 'System32')),
                   os.path.normcase(os.environ['SYSTEMROOT'])}
        actual = {os.path.normcase(p.rstrip('\\/')) for p in data['path_env'].split(os.pathsep) if p}
        assert actual <= allowed, 'The frozen service must start with Windows-only PATH.'
        assert not Path(result['cwd']).exists(), 'Uploaded fixture copy was not cleaned.'
        assert not alive(data['pid'])
        self.evidence['cases'].append({'case': 'custom_venv_stdlib' if custom else 'builtin_stdlib',
            'status': result['status'], 'exit_code': result['exit_code'], 'interpreter': result['interpreter'],
            'pid': data['pid'], 'pid_dead': True, 'copy_cleaned': True,
            'stdlib_and_subprocess': True, 'multifile': True, 'site_paths': data['site_paths'],
            'path_env': data['path_env']})

    def check_tree(self, action, custom=False):
        identifier = self.start('tree.py', custom=custom, args=['exit'] if action == 'entry_exit' else [],
                                timeout=4 if action == 'timeout' else 20)
        ready = self.wait_run(identifier, output=True)
        pids = self.parsed_stdout(ready)
        assert set(pids) == {'entry_pid', 'child_launcher_pid', 'child_actual_pid',
                             'grandchild_launcher_pid', 'grandchild_actual_pid'}
        if action == 'stop':
            assert ready['status'] == 'running'
            assert all(alive(pid) for pid in pids.values())
            listing = self.api('/execution/runs')
            assert listing['active_id'] == identifier
            assert listing['runs'][0]['project_id'] == self.project
            result = self.api('/execution/runs/' + identifier + '/stop', {})
            if result['status'] == 'running':
                result = self.wait_run(identifier)
        else:
            result = self.wait_run(identifier)
        expected = {'stop': 'cancelled', 'timeout': 'timed_out', 'entry_exit': 'succeeded'}[action]
        assert result['status'] == expected, result['message']
        dead = {key: not alive(pid) for key, pid in pids.items()}
        assert all(dead.values()), f'Owned fixture processes survived: {dead}'
        assert not Path(result['cwd']).exists(), 'Uploaded fixture copy was not cleaned.'
        self.evidence['cases'].append({'case': ('custom_venv_' if custom else 'builtin_') + action,
            'status': result['status'], 'exit_code': result['exit_code'], 'interpreter': result['interpreter'],
            'pids': pids, 'pids_dead': dead, 'copy_cleaned': True, 'elapsed_seconds': result['elapsed_seconds']})

    def run(self):
        try:
            bootstrap = self.api('/bootstrap')
            assert bootstrap['application'] == 'ReviewDesk'
            assert not self.expected_version or bootstrap['version'] == self.expected_version
            self.token = bootstrap['token']
            self.evidence.update({key: bootstrap[key] for key in ('application', 'version', 'build_id')})
            existing = self.api('/execution/runs')
            assert existing['active_id'] is None, 'Do not interfere with an existing program.'
            runtime = self.api('/execution/runtime')
            assert runtime['builtin']['available']
            self.builtin = Path(runtime['builtin']['path'])
            assert self.builtin.is_file() and 'python-runtime' in self.builtin.parts
            assert self.venv.is_absolute() and self.venv.is_file()
            self.evidence['runtime'] = runtime
            imported = self.api('/import', {'project_name': 'Frozen execution fixture ' + uuid4().hex[:8],
                'new_project': True, 'files': [{'path': path, 'content': content} for path, content in fixture_sources().items()]})
            result = self.wait_job(imported['job_id'])
            self.revision, self.project = result['revision_id'], result['project_id']
            self.evidence.update({'project_id': self.project, 'revision_id': self.revision})
            compiled = self.api('/execution/compile', {'revision_id': self.revision})
            assert compiled['status'] == 'passed' and compiled['ok']
            self.check_stdlib()
            for action in ('stop', 'timeout', 'entry_exit'):
                self.check_tree(action)
            self.check_stdlib(custom=True)
            self.check_tree('stop', custom=True)
            assert self.api('/execution/runs')['active_id'] is None
            self.evidence['passed'] = True
        except Exception as error:
            self.evidence['error'] = f'{type(error).__name__}: {error}'
            raise
        finally:
            if self.token:
                active = self.api('/execution/runs')['active_id']
                if active in self.owned:
                    self.evidence['failure_cleanup'] = self.api('/execution/runs/' + active + '/stop', {})['status']
            self.output.write_text(json.dumps(self.evidence, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--venv', type=Path, default=Path(__file__).resolve().parents[1] / '.venv/Scripts/python.exe')
    parser.add_argument('--expected-version', default='0.6.0')
    arguments = parser.parse_args()
    Verification(arguments.url, arguments.output, arguments.venv, arguments.expected_version).run()
    print('FROZEN_EXECUTION_VERIFIED ' + str(arguments.output.resolve()))


if __name__ == '__main__':
    main()
