"""Version 0.3 HTTP flows, source scopes, downloads and real-project regression."""

from dataclasses import asdict
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient

from reviewdesk.manual import build_manual
from reviewdesk.models import Usage
from reviewdesk.ruff_adapter import ruff_executable
from reviewdesk.web_api import create_app
from reviewdesk.workbench_store import WorkbenchStore


class HTTPV3Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.front = self.root / "web"
        self.front.mkdir()
        (self.front / "index.html").write_text("<html>ReviewDesk</html>", encoding="utf-8")
        self.credentials = patch("reviewdesk.storage.CredentialStore.get_key", return_value="")
        self.credentials.start()
        self.app = create_app(self.root / "data", self.front)
        self.workspace = self.app.state.workspace
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.client.__enter__()
        self.token = self.client.get("/api/bootstrap").json()["token"]
        self.headers = {"X-ReviewDesk-Token": self.token}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.credentials.stop()
        self.temp.cleanup()

    def post(self, path, payload):
        return self.client.post(path, json=payload, headers=self.headers)

    def get(self, path):
        return self.client.get(path, headers=self.headers)

    def finished(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        identifier = response.json()["job_id"]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = self.get("/api/jobs/" + identifier).json()
            if job["status"] not in {"queued", "running"}:
                self.assertEqual(job["status"], "succeeded", job)
                return job["result"]
            time.sleep(.02)
        self.fail("HTTP job timed out")

    def imported(self, files=None):
        return self.finished(self.post("/api/import", {"project_name": "HTTP project", "files": files or [
            {"path": "main.py", "content": "def run(text, items=[]):\n    return eval(text)\n"}]}))

    def test_targeted_evidence_is_shared_by_search_manual_and_review(self):
        revision_id = self.imported([
            {"path": "utils.py", "content": "import functools\n\n@functools.cache\ndef load_record(key):\n    return key\n"},
            {"path": "use.py", "content": "from utils import load_record\n\ndef process_job(key):\n    return load_record(key)\n"},
            {"path": "other.py", "content": "def unrelated(input_text):\n    return eval(input_text)\n"},
        ])["revision_id"]
        query = {"revision_id": revision_id, "query": "load_record", "groups": ["process_job", "load_record"]}
        response = self.post("/api/knowledge/search", query)
        self.assertEqual(response.status_code, 200, response.text)
        hits = response.json()["results"]
        self.assertEqual({q for h in hits for q in h["matched_queries"]}, {"load_record", "process_job"})
        self.assertEqual(len(hits), len({(h["path"], h["start_line"], h["end_line"]) for h in hits}))
        chosen = [next(h for h in hits if h["name"].endswith("." + name)) for name in ("load_record", "process_job")]
        self.assertEqual(chosen[0]["start_line"], 3)
        self.assertIn("@functools.cache", chosen[0]["content"])
        selection = {"query": query["query"], "groups": query["groups"], "unit_ids": [h["id"] for h in chosen]}
        request = {"revision_id": revision_id, "budget": 2000, "evidence_selection": selection}
        manual = self.post("/api/manual/preview", request).json()
        review = self.post("/api/review/preview", request | {"use_ruff": False}).json()
        # These short selected functions fit both budgets. Review adds a frozen
        # requirement/dimension prefix; its actual source bytes must still match.
        self.assertEqual(manual["context"], review["source_context"])
        self.assertEqual(manual["estimated_tokens"], review["source_estimated_tokens"])
        for field in ("included_spans", "evidence"):
            self.assertEqual(manual[field], review[field])
        self.assertEqual(review["included_spans"], review["selected_spans"])
        self.assertTrue(review["context"].endswith(review["source_context"]))
        self.assertIn("REVIEW_DATA", review["context"])
        self.assertEqual(review["estimated_tokens"], len(review["context"].encode()))
        self.assertLessEqual(review["estimated_tokens"], request["budget"])
        self.assertNotIn("other.py", review["context"])
        self.assertNotIn("L1:", review["context"])
        self.assertIn("L3: @functools.cache", review["context"])
        self.post("/api/settings/key", {"key": "test-only", "remember": False})
        sent = request | {"use_ai": True}
        with patch("reviewdesk.service.DeepSeekClient.complete", return_value=({"findings": []}, Usage(actual=True))) as call:
            job = self.finished(self.post("/api/review", sent | {"preview_id": review["preview_id"], "use_ruff": False}))
            self.assertEqual(call.call_args.args[1], review["context"])
            report = self.get("/api/reviews/" + job["review_id"]).json()["report"]
            self.assertFalse(any(f["path"] == "other.py" for f in report["findings"]))
        answer = {"sections": [{"title": "调用关系", "body": "函数 process_job 把 key 交给 load_record，然后返回它给出的结果。",
                                "evidence_ids": ["E1", "E2"]}]}
        with patch("reviewdesk.manual_ai.DeepSeekClient.complete", return_value=(answer, Usage(actual=True))) as call:
            changed = sent | {"evidence_selection": selection | {"groups": []}, "preview_id": manual["preview_id"]}
            self.assertGreaterEqual(self.post("/api/manual", changed).status_code, 400)
            job = self.finished(self.post("/api/manual", sent | {"preview_id": manual["preview_id"]}))
            self.assertEqual(call.call_args.args[1], manual["context"])
        document = self.get("/api/manuals/" + job["manual_id"]).json()["markdown"]
        self.assertIn("utils.py", document)
        self.assertNotIn("other.py", document)
        bad = request | {"evidence_selection": selection | {"unit_ids": ["absent"]}}
        self.assertGreaterEqual(self.post("/api/review/preview", bad).status_code, 400)
        fixed = query | {"strategy": "fixed", "limit": 1}
        first = self.post("/api/knowledge/search", fixed).json()["results"]
        self.assertEqual(first, self.post("/api/knowledge/search", fixed | {"query": "other"}).json()["results"])

    def test_http_review_ai_preview_status_export_and_delete(self):
        imported = self.imported([{"path": "main.py", "content": "def run(text, items=[]):\n    return eval(text)\n"},
                                  {"path": "caller.py", "content": "from main import run\nrun(input())\n"}])
        request = {"revision_id": imported["revision_id"], "use_ruff": False}
        self.assertEqual(self.post("/api/settings/key", {"key": "test-only", "remember": False}).status_code, 200)
        response = self.post("/api/review/preview", request)
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        finding = {"path": "main.py", "start_line": 2, "end_line": 2, "category": "correctness",
                   "severity": "high", "title": "执行用户输入", "evidence": "eval(text)", "recommendation": "解析数据而不是执行代码。"}
        finding["condition"] = "直接把用户输入传给 run 时"
        finding["related_evidence"] = {"path": "caller.py", "start_line": 2, "end_line": 2, "evidence": "run(input())"}
        with patch("reviewdesk.service.DeepSeekClient.complete", return_value=(
                {"findings": [finding, finding | {"path": "ghost.py"}]}, Usage(actual=True, prompt_tokens=81, completion_tokens=13))) as complete:
            result = self.finished(self.post("/api/review", request | {"use_ai": True, "preview_id": preview["preview_id"]}))
        self.assertEqual(complete.call_args.args[1], preview["context"])
        identifier = result["review_id"]
        report = self.get("/api/reviews/" + identifier).json()
        self.assertEqual(report["revision_id"], imported["revision_id"])
        self.assertEqual(sum(f["source"] == "llm" for f in report["report"]["findings"]), 1)
        index = next(i for i, item in enumerate(report["report"]["findings"]) if item["source"] == "llm")
        self.assertEqual(self.post(f"/api/reviews/{identifier}/findings", {
            "index": index, "status": "accepted", "judgment_note": "已核对调用与执行位置"
        }).status_code, 200)
        # A legacy client that only sets the status preserves the newer note.
        self.assertEqual(self.post(f"/api/reviews/{identifier}/findings", {"index": index, "status": "accepted"}).status_code, 200)
        self.assertEqual(self.post(f"/api/reviews/{identifier}/findings", {"index": True, "status": "new"}).status_code, 422)
        self.assertEqual(self.post(f"/api/reviews/{identifier}/findings", {"index": 0, "status": "fixed"}).status_code, 422)
        url = f"/api/reviews/{identifier}/download?format=json"
        self.assertEqual(self.client.get(url).status_code, 403)
        exported = self.client.get(url + "&token=" + self.token)
        self.assertEqual(exported.status_code, 200)
        saved = exported.json()["findings"][index]
        self.assertEqual(saved["status"], "accepted")
        self.assertEqual(saved["judgment_note"], "已核对调用与执行位置")
        self.assertEqual(saved["condition"], finding["condition"])
        self.assertEqual(saved["related_evidence"], finding["related_evidence"])
        markdown = self.get(f"/api/reviews/{identifier}/download?format=md").text
        for term in ("caller.py", "已核对调用与执行位置", finding["condition"]):
            self.assertIn(term, markdown)
        self.assertEqual(self.get(f"/api/reviews/{identifier}/download?format=exe").status_code, 422)
        manual_id = self.finished(self.post("/api/manual", {"revision_id": imported["revision_id"]}))["manual_id"]
        deleted = self.client.delete("/api/projects/" + imported["project_id"], headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self.get("/api/reviews/" + identifier).status_code, 400)
        self.assertEqual(self.get("/api/manuals/" + manual_id).status_code, 400)

    @unittest.skipUnless(ruff_executable(), "Ruff is an optional package")
    def test_http_real_ruff_is_in_local_review(self):
        imported = self.imported([{"path": "code.py", "content": "result = missing_name\n"}])
        result = self.finished(self.post("/api/review", {"revision_id": imported["revision_id"]}))
        findings = self.get("/api/reviews/" + result["review_id"]).json()["report"]["findings"]
        self.assertTrue(any(f["source"] == "ruff" and f["rule_id"] == "F821" for f in findings))

    @unittest.skipUnless(ruff_executable(), "Ruff is an optional package")
    def test_folder_crlf_ruff_location_survives_export(self):
        folder = self.root / "crlf"
        folder.mkdir()
        raw = b"x = 1\r\nprint(missing)\r\ny = 2\r\n"
        (folder / "main.py").write_bytes(raw)
        imported = self.finished(self.post("/api/import-folder", {"path": str(folder)}))
        result = self.finished(self.post("/api/review", {"revision_id": imported["revision_id"]}))
        report = self.get(f"/api/reviews/{result['review_id']}/download?format=json").json()
        self.assertEqual([(f["start_line"], f["evidence"]) for f in report["findings"]
                          if f["rule_id"] == "F821"], [(2, "print(missing)")])
        self.assertEqual((folder / "main.py").read_bytes(), raw)

    def test_manual_function_scope_preserves_physical_line_numbers(self):
        content = 'outside = "do-not-send\u2028suffix"\ndef chosen():\n    return "selected-value"\ndef other():\n    return "outside-tail"\n'
        imported = self.imported([{"path": "scope.py", "content": content}])
        revision = self.get("/api/revisions/" + imported["revision_id"]).json()
        symbol = next(s for s in revision["program"]["symbols"] if s["name"] == "chosen")
        request = {"revision_id": imported["revision_id"], "scope_path": "scope.py", "scope_symbol": symbol["id"]}
        response = self.post("/api/manual/preview", request)
        self.assertEqual(response.status_code, 200, response.text)
        context = response.json()["context"]
        self.assertIn('L2: def chosen():', context)
        self.assertIn('L3:     return "selected-value"', context)
        self.assertNotIn("do-not-send", context)
        self.assertNotIn('suffix"', context)
        self.assertNotIn("outside-tail", context)
        self.assertEqual(self.post("/api/manual/preview", request | {"scope_path": "missing.py"}).status_code, 400)

    def test_preview_kinds_are_not_interchangeable(self):
        imported = self.imported()
        self.workspace.session_key = "test-only"
        request = {"revision_id": imported["revision_id"]}
        manual = self.post("/api/manual/preview", request).json()
        review = self.post("/api/review/preview", request | {"use_ruff": False}).json()
        with patch("reviewdesk.api.DeepSeekClient.complete") as complete:
            self.assertEqual(self.post("/api/review", request | {"use_ai": True, "preview_id": manual["preview_id"]}).status_code, 400)
            self.assertEqual(self.post("/api/manual", request | {"use_ai": True, "preview_id": review["preview_id"]}).status_code, 400)
        complete.assert_not_called()

    def test_detailed_volumes_download_without_loss_and_with_authentication(self):
        # Keep the fixture above the per-volume limit after concise manual copy.
        source = "\n".join(f"def function_{i}(value):\n    return value + {i}\n" for i in range(700))
        imported = self.imported([{"path": "large.py", "content": source}])
        revision = self.get("/api/revisions/" + imported["revision_id"]).json()
        generated = self.finished(self.post("/api/manual", {"revision_id": imported["revision_id"], "detail": "detailed"}))
        identifier = generated["manual_id"]
        manual = self.get("/api/manuals/" + identifier).json()
        self.assertGreater(len(manual["parts"]), 1)
        texts = []
        for part in manual["parts"]:
            self.assertEqual(self.client.get(part["download_url"]).status_code, 403)
            response = self.client.get(part["download_url"] + "?token=" + self.token)
            self.assertEqual(response.status_code, 200, response.text)
            texts.append(response.text)
        from reviewdesk.manual_scope import select_scope
        scoped = select_scope(revision, "large.py")
        self.assertEqual("".join(texts), build_manual(scoped["program"], scoped["findings"], scoped["project_name"]))
        self.assertEqual(self.client.get(manual["bundle_download_url"]).status_code, 403)
        response = self.client.get(manual["bundle_download_url"] + "?token=" + self.token)
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertEqual(len(archive.namelist()), len(texts) + 1)
            for i, text in enumerate(texts, 1):
                self.assertTrue(archive.read(f"{i:03d}-详细说明.md").decode("utf-8").endswith(text))
            self.assertTrue(all("/" not in name and ".." not in name for name in archive.namelist()))
        other = self.finished(self.post("/api/manual", {"revision_id": imported["revision_id"]}))["manual_id"]
        self.assertEqual(self.get(f"/api/manuals/{other}/parts/{manual['parts'][0]['id']}").status_code, 400)

    def test_preferences_roundtrip_validation_and_diagnostic_redaction(self):
        payload = {"model": "deepseek-flash", "max_cost_cny": "0.30", "budget": 8000,
                   "manual_budget": 20000, "manual_detail": "detailed",
                   "review_model": "deepseek-flash", "openai_max_cost_cny": "5.00"}
        self.assertEqual(self.post("/api/settings/preferences", payload).json(), payload)
        self.assertEqual(self.get("/api/settings/preferences").json(), payload)
        self.assertEqual(WorkbenchStore(self.root / "data").get_preferences(), payload)
        for change in ({"max_cost_cny": "NaN"}, {"max_cost_cny": "0"}, {"model": "invalid"}):
            self.assertEqual(self.post("/api/settings/preferences", payload | change).status_code, 400)
        self.assertEqual(self.post("/api/settings/preferences", payload | {"api_key": "PRIVATE"}).status_code, 422)
        self.assertEqual(self.get("/api/settings/preferences").json(), payload)
        diagnostics = self.get("/api/diagnostics/download")
        self.assertEqual(diagnostics.status_code, 200)
        self.assertNotIn("PRIVATE", diagnostics.text)
        self.assertNotIn(str(self.root), diagnostics.text)

    def test_cancel_queued_task_never_executes_and_running_refuses(self):
        entered, release, queued_called = threading.Event(), threading.Event(), threading.Event()
        def block(job):
            entered.set()
            if not release.wait(5):
                raise ValueError("test release timed out")
            return {"done": True}
        running = self.workspace.submit("test", block)
        self.assertTrue(entered.wait(2))
        try:
            queued = self.workspace.submit("test", lambda job: (queued_called.set() or {"done": True}))
            self.assertEqual(self.post(f"/api/jobs/{running}/cancel", {}).status_code, 400)
            cancelled = self.post(f"/api/jobs/{queued}/cancel", {})
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertEqual(cancelled.json()["status"], "cancelled")
            self.assertEqual(self.workspace.pending, 1)
            self.assertEqual(self.post(f"/api/jobs/{queued}/cancel", {}).status_code, 400)
        finally:
            release.set()
        deadline = time.monotonic() + 3
        while self.workspace.pending and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertFalse(queued_called.is_set())
        self.assertEqual(self.workspace.pending, 0)
        self.assertEqual(self.get(f"/api/jobs/{queued}").json()["status"], "cancelled")

    def test_terminal_status_and_queue_cleanup_are_atomic_for_delete(self):
        imported = self.imported()
        terminal, release, deletion_finished = threading.Event(), threading.Event(), threading.Event()
        original = self.workspace.store.record_stage
        response = []

        def pause_final_stage(identifier, stage, *args, **kwargs):
            if stage == 'complete':
                terminal.set()
                if not release.wait(5):
                    raise RuntimeError('test release timed out')
            return original(identifier, stage, *args, **kwargs)

        def delete():
            response.append(self.client.delete('/api/projects/' + imported['project_id'], headers=self.headers))
            deletion_finished.set()

        with patch.object(self.workspace.store, 'record_stage', side_effect=pause_final_stage):
            identifier = self.workspace.submit('test', lambda job: {'project_id': imported['project_id']})
            self.assertTrue(terminal.wait(2))
            self.assertEqual(self.get('/api/jobs/' + identifier).json()['status'], 'succeeded')
            deletion = threading.Thread(target=delete)
            deletion.start()
            try:
                self.assertFalse(deletion_finished.wait(.1), 'Deletion raced terminal bookkeeping')
            finally:
                release.set()
                deletion.join(5)
        self.assertTrue(deletion_finished.is_set())
        self.assertEqual(response[0].status_code, 200, response[0].text)
        self.assertEqual(self.workspace.pending, 0)

    def test_project_delete_still_rejects_running_and_queued_work(self):
        imported = self.imported()
        entered, release = threading.Event(), threading.Event()

        def running(job):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test release timed out')
            return {}

        self.workspace.submit('test', running)
        self.assertTrue(entered.wait(2))
        try:
            queued = self.workspace.submit('test', lambda job: {})
            response = self.client.delete('/api/projects/' + imported['project_id'], headers=self.headers)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(self.workspace.pending, 2)
            self.assertEqual(self.post('/api/jobs/' + queued + '/cancel', {}).status_code, 200)
        finally:
            release.set()

    def test_original_eighteen_backend_files_default_manual_now_succeeds(self):
        base = Path(__file__).resolve().parents[2] / "后端功能" / "reviewdesk"
        names = ["__init__", "analysis", "api", "context", "demo_project", "knowledge", "languages", "manual",
                 "manual_ai", "models", "retrieval", "semantic_notes", "service", "storage", "understanding",
                 "web_api", "workbench", "workbench_store"]
        files = [{"path": name + ".py", "content": (base / (name + ".py")).read_text(encoding="utf-8")} for name in names]
        imported = self.imported(files)
        revision = self.get("/api/revisions/" + imported["revision_id"]).json()
        self.assertEqual(len(revision["sources"]), 18)
        started = time.monotonic()
        generated = self.finished(self.post("/api/manual", {"revision_id": imported["revision_id"]}))
        manual = self.get("/api/manuals/" + generated["manual_id"]).json()
        self.assertEqual(manual["mode"], "local")
        self.assertIn("代码阅读概览", manual["markdown"])
        self.assertLess(len(manual["markdown"]), 100_000)
        self.assertLess(time.monotonic() - started, 10)


class LegacyManualMigrationTests(unittest.TestCase):
    def test_old_manual_survives_additive_migration_and_new_volumes_save(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(sqlite3.connect(root / "workbench.db")) as db, db:
                db.execute("CREATE TABLE manuals (id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, project_name TEXT NOT NULL, "
                           "markdown TEXT NOT NULL, character_count INTEGER NOT NULL, auto_exported INTEGER NOT NULL, mode TEXT NOT NULL, "
                           "usage TEXT NOT NULL, limitations TEXT NOT NULL, created_at TEXT NOT NULL)")
                db.execute("INSERT INTO manuals VALUES(?,?,?,?,?,?,?,?,?,?)",
                           ("a" * 32, "legacy", "Old project", "legacy original text", 20, 0, "local", json.dumps(asdict(Usage())), "[]", "2026-09-12"))
            store = WorkbenchStore(root)
            self.assertEqual(store.get_manual("a" * 32)["markdown"], "legacy original text")
            saved = store.save_manual("new", "New project", "overview", "local", asdict(Usage()), [],
                                      parts=[{"title": "Part", "markdown": "complete details"}])
            reopened = WorkbenchStore(root)
            self.assertEqual(reopened.get_manual("a" * 32)["markdown"], "legacy original text")
            self.assertEqual(reopened.manual_part(saved["id"], saved["parts"][0]["id"])["markdown"], "complete details")


if __name__ == "__main__":
    unittest.main()
