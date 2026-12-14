"""Windows Python GUI sources participate in the same bounded flows as .py files."""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from reviewdesk import (
    generation_workflow,
    intent_precompile,
    module_manager,
    ruff_adapter,
    ty_adapter,
)
from reviewdesk.acceptance import confirm_suite
from reviewdesk.acceptance_runner import run_cases
from reviewdesk.analysis import MAX_FILE_BYTES, scan_project
from reviewdesk.git_review import LocalGit
from reviewdesk.models import Usage
from reviewdesk.project_insights import architecture
from reviewdesk.project_sources import prepare_uploaded_sources
from reviewdesk.workbench import Workbench


class DesktopPywTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "临时项目"
        self.folder.mkdir()
        self.enterContext(patch("reviewdesk.storage.CredentialStore.get_key", return_value=""))
        network = self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline")))
        self.addCleanup(network.assert_not_called)
        self.work = Workbench(self.root / "data")
        self.addCleanup(self.work.close)

    def finish(self, identifier):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = self.work.store.get_job(identifier)
            if job["status"] not in {"queued", "running"}:
                self.assertEqual("succeeded", job["status"], job)
                return job["result"]
            time.sleep(.01)
        self.fail("Temporary Workbench job timed out")

    def write(self, files):
        for name, content in files.items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode("utf-8"))

    def import_folder(self):
        return self.finish(self.work.import_folder("pyw", str(self.folder)))["revision_id"]

    def test_folder_upload_and_git_filter_sensitive_files_stubs_and_resources(self):
        keep = {"main.py", "views/入口.PYW", "views/build/__init__.pyw", "views/build/window.pyw"}
        omit = {"main.pyi", "file.pyw.txt", "ui.png", "build/skip.pyw", "site-packages/lib.pyw",
                "API_KEYS.PYW", "credentials.pyw", "config/secret_user.pyw", "config/secrets.pyw"}
        files = dict.fromkeys(keep | omit, "value = 1\n")
        files["binary.pyw"] = "a\x00b"
        files["large.pyw"] = "#" * (MAX_FILE_BYTES + 1)
        self.write(files)
        scanned = scan_project(self.folder)
        self.assertEqual(keep, {item.path for item in scanned.files})
        self.assertIn("views.入口", [node.label for node in scanned.nodes])
        sources, notes = prepare_uploaded_sources(
            [{"path": path, "content": value} for path, value in files.items()], language="Python")
        self.assertEqual(keep, {item.path for item in sources})
        self.assertIn("敏感配置文件", str(notes))
        self.assertIn("256 KiB", str(notes))
        if shutil.which("git"):
            env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

            def git(*args):
                return subprocess.check_output(["git", "-c", "core.hooksPath=" + os.devnull, *args],
                                               cwd=self.folder, env=env, text=True, timeout=10).strip()

            git("init", "-q")
            git("add", "-f", ".")
            sources, _, hashes = LocalGit(str(self.folder)).sources(git("write-tree"))
            self.assertEqual(keep, {item.path for item in sources})
            self.assertEqual(keep, set(hashes))

    def test_same_stem_preserves_both_files_and_resolves_import_to_py(self):
        self.write({"main.pyw": "from helper import run\nprint(run())\n",
                    "helper.py": "def run(): return 1\n", "helper.pyw": "def run(): return 2\n"})
        result = scan_project(self.folder)
        self.assertEqual(["helper.py::run"], [edge.target for edge in result.edges if edge.kind == "calls"])
        revision = self.import_folder()
        graph = architecture(self.work, revision)
        self.assertEqual({"main.pyw", "helper.py", "helper.pyw"}, {n["path"] for n in graph["nodes"]})
        self.assertEqual([{"source": "main.pyw", "target": "helper.py", "calls": 1, "imports": 1}], graph["edges"])
        sample = {"path": "main.pyw", "mode": "stdio", "function": "", "input": "", "expected": "1"}
        self.assertTrue(run_cases(self.work, revision, [sample])[0]["passed"])

    def test_local_edit_keeps_encoding_and_guards_version_and_disk(self):
        source = self.folder / "界面.pyw"
        text = "# coding: gbk\r\nlabel = '你好'\r\n"
        source.write_bytes(text.encode("gbk"))
        self.write({"other.py": "pass\n", "main.pyi": "invalid syntax !", "notes.txt": "No changes"})
        revision = self.import_folder()
        opened = self.work.open_editor(revision, source.name)
        self.assertEqual(text, opened["content"])
        draft = {**opened, "content": "return 1\n"}
        result = self.work.execution().compile(revision, [draft])
        self.assertEqual(2, result["files_checked"])
        self.assertEqual(source.name, result["diagnostics"][0]["path"])
        updated = text.replace("你好", "再见")
        saved = self.finish(self.work.save_editor({**opened, "content": updated}))
        self.assertEqual(updated.encode("gbk"), source.read_bytes())
        self.assertTrue(self.work.execution().compile(saved["revision_id"])["ok"])
        self.assertEqual("No changes", (self.folder / "notes.txt").read_text(encoding="utf-8"))
        with self.assertRaisesRegex(ValueError, "历史版本"):
            self.work.open_editor(revision, source.name)
        latest = self.work.open_editor(saved["revision_id"], source.name)
        source.write_bytes(b"external = True\n")
        with self.assertRaisesRegex(ValueError, "外部修改"):
            self.work.save_editor({**latest, "content": "pass\n"})
        self.assertEqual(b"external = True\n", source.read_bytes())

    def test_module_append_and_acceptance_keep_exact_pyw_module_name(self):
        revision = self.finish(self.work.import_files("上传", [
            {"path": "helper.py", "content": "VALUE = 21\n"}, {"path": "types.pyi", "content": "def stub("}
        ]))["revision_id"]
        module = self.root / "window.pyw"
        module.write_text("from helper import VALUE\n"
                          "def name(): return __name__\n"
                          "if __name__ == '__main__': print(VALUE * 2)\n", encoding="utf-8")
        self.assertEqual("views.window", module_manager.module_name("views/window.pyw"))
        self.assertFalse(module_manager.module_name("views/window.pyi"))
        revision = self.finish(self.work.append_files(revision, module_manager.read_modules([str(module)])))["revision_id"]
        snapshot = self.work.get_revision(revision)
        self.assertEqual({"window.pyw", "helper.py"}, {s["path"] for s in snapshot["sources"]})
        self.assertIn("window.name", [s["qualified_name"] for s in snapshot["program"]["symbols"]])
        for path in ("types.pyi", "../escape.pyw", "CON.pyw", "credentials.pyw"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.work.append_files(revision, [{"path": path, "content_base64": ""}])
        cases = [
            {"mode": "function", "path": "window.pyw", "function": "name", "input": "[]", "expected": "window"},
            {"mode": "stdio", "path": "window.pyw", "function": "", "input": "", "expected": "42"},
        ]
        suite = confirm_suite(self.work, revision_id=revision, cases=cases)
        results = run_cases(self.work, revision, suite["cases"])
        self.assertEqual([True, True], [r["passed"] for r in results], results)

    def test_generation_updates_pyw_creates_pyw_and_preserves_unrelated_resources(self):
        old = "## 读取 view.pyw 的 VALUE 并打印 ##\n"
        self.write({"main.pyw": old, "view.pyw": "VALUE = 42\n", "ignored.pyi": "## 外部资源 ##\n"})
        revision = self.import_folder()
        self.assertEqual("blocked", self.work.execution().compile(revision)["status"])
        preview = generation_workflow.preview_generation(self.work, revision_id=revision, active_path="main.pyw")
        self.assertEqual(["main.pyw"], [r["path"] for r in preview["requirements"]])
        self.assertIn("view.pyw", [r["path"] for r in preview["plan"]["files"]])
        replacement = "from view import VALUE\nprint(VALUE)\n"
        reply = {"summary": "打印结果", "edits": [
            {"path": "main.pyw", "old": old, "new": replacement, "reason": "读取数据"},
            {"path": "other.pyw", "action": "create", "old": "", "new": "x = 1\n", "reason": "新建模块"},
        ]}
        self.work.set_key("offline-only", False)
        with patch("reviewdesk.api.DeepSeekClient.complete", return_value=(reply, Usage())):
            proposal = self.finish(generation_workflow.start_generation(self.work, preview["preview_id"]))
        self.assertEqual(old, (self.folder / "main.pyw").read_text(encoding="utf-8"))
        result = self.finish(generation_workflow.apply_generation(self.work, proposal["proposal_id"], revision))
        self.assertEqual(["other.pyw"], result["created_paths"])
        self.assertEqual(replacement, (self.folder / "main.pyw").read_text(encoding="utf-8"))
        self.assertEqual("## 外部资源 ##\n", (self.folder / "ignored.pyi").read_text(encoding="utf-8"))
        self.assertEqual(3, self.work.execution().compile(result["revision_id"])["files_checked"])

    def test_generation_respects_source_and_creation_boundaries(self):
        files = {"main.pyw": "value = 1\n"}
        for name in ("main.pyi", "file.pyw.exe", "build/skip.pyw", "secrets.pyw", "MAIN.PYW", "../new.pyw"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                intent_precompile.make_proposal(files, {"summary": "x", "edits": [
                    {"path": name, "action": "create", "old": "", "new": "x = 1\n", "reason": "x"}]})
        with self.assertRaises(intent_precompile.ProposalCompileError):
            intent_precompile.make_proposal(files, {"summary": "x", "edits": [
                {"path": "main.pyw", "old": "value = 1", "new": "return 1", "reason": "x"}]})

    def test_static_tools_return_original_pyw_locations(self):
        files = {"入口.pyw": "print(missing)\n", "folder/other.PYW": "print(missing)\n"}
        for adapter, executable, rule in ((ruff_adapter, ruff_adapter.ruff_executable(), "F821"),
                                          (ty_adapter, ty_adapter.ty_executable(), "unresolved-reference")):
            with self.subTest(rule=rule):
                if not executable:
                    self.skipTest("Optional checker unavailable")
                findings, warnings = adapter.diagnose(files)
                self.assertFalse(warnings)
                self.assertEqual(set(files), {r["path"] for r in findings if r["code"] == rule and r["line"] == 1})
