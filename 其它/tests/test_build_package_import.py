"""Regression coverage for business packages whose directory is named build."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from reviewdesk.analysis import MAX_FILE_BYTES, scan_project
from reviewdesk.git_review import LocalGit
from reviewdesk.project_sources import prepare_uploaded_sources
from reviewdesk.workbench import Workbench


class BuildPackageImportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, files):
        for item in files:
            target = self.project / item["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(item["content"].encode("utf-8"))

    def fixture(self):
        # The module precedes the marker deliberately: upload order is arbitrary.
        kept = ["main.py", "src/build/models.py", "src/build/__init__.py",
                "src/build/services/worker.py"]
        excluded = ["plain/build/generated.py", "artifact/build/lib/pkg/__init__.py",
                    "artifact/build/lib/pkg/model.py", "node_modules/build/__init__.py",
                    "node_modules/build/model.py", ".hidden/build/__init__.py",
                    ".hidden/build/model.py", "pkg.egg-info/build/__init__.py",
                    "pkg.egg-info/build/model.py", "src/build/dist/generated.py",
                    "src/build/build/generated.py", "src/build/secrets.py",
                    "src/dist/__init__.py", "src/dist/model.py"]
        return [{"path": path, "content": "VALUE = 1\n"} for path in kept + excluded], set(kept)

    def test_folder_and_upload_agree_without_unblocking_artifacts_or_ancestors(self):
        files, expected = self.fixture()
        self.write(files)
        actual = scan_project(self.project, analyze=False)
        self.assertEqual({source.path for source in actual.files}, expected)
        self.assertTrue(any("依赖" in note for note in actual.limitations))
        for input_files in (files, list(reversed(files))):
            for prefix in (None, "project"):
                with self.subTest(reversed=input_files is not files, prefix=prefix):
                    payload = [{**item, "path": f"project/{item['path']}"} for item in input_files] if prefix else input_files
                    sources, limits = prepare_uploaded_sources(payload, root_prefix=prefix)
                    self.assertEqual({source.path for source in sources}, expected)
                    self.assertTrue(any("依赖" in note for note in limits))

    def test_direct_marker_is_required_for_every_build_ancestor(self):
        files = [{"path": name, "content": "VALUE = 1\n"} for name in [
            "main.py", "build/generated.py", "build/nested/build/__init__.py",
            "build/nested/build/models.py", "business/build/__init__.py",
            "business/build/nested/build/__init__.py", "business/build/nested/build/models.py"]]
        expected = {"main.py", "business/build/__init__.py",
                    "business/build/nested/build/__init__.py", "business/build/nested/build/models.py"}
        self.write(files)
        self.assertEqual({s.path for s in scan_project(self.project, analyze=False).files}, expected)
        self.assertEqual({s.path for s in prepare_uploaded_sources(files)[0]}, expected)

    def test_init_named_directory_does_not_enable_a_package(self):
        self.write([{"path": "main.py", "content": "VALUE = 1\n"},
                    {"path": "build/model.py", "content": "VALUE = 2\n"}])
        (self.project / "build/__init__.py").mkdir()
        self.assertEqual([s.path for s in scan_project(self.project, analyze=False).files], ["main.py"])

    def test_linked_init_does_not_enable_a_package(self):
        self.write([{"path": "main.py", "content": "VALUE = 1\n"},
                    {"path": "build/model.py", "content": "VALUE = 2\n"}])
        marker = self.project / "build/__init__.py"
        try:
            marker.symlink_to(self.project / "main.py")
        except OSError as error:
            self.skipTest(f"Symbolic link creation unavailable: {error}")
        self.assertEqual([s.path for s in scan_project(self.project, analyze=False).files], ["main.py"])

    def test_package_admission_preserves_file_size_limit(self):
        files = [{"path": "build/__init__.py", "content": ""},
                 {"path": "build/models.py", "content": "VALUE = 1\n"},
                 {"path": "build/huge.py", "content": "#" * (MAX_FILE_BYTES + 1)}]
        self.write(files)
        for sources, limits in [(scan_project(self.project, analyze=False).files,
                                 scan_project(self.project, analyze=False).limitations),
                                prepare_uploaded_sources(files)]:
            self.assertEqual({s.path for s in sources}, {"build/__init__.py", "build/models.py"})
            self.assertTrue(any("256 KiB" in note for note in limits))

    def test_invalid_upload_marker_path_cannot_be_used_to_admit_sources(self):
        for path in ("build/../build/__init__.py", "/build/__init__.py", "build//__init__.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                prepare_uploaded_sources([{"path": "build/model.py", "content": "VALUE = 1"},
                                          {"path": path, "content": ""}])

    @unittest.skipUnless(shutil.which("git"), "Git is needed to verify commit objects")
    def test_git_objects_match_folder_and_reject_symlink_package_marker(self):
        files, expected = self.fixture()
        files.extend([{"path": "large_marker/build/__init__.py", "content": "#" * (MAX_FILE_BYTES + 1)},
                      {"path": "large_marker/build/models.py", "content": "VALUE = 1\n"}])
        expected.add("large_marker/build/models.py")
        self.write(files)
        folder = scan_project(self.project, analyze=False)
        upload, upload_limits = prepare_uploaded_sources(files)
        self.assertEqual({s.path for s in folder.files}, expected)
        self.assertEqual({s.path for s in upload}, expected)
        self.assertTrue(any("256 KiB" in note for note in folder.limitations))
        self.assertTrue(any("256 KiB" in note for note in upload_limits))

        def git(*args, input=None):
            return subprocess.check_output(
                ["git", "-C", str(self.project), *args], input=input,
                text=True, encoding="utf-8", stderr=subprocess.STDOUT).strip()

        git("init", "-q")
        git("config", "user.name", "ReviewDesk build fixture")
        git("config", "user.email", "fixture@example.invalid")
        git("add", "-f", ".")
        # Write a genuine Git symlink entry even on Windows without symlink rights.
        blob = git("hash-object", "-w", "--stdin", input="main.py")
        git("update-index", "--add", "--cacheinfo", f"120000,{blob},plain/build/__init__.py")
        git("-c", "core.hooksPath=", "commit", "-qm", "Build package import regression")
        local = LocalGit(str(self.project))
        sources, limits, hashes = local.sources(local.commit("HEAD"))
        self.assertEqual({source.path for source in sources}, expected)
        self.assertEqual(set(hashes), expected)
        self.assertTrue(any("超过大小上限" in note for note in limits))

    def test_refresh_adds_previously_filtered_package_and_preserves_old_snapshot(self):
        sentinel = self.root / "source-was-executed"
        code = f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('unexpected')\n"
        self.write([{"path": "main.py", "content": "VALUE = 1\n"},
                    {"path": "build/__init__.py", "content": code},
                    {"path": "build/models.py", "content": code}])
        old_snapshot = scan_project(self.project, analyze=False)
        old_snapshot.files = [source for source in old_snapshot.files if not source.path.startswith("build/")]
        workspace = Workbench(self.root / "data")

        def finish(identifier):
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                job = workspace.store.get_job(identifier)
                if job["status"] not in {"running", "queued"}:
                    self.assertEqual(job["status"], "succeeded", job)
                    return job["result"]
                time.sleep(.01)
            self.fail("Build package import timed out")

        try:
            with patch("reviewdesk.service.DeepSeekClient.complete", side_effect=AssertionError("No model calls")) as model:
                # Model the historical scanner output, keeping the source folder unchanged.
                with patch("reviewdesk.workbench.scan_project", return_value=old_snapshot):
                    first = finish(workspace.import_folder("build business fixture", str(self.project)))
                before = workspace.get_revision(first["revision_id"])
                current = finish(workspace.refresh_project(first["project_id"]))
                refreshed = workspace.get_revision(current["revision_id"])
                self.assertEqual(current["project_id"], first["project_id"])
                self.assertNotEqual(current["revision_id"], first["revision_id"])
                self.assertEqual({s["path"] for s in before["sources"]}, {"main.py"})
                self.assertEqual({s["path"] for s in refreshed["sources"]}, {"main.py", "build/__init__.py", "build/models.py"})
                self.assertEqual(workspace.get_revision(first["revision_id"]), before)
                repeated = finish(workspace.refresh_project(first["project_id"]))
                self.assertEqual(repeated["revision_id"], current["revision_id"])
                model.assert_not_called()
            self.assertFalse(sentinel.exists(), "Package initialization must never execute")
        finally:
            workspace.close()


if __name__ == "__main__":
    unittest.main()
