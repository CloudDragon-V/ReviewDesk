"""Real 1500-file import boundaries through filesystem, Git, HTTP and evidence."""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reviewdesk.analysis import scan_project
from reviewdesk.git_review import LocalGit
from reviewdesk.models import SourceFile
from reviewdesk.web_api import create_app


def source_files(count=1500):
    return [{"path": f"module_{i:04d}.py", "content": "VALUE = 1\n"} for i in range(count)]


class FilesystemImportLimitTests(unittest.TestCase):
    def test_directory_accepts_1500_then_reports_overflow_and_preserves_exclusions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for source in source_files():
                (root / source["path"]).write_text(source["content"], encoding="utf-8")
            (root / "build").mkdir()
            (root / "build" / "generated.py").write_text("raise AssertionError('not executed')", encoding="utf-8")
            exact = scan_project(root, analyze=False)
            self.assertEqual(len(exact.files), 1500)
            self.assertEqual({s.path for s in exact.files}, {s["path"] for s in source_files()})
            extra = root / "module_1500.py"
            extra.write_text("raise AssertionError('not executed')", encoding="utf-8")
            overflow = scan_project(root, analyze=False)
            self.assertEqual(len(overflow.files), 1500)
            self.assertNotIn(extra.name, {s.path for s in overflow.files})
            self.assertTrue(any("1500" in note for note in overflow.limitations))

    @unittest.skipUnless(shutil.which("git"), "Git is required for the real object boundary test")
    def test_fixed_git_commit_keeps_1500_and_reports_one_excess_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for source in source_files(1501):
                (root / source["path"]).write_text(source["content"], encoding="utf-8")

            def git(*args):
                return subprocess.check_output(["git", "-C", str(root), *args], text=True, encoding="utf-8").strip()

            git("init", "-q")
            git("config", "user.name", "ReviewDesk limit fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("add", ".")
            git("-c", "core.hooksPath=", "commit", "-qm", "1501-file limit fixture")
            commit = git("rev-parse", "HEAD")
            reader = LocalGit(str(root))
            with patch.object(reader, "run", wraps=reader.run) as run:
                sources, limitations, original_hashes = reader.sources(commit)
            self.assertEqual([c.args[:2] for c in run.call_args_list],
                             [("ls-tree", "-r"), ("cat-file", "--batch")])
            self.assertEqual(len(sources), 1500)
            self.assertEqual(set(original_hashes), {s.path for s in sources})
            self.assertIn("module_1499.py", original_hashes)
            self.assertNotIn("module_1500.py", original_hashes)
            self.assertTrue(any("有 1 项" in note for note in limitations), limitations)

    def test_git_batch_rejects_malformed_or_mismatched_objects(self):
        oid = b"a" * 40
        header = oid + b" blob 4\n"
        tree = b"100644 blob " + oid + b" 4\tmain.py\0"
        with patch("reviewdesk.git_review.shutil.which", return_value="git"), patch.object(LocalGit, "run") as run:
            reader = LocalGit(".")
            for response in (b"", oid + b" missing\n", oid + b" tree 4\nx=1\n\n",
                             b"b" * 40 + b" blob 4\nx=1\n\n", oid + b" blob 3\nx=1\n",
                             header + b"x=1\n", header + b"x=1\n\nextra", header + b"x=1\n\n"):
                with self.subTest(response=response), self.assertRaises(ValueError):
                    run.side_effect = [tree, response]
                    reader.sources("c" * 40)
            for invalid in (b"a" * 39, b"x" * 40, b"a" * 64, b"a" * 20 + b"\n" + b"b" * 19):
                run.reset_mock()
                run.side_effect = [tree.replace(oid, invalid)]
                with self.subTest(oid=invalid), self.assertRaises(ValueError):
                    reader.sources("c" * 40)
                run.assert_called_once()

    @unittest.skipUnless(shutil.which("git"), "Git required for batch decoding")
    def test_git_batch_preserves_capacity_after_undecodable_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            files = {"a.py": b"\xff" * 6, "b.py": b"x=2\n", "c.py": b"y=3\n",
                     "d.py": b"z=4\n", "empty.py": b"", "large.py": b"#" * 12}
            for name, raw in files.items():
                (root / name).write_bytes(raw)
            for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
                subprocess.run(["git", "-C", str(root), "-c", "core.hooksPath=", "-c", "core.autocrlf=false",
                                "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", *args],
                               check=True, capture_output=True)
            reader = LocalGit(str(root))
            with patch.multiple("reviewdesk.git_review", MAX_TOTAL_BYTES=8, MAX_FILE_BYTES=6, MAX_FILES=3):
                sources, limits, hashes = reader.sources(reader.commit("HEAD"))
            self.assertEqual([s.path for s in sources], ["b.py", "c.py", "empty.py"])
            self.assertEqual(hashes, {s.path: hashlib.sha256(files[s.path]).hexdigest() for s in sources})
            self.assertTrue(any("有 3 项" in note for note in limits))


class HTTPImportLimitTests(unittest.TestCase):
    def test_1500_file_revision_roundtrip_review_and_external_hashes_share_the_limit(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch("reviewdesk.storage.CredentialStore.get_key", return_value=""), \
                patch("reviewdesk.service.DeepSeekClient.complete", side_effect=AssertionError("No model call allowed")) as model:
            root = Path(temporary)
            front = root / "front"
            front.mkdir()
            (front / "index.html").write_text("<!doctype html><html>fixture</html>", encoding="utf-8")
            app = create_app(root / "data", front)
            files = source_files()
            sentinel = root / "reviewed-code-was-executed"
            files[0]["content"] = f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('unexpected')\n"
            with TestClient(app, base_url="http://127.0.0.1") as client:
                token = client.get("/api/bootstrap").json()["token"]
                headers = {"X-ReviewDesk-Token": token}

                def post(path, payload):
                    return client.post(path, json=payload, headers=headers)

                def okay(response):
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()

                def finish(response):
                    identifier = okay(response)["job_id"]
                    deadline = time.monotonic() + 45
                    while time.monotonic() < deadline:
                        job = okay(client.get("/api/jobs/" + identifier, headers=headers))
                        if job["status"] not in {"queued", "running"}:
                            self.assertEqual(job["status"], "succeeded", job)
                            return job["result"]
                        time.sleep(.02)
                    self.fail("1500-file task did not complete")

                imported = finish(post("/api/import", {"project_name": "1500-file fixture", "files": files}))
                revision_id = imported["revision_id"]
                revision = okay(client.get("/api/revisions/" + revision_id, headers=headers))
                self.assertEqual(len(revision["sources"]), 1500)
                hashes = {source["path"]: source["sha256"] for source in revision["sources"]}
                self.assertEqual(set(hashes), {source["path"] for source in files})
                review_request = {"revision_id": revision_id, "use_ai": False, "use_ruff": False,
                                  "paths": list(hashes)}
                reviewed = finish(post("/api/review", review_request))
                report = okay(client.get("/api/reviews/" + reviewed["review_id"], headers=headers))["report"]
                self.assertEqual(report["source_hashes"], hashes)
                self.assertEqual(len(report["coverage"]["selected_paths"]), 1500)

                evidence_request = {"kind": "test", "status": "not_run", "source_hashes": hashes,
                                    "summary": "仅核对1500个哈希导入，未执行受审项目测试。"}
                evidence = okay(post("/api/revisions/" + revision_id + "/evidence", evidence_request))
                self.assertEqual(evidence["source_hashes"], hashes)
                self.assertEqual(evidence["match_status"], "matched")
                self.assertEqual(evidence["status"], "not_run")

                before = len(app.state.workspace.store.list_jobs())
                too_many = files + [{"path": "module_1500.py", "content": "VALUE = 1\n"}]
                self.assertEqual(post("/api/import", {"files": too_many}).status_code, 422)
                self.assertEqual(post("/api/review", review_request | {"paths": list(hashes) + ["module_1500.py"]}).status_code, 422)
                excessive_hashes = hashes | {"module_1500.py": "0" * 64}
                self.assertEqual(post("/api/revisions/" + revision_id + "/evidence",
                                      evidence_request | {"source_hashes": excessive_hashes}).status_code, 422)
                self.assertEqual(len(app.state.workspace.store.list_jobs()), before)
                with self.assertRaisesRegex(ValueError, "1500"):
                    app.state.workspace.import_evidence(revision_id, evidence_request | {"source_hashes": excessive_hashes})
                with self.assertRaisesRegex(ValueError, "1500"):
                    app.state.workspace.knowledge.save_revision("excess", [SourceFile(**source) for source in too_many], {})
                self.assertFalse(sentinel.exists())
                model.assert_not_called()

            # Restart the service to prove the expanded revision is durable.
            reopened = create_app(root / "data", front)
            with TestClient(reopened, base_url="http://127.0.0.1") as client:
                token = client.get("/api/bootstrap").json()["token"]
                response = client.get("/api/revisions/" + revision_id, headers={"X-ReviewDesk-Token": token})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(response.json()["sources"]), 1500)


if __name__ == "__main__":
    unittest.main()
