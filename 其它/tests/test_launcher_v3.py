"""Launcher version handoff with isolated metadata; never touches a real user server."""

from contextlib import ExitStack
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error

from reviewdesk.workbench import APP_VERSION, BUILD_ID

LAUNCHER = Path(__file__).resolve().parents[2] / "前端功能" / "workbench.py"
spec = importlib.util.spec_from_file_location("reviewdesk_launcher_test_module", LAUNCHER)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class ImmediateThread:
    """The fake server is already started; complete its browser-free startup callback."""
    def __init__(self, target, **kwargs):
        self.target = target

    def start(self):
        self.target()


class LauncherHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "workbench-instance.json").write_text(json.dumps({"port": 45678}), encoding="utf-8")
        self.stack = ExitStack()
        self.stack.enter_context(patch.object(sys, "argv", [str(LAUNCHER), "--data-dir", str(self.root), "--no-browser"]))
        self.stack.enter_context(patch.object(launcher.logging, "basicConfig"))
        self.stack.enter_context(patch.object(launcher.time, "sleep"))
        self.stack.enter_context(patch.object(launcher.threading, "Thread", ImmediateThread))
        self.socket = self.stack.enter_context(patch.object(launcher.socket, "socket"))
        self.socket.return_value.getsockname.return_value = ("127.0.0.1", 45679)
        self.create_app = self.stack.enter_context(patch("reviewdesk.web_api.create_app"))
        self.server = Mock(started=True, should_exit=False)
        self.stack.enter_context(patch("uvicorn.Server", return_value=self.server))
        self.stack.enter_context(patch("uvicorn.Config"))
        self.browser = self.stack.enter_context(patch.object(launcher.webbrowser, "open"))
        self.request = self.stack.enter_context(patch.object(launcher, "_json_request"))
        self.acquire = self.stack.enter_context(patch.object(launcher, "_try_instance_lock"))
        self.lock = io.BytesIO(b"0")

    def tearDown(self):
        self.stack.close()
        self.lock.close()
        self.temp.cleanup()

    def bootstrap(self, **values):
        return {"application": "ReviewDesk", "version": APP_VERSION, "build_id": BUILD_ID,
                "token": "test-session-token"} | values

    def test_same_build_reuses_existing_process_without_new_server(self):
        self.acquire.side_effect = [None, None]
        self.request.return_value = self.bootstrap()
        self.assertEqual(launcher.main(), 0)
        self.request.assert_called_once_with("http://127.0.0.1:45678/api/bootstrap")
        self.create_app.assert_not_called()
        self.socket.assert_not_called()
        self.browser.assert_not_called()

    def test_older_idle_build_shuts_down_authenticates_and_waits_for_lock(self):
        self.acquire.side_effect = [None, None, None, self.lock]
        self.request.side_effect = [self.bootstrap(version="0.2.0", build_id="old"), {"jobs": []}, {"ok": True}]
        self.assertEqual(launcher.main(), 0)
        self.assertEqual(self.request.call_args_list[1].args, ("http://127.0.0.1:45678/api/jobs", "test-session-token"))
        self.assertEqual(self.request.call_args_list[2].args, ("http://127.0.0.1:45678/api/shutdown", "test-session-token", {}))
        self.create_app.assert_called_once()
        self.server.run.assert_called_once()
        self.assertTrue(self.lock.closed)

    def test_same_version_different_build_also_replaces_idle_instance(self):
        self.acquire.side_effect = [None, None, self.lock]
        self.request.side_effect = [self.bootstrap(build_id="20260901.1"), {"jobs": []}, {"ok": True}]
        self.assertEqual(launcher.main(), 0)
        self.assertTrue(any("shutdown" in call.args[0] for call in self.request.call_args_list))
        self.server.run.assert_called_once()

    def test_old_build_with_running_or_queued_jobs_keeps_its_process(self):
        for status in ("queued", "running"):
            with self.subTest(status=status):
                self.acquire.side_effect = [None, None]
                self.request.side_effect = [self.bootstrap(version="0.2.0", build_id="old"), {"jobs": [{"status": status}]}]
                self.request.reset_mock()
                with self.assertRaisesRegex(RuntimeError, "仍有任务"):
                    launcher.main()
                self.assertFalse(any("shutdown" in call.args[0] for call in self.request.call_args_list))
                self.create_app.assert_not_called()

    def test_old_process_exits_and_removes_metadata_after_first_lock_attempt(self):
        (self.root / "workbench-instance.json").unlink()
        self.acquire.side_effect = [None, self.lock]
        self.assertEqual(launcher.main(), 0)
        self.request.assert_not_called()
        self.server.run.assert_called_once()

    def test_job_starting_between_check_and_shutdown_prevents_replacement(self):
        self.acquire.return_value = None
        self.request.side_effect = [
            self.bootstrap(version="0.2.0", build_id="old"), {"jobs": []},
            urllib.error.HTTPError("http://127.0.0.1:45678/api/shutdown", 400, "task started", {}, None),
            self.bootstrap(version="0.2.0", build_id="old"), {"jobs": [{"status": "running"}]}]
        with self.assertRaisesRegex(RuntimeError, "仍有任务"):
            launcher.main()
        self.create_app.assert_not_called()
        self.server.run.assert_not_called()

    def test_shutdown_without_released_lock_never_starts_second_server(self):
        self.acquire.return_value = None
        self.request.side_effect = [self.bootstrap(version="0.2.0", build_id="old"), {"jobs": []}, {"ok": True}]
        with patch.object(launcher.time, "monotonic", side_effect=[0, 16]), self.assertRaisesRegex(RuntimeError, "尚未退出"):
            launcher.main()
        self.create_app.assert_not_called()
        self.server.run.assert_not_called()


class RealProcessLockTests(unittest.TestCase):
    def test_only_one_process_holds_lock_and_it_is_reusable_after_exit(self):
        script = ("import importlib.util,sys; from pathlib import Path; "
                  "s=importlib.util.spec_from_file_location('launcher',sys.argv[1]); "
                  "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                  "lock=m._try_instance_lock(Path(sys.argv[2])); "
                  "print('held' if lock else 'failed',flush=True); sys.stdin.readline(); lock.close()")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "isolated.lock"
            child = subprocess.Popen([sys.executable, "-c", script, str(LAUNCHER), str(path)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            try:
                self.assertEqual(child.stdout.readline().strip(), "held")
                self.assertIsNone(launcher._try_instance_lock(path))
                child.communicate("release\n", timeout=5)
                self.assertEqual(child.returncode, 0)
                acquired = launcher._try_instance_lock(path)
                self.assertIsNotNone(acquired)
                acquired.close()
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
