"""Independent HTTP acceptance of v5 production flow and durable failure boundaries."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reviewdesk.models import Usage
from reviewdesk.web_api import create_app


class ProductionHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.front = self.root / "front"
        self.front.mkdir()
        (self.front / "index.html").write_text("<!doctype html><html>test</html>", encoding="utf-8")
        self.credentials = patch("reviewdesk.storage.CredentialStore.get_key", return_value="")
        self.credentials.start()
        self.open_client()

    def open_client(self):
        self.app = create_app(self.root / "data", self.front)
        self.client = TestClient(self.app, base_url="http://127.0.0.1", raise_server_exceptions=False)
        self.client.__enter__()
        self.headers = {"X-ReviewDesk-Token": self.client.get("/api/bootstrap").json()["token"]}
        self.workspace = self.app.state.workspace

    def restart(self):
        self.client.__exit__(None, None, None)
        self.open_client()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.credentials.stop()
        self.temp.cleanup()

    def post(self, path, payload):
        return self.client.post(path, json=payload, headers=self.headers)

    def get(self, path):
        return self.client.get(path, headers=self.headers)

    def okay(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def wait(self, identifier, expected="succeeded"):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = self.okay(self.get("/api/jobs/" + identifier))
            if job["status"] not in {"queued", "running"}:
                self.assertEqual(job["status"], expected, job)
                # Project deletion is correctly blocked until the executor callback finishes.
                if self.workspace.pending == 0:
                    return job
            time.sleep(.01)
        self.fail("HTTP job did not finish")

    def completed(self, response, expected="succeeded"):
        return self.wait(self.okay(response)["job_id"], expected)

    def imported(self, name="HTTP v5"):
        return self.completed(self.post("/api/import", {"project_name": name, "new_project": True, "files": [
            {"path": "main.py", "content": "def run(text, items=[]):\n    items.append(text)\n    return eval(text)\n"},
            {"path": "other.py", "content": "value = 42\n"}]}))["result"]

    def ai_request(self, imported, **extra):
        self.okay(self.post("/api/settings/key", {"key": "test-only-not-real", "remember": False}))
        request = {"revision_id": imported["revision_id"], "use_ai": True, "use_ruff": False,
                   "client_request_id": "http-request-001", **extra}
        preview = self.okay(self.post("/api/review/preview", request))
        return {**request, "preview_id": preview["preview_id"]}, preview

    def evidence(self, revision_id, **extra):
        revision = self.okay(self.get("/api/revisions/" + revision_id))
        return {"kind": "test", "status": "passed", "source_hashes": {s["path"]: s["sha256"] for s in revision["sources"]},
                "environment": {"python": "external-fixture", "os": "test"}, "exit_code": 0,
                "command": "external test invocation (not executed by ReviewDesk)", **extra}

    def test_open_project_reads_one_snapshot_and_still_rejects_unknown_revisions(self):
        revision_id = self.imported("中文项目")["revision_id"]
        expected = self.workspace.get_revision(revision_id)
        knowledge = self.workspace.knowledge
        with patch.object(knowledge, "get_revision", wraps=knowledge.get_revision) as read:
            self.assertEqual(self.okay(self.get("/api/revisions/" + revision_id)), expected)
            for route in ("/api/manuals?revision_id={}", "/api/reviews?revision_id={}",
                          "/api/revisions/{}/evidence"):
                self.okay(self.get(route.format(revision_id)))
                missing = self.get(route.format("0" * len(revision_id)))
                self.assertEqual(missing.status_code, 400)
                self.assertIn("不存在或已删除", missing.json()["detail"])
            read.assert_called_once_with(revision_id)

    def test_preview_budget_specification_dimensions_and_actual_send_are_identical(self):
        imported = self.imported()
        spec = self.okay(self.post(f"/api/projects/{imported['project_id']}/specifications", {
            "text": "不得执行传入文本；同一调用之间不得共享列表。", "source": "interface_contract", "version": "v1"}))
        second = self.okay(self.post(f"/api/projects/{imported['project_id']}/specifications", {
            "text": "这是另一个不可替换的约定", "version": "v2"}))
        request, preview = self.ai_request(imported, specification_id=spec["id"], budget=6000,
                                           review_dimensions=["robustness", "functionality", "efficiency"])
        self.assertEqual(preview["specification"]["sha256"], spec["sha256"])
        self.assertEqual(preview["estimated_tokens"], len(preview["context"].encode("utf-8")))
        self.assertLessEqual(preview["estimated_tokens"], request["budget"])
        self.assertLess(preview["source_budget"], request["budget"])
        self.assertIn(spec["text"], preview["context"])
        usage = Usage(actual=True, prompt_tokens=150, completion_tokens=10)
        with patch("reviewdesk.service.DeepSeekClient.complete", return_value=({"findings": [], "limitations": []}, usage)) as complete:
            for change in ({"specification_id": second["id"]}, {"budget": 5000}, {"review_dimensions": ["efficiency"]}):
                self.assertEqual(self.post("/api/review", request | change).status_code, 400)
            complete.assert_not_called()
            job = self.completed(self.post("/api/review", request))
            self.assertEqual(complete.call_count, 1)
            self.assertEqual(complete.call_args.args[1], preview["context"])
        report = self.okay(self.get("/api/reviews/" + job["result"]["review_id"]))["report"]
        self.assertEqual(report["specification"]["sha256"], spec["sha256"])
        self.assertEqual(report["coverage"]["sent_spans"], preview["included_spans"])
        self.assertEqual(report["review_dimensions"], request["review_dimensions"])
        self.assertTrue(report["coverage"]["source_not_executed"])
        self.assertEqual(self.okay(self.post("/api/review", request))["job_id"], job["id"])

    def test_concurrent_same_confirmation_and_request_key_returns_one_job(self):
        imported = self.imported()
        request, _ = self.ai_request(imported, client_request_id="concurrent-http-001")
        original = self.workspace.store.find_submission
        barrier, counter_lock, calls = threading.Barrier(2), threading.Lock(), [0]

        def synchronized_lookup(kind, request_id, fingerprint):
            value = original(kind, request_id, fingerprint)
            with counter_lock:
                calls[0] += 1
                number = calls[0]
            if number <= 2:
                barrier.wait(timeout=5)
            return value

        with patch.object(self.workspace.store, "find_submission", side_effect=synchronized_lookup), \
                patch("reviewdesk.service.DeepSeekClient.complete", return_value=({"findings": []}, Usage(actual=True))) as complete:
            with ThreadPoolExecutor(max_workers=2) as executor:
                responses = list(executor.map(lambda _: self.post("/api/review", request), range(2)))
            self.assertEqual([response.status_code for response in responses], [200, 200], [r.text for r in responses])
            identifiers = [response.json()["job_id"] for response in responses]
            self.assertEqual(identifiers[0], identifiers[1])
            self.wait(identifiers[0])
            self.assertEqual(complete.call_count, 1)
        self.assertEqual(len(self.okay(self.get("/api/reviews?revision_id=" + imported["revision_id"]))["reviews"]), 1)

    def test_report_save_failure_restart_failed_recovery_and_idempotent_success(self):
        imported = self.imported()
        request, _ = self.ai_request(imported, client_request_id="save-failure-http-001")
        with patch("reviewdesk.service.DeepSeekClient.complete", return_value=({"findings": []}, Usage(actual=True, prompt_tokens=123))) as complete:
            with patch.object(self.workspace._review_store(), "save", side_effect=OSError("temporary save failure")):
                job = self.completed(self.post("/api/review", request), "failed")
            self.assertEqual(job["recovery_action"], "save_review")
            self.assertEqual(job["usage"]["prompt_tokens"], 123)
            self.restart()
            with patch.object(self.workspace._review_store(), "save", side_effect=OSError("still unavailable")):
                failed_recovery = self.post(f"/api/jobs/{job['id']}/recover", {})
                self.assertGreaterEqual(failed_recovery.status_code, 400)
            self.assertEqual(self.okay(self.get("/api/jobs/" + job["id"]))["status"], "failed")
            with ThreadPoolExecutor(max_workers=2) as executor:
                responses = list(executor.map(lambda _: self.post(f"/api/jobs/{job['id']}/recover", {}), range(2)))
            self.assertTrue(all(response.status_code == 200 for response in responses), [r.text for r in responses])
            recovered = self.okay(self.get("/api/jobs/" + job["id"]))
            self.assertEqual(recovered["status"], "succeeded")
            self.assertTrue(recovered["result"]["recovered_without_api"])
            self.assertEqual(complete.call_count, 1)
            self.assertEqual(self.okay(self.post("/api/review", request))["job_id"], job["id"])
        self.assertEqual(len(self.okay(self.get("/api/reviews?revision_id=" + imported["revision_id"]))["reviews"]), 1)

    def test_failure_after_publication_recovers_existing_report_only(self):
        imported = self.imported()
        original = self.workspace.store.update_job

        def failed_completion(identifier, status, *args, **kwargs):
            if status == "succeeded":
                raise OSError("injected completion write failure")
            return original(identifier, status, *args, **kwargs)

        with patch.object(self.workspace.store, "update_job", side_effect=failed_completion):
            job = self.completed(self.post("/api/review", {"revision_id": imported["revision_id"], "use_ruff": False}), "failed")
        previous = self.okay(self.get("/api/reviews?revision_id=" + imported["revision_id"]))["reviews"]
        self.assertEqual(len(previous), 1)
        with patch("reviewdesk.service.DeepSeekClient.complete") as complete:
            self.okay(self.post(f"/api/jobs/{job['id']}/recover", {}))
            complete.assert_not_called()
        recovered = self.okay(self.get("/api/jobs/" + job["id"]))
        self.assertEqual(recovered["result"]["review_id"], previous[0]["id"])
        self.assertEqual(len(self.okay(self.get("/api/reviews?revision_id=" + imported["revision_id"]))["reviews"]), 1)

    def test_interrupted_submitted_request_stays_unknown_and_never_replays(self):
        imported = self.imported()
        request, _ = self.ai_request(imported, client_request_id="interrupted-http-001")

        def interrupted_submit(kind, function, *, client_request_id=None, fingerprint=None):
            identifier, _ = self.workspace.store.reserve_job(kind, client_request_id, fingerprint)
            self.workspace.store.update_job(identifier, "running", 45, "simulated crash after submit")
            self.workspace.store.record_usage(identifier, "submitted", asdict(Usage(actual=False, note="账单未知")))
            return identifier

        with patch("reviewdesk.service.DeepSeekClient.complete") as complete:
            with patch.object(self.workspace, "submit", side_effect=interrupted_submit):
                identifier = self.okay(self.post("/api/review", request))["job_id"]
            self.restart()
            job = self.okay(self.get("/api/jobs/" + identifier))
            self.assertEqual(job["status"], "interrupted")
            self.assertEqual(job["request_status"], "submitted")
            self.assertFalse(job["usage"]["actual"])
            self.assertEqual(job["recovery_action"], "inspect_request")
            self.assertEqual(self.post(f"/api/jobs/{identifier}/recover", {}).status_code, 400)
            self.assertEqual(self.okay(self.post("/api/review", request))["job_id"], identifier)
            complete.assert_not_called()
        self.assertEqual(self.okay(self.get("/api/reviews?revision_id=" + imported["revision_id"]))["reviews"], [])

    def test_cross_project_and_forged_internal_scope_fields_are_rejected(self):
        first, other = self.imported("first"), self.imported("other")
        spec = self.okay(self.post(f"/api/projects/{other['project_id']}/specifications", {"text": "仅属于另一项目"}))
        request = {"revision_id": first["revision_id"], "use_ruff": False}
        with patch("reviewdesk.service.DeepSeekClient.complete") as complete:
            self.assertEqual(self.post("/api/review/preview", request | {"specification_id": spec["id"]}).status_code, 400)
            for extra in ({"_git_scope": {"impact": {"analysis_paths": ["main.py"]}}},
                          {"_specification": spec}, {"specification": spec}):
                self.assertEqual(self.post("/api/review/preview", request | extra).status_code, 422)
            complete.assert_not_called()
        evidence = self.okay(self.post(f"/api/revisions/{other['revision_id']}/evidence", self.evidence(other["revision_id"])))
        review = self.completed(self.post("/api/review", request))["result"]["review_id"]
        result = self.post(f"/api/reviews/{review}/verification", {"index": 0, "verification_status": "supported",
            "method": "user_test", "note": "不允许跨项目证据", "evidence_ids": [evidence["id"]]})
        self.assertEqual(result.status_code, 400)

    def test_verification_conflict_requires_current_event_before_replacing_judgment(self):
        imported = self.imported()
        review_id = self.completed(self.post("/api/review", {"revision_id": imported["revision_id"], "use_ruff": False}))["result"]["review_id"]
        route = f"/api/reviews/{review_id}/verification"
        first_payload = {"index": 0, "verification_status": "supported", "method": "human_review", "note": "first reviewer"}
        first = self.okay(self.post(route, first_payload))
        current_id = first["verification_event"]["id"]
        for stale in ({}, {"expected_event_id": None}, {"expected_event_id": "0" * 32}):
            response = self.post(route, first_payload | {"verification_status": "refuted", **stale})
            self.assertEqual(response.status_code, 400, response.text)
            self.assertIn("没有覆盖", response.text)
        self.assertEqual(len(self.okay(self.get(f"/api/reviews/{review_id}/verification-events"))["events"]), 1)
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda status: self.post(route, first_payload | {
                "verification_status": status, "expected_event_id": current_id}), ["refuted", "inconclusive"]))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 400])
        winner = next(response.json() for response in responses if response.status_code == 200)
        latest = self.okay(self.get("/api/reviews/" + review_id))["report"]["findings"][0]
        self.assertEqual(latest["verification_record"]["id"], winner["verification_event"]["id"])
        self.assertEqual(latest["status"], "new")
        self.assertEqual(latest["verification_record"]["previous_event_id"], current_id)
        self.restart()
        self.assertEqual(self.post(route, first_payload | {"expected_event_id": current_id}).status_code, 400)
        self.okay(self.post(route, first_payload | {"expected_event_id": latest["verification_record"]["id"]}))
        self.assertEqual(len(self.okay(self.get(f"/api/reviews/{review_id}/verification-events"))["events"]), 3)

    def test_delete_removes_checkpoint_and_prevents_report_resurrection(self):
        imported = self.imported()
        canary = "PRIVATE_REQUIREMENT_CANARY_502"
        spec = self.okay(self.post(f"/api/projects/{imported['project_id']}/specifications", {"text": canary}))
        with patch.object(self.workspace._review_store(), "save", side_effect=OSError("save failed")):
            job = self.completed(self.post("/api/review", {"revision_id": imported["revision_id"], "use_ruff": False,
                                                         "specification_id": spec["id"]}), "failed")
        self.assertIn(canary, json.dumps(self.workspace.store.get_checkpoint(job["id"])))
        self.okay(self.client.delete("/api/projects/" + imported["project_id"], headers=self.headers))
        self.assertIsNone(self.workspace.store.get_checkpoint(job["id"]))
        retained = self.get("/api/jobs/" + job["id"])
        if retained.status_code == 200:
            self.assertIsNone(retained.json()["recovery_action"])
            self.assertNotIn(canary, retained.text)
        self.assertGreaterEqual(self.post(f"/api/jobs/{job['id']}/recover", {}).status_code, 400)
        self.restart()
        self.assertEqual(self.okay(self.get("/api/projects"))["projects"], [])
        self.assertGreaterEqual(self.post(f"/api/jobs/{job['id']}/recover", {}).status_code, 400)

    def test_blocked_project_delete_preserves_unsaved_report_recovery(self):
        imported = self.imported()
        with patch.object(self.workspace._review_store(), "save", side_effect=OSError("initial report save failed")):
            job = self.completed(self.post("/api/review", {"revision_id": imported["revision_id"], "use_ruff": False}), "failed")
        self.assertIsNotNone(self.workspace.store.get_checkpoint(job["id"]))
        with patch.object(self.workspace.store, "delete_revision_manuals", side_effect=ValueError("导出文件被占用，项目尚未删除")):
            blocked = self.client.delete("/api/projects/" + imported["project_id"], headers=self.headers)
            self.assertEqual(blocked.status_code, 400)
        self.assertEqual(self.get("/api/revisions/" + imported["revision_id"]).status_code, 200)
        self.assertIsNotNone(self.workspace.store.get_checkpoint(job["id"]), "A blocked deletion must retain the already completed report")
        retained = self.okay(self.get("/api/jobs/" + job["id"]))
        self.assertEqual(retained["recovery_action"], "save_review")
        self.assertFalse((retained.get("result") or {}).get("project_deleted"))
        with patch("reviewdesk.service.DeepSeekClient.complete") as complete:
            self.okay(self.post(f"/api/jobs/{job['id']}/recover", {}))
            complete.assert_not_called()

    @unittest.skipUnless(shutil.which("git"), "temporary Git fixture requires Git")
    def test_git_requirements_three_axes_external_fix_and_deletion_via_http(self):
        repo = self.root / "repo"
        repo.mkdir()

        def git(*args):
            result = subprocess.run([shutil.which("git"), "-C", str(repo), "-c", "user.name=HTTP Test",
                                     "-c", "user.email=test@example.invalid", "-c", "core.hooksPath=" + os.devnull, *args],
                                    capture_output=True, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return result.stdout.decode("utf-8").strip()

        git("init", "-b", "main")
        (repo / "lib.py").write_text("def calculate(text, items=[]):\n    items.append(text)\n    return eval(text)\n", encoding="utf-8")
        (repo / "caller.py").write_text("from lib import calculate\ndef run():\n    return calculate('1')\n", encoding="utf-8")
        (repo / "isolated.py").write_text("value = 1\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "base")
        base_commit = git("rev-parse", "HEAD")
        first = self.completed(self.post("/api/git/import", {"name": "HTTP Git", "repo_path": str(repo),
                                "base_ref": base_commit, "head_ref": base_commit}))["result"]
        baseline = self.completed(self.post("/api/review", {"revision_id": first["revision_id"], "use_ruff": False}))["result"]
        old_report = self.okay(self.get("/api/reviews/" + baseline["review_id"]))
        eval_index = next(i for i, f in enumerate(old_report["report"]["findings"]) if f["rule_id"] == "PY007")
        canary = "PRIVATE_GIT_CANARY_502"
        (repo / "lib.py").write_text("def calculate(text, items=[]):\n    items.append(text)\n    return len(items)  # " + canary + "\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "fix")
        head_commit = git("rev-parse", "HEAD")
        imported_job = self.completed(self.post("/api/git/import", {"name": "HTTP Git", "repo_path": str(repo),
            "base_ref": base_commit, "head_ref": head_commit, "project_id": first["project_id"]}))
        scope = imported_job["result"]
        self.assertEqual(scope["impact"]["analysis_paths"], ["caller.py", "lib.py"])
        self.assertIn(canary, self.get("/api/jobs/" + imported_job["id"]).text)
        spec = self.okay(self.post(f"/api/projects/{scope['project_id']}/specifications", {
            "text": "不得执行输入；返回元素数量。", "source": "interface_contract", "version": "1"}))
        request = {"revision_id": scope["revision_id"], "git_scope_id": scope["git_scope_id"], "specification_id": spec["id"],
                   "review_dimensions": ["robustness", "functionality", "efficiency"], "use_ruff": False}
        self.assertEqual(self.post("/api/review/preview", request | {"paths": ["isolated.py"]}).status_code, 400)
        self.assertEqual(self.post("/api/review/preview", request | {"revision_id": first["revision_id"]}).status_code, 400)
        target = self.completed(self.post("/api/review", request))["result"]
        report = self.okay(self.get("/api/reviews/" + target["review_id"]))["report"]
        self.assertEqual(report["git_scope"]["head_commit"], head_commit)
        self.assertEqual(report["coverage"]["selected_paths"], ["caller.py", "lib.py"])
        self.assertEqual(set(report["source_hashes"]), {"caller.py", "lib.py"})
        evidence = self.okay(self.post(f"/api/revisions/{scope['revision_id']}/evidence", self.evidence(
            scope["revision_id"], commit=head_commit, git_scope_id=scope["git_scope_id"])))
        mismatch = self.okay(self.post(f"/api/revisions/{scope['revision_id']}/evidence", self.evidence(
            scope["revision_id"], commit=base_commit)))
        self.assertEqual(mismatch["match_status"], "mismatched")
        self.assertEqual(evidence["match_status"], "matched")
        self.okay(self.post(f"/api/reviews/{baseline['review_id']}/findings", {"index": eval_index, "status": "accepted"}))
        finding = self.okay(self.get("/api/reviews/" + baseline["review_id"]))["report"]["findings"][eval_index]
        self.assertEqual(finding["verification_status"], "unverified")
        verification = {"index": eval_index, "verification_status": "supported", "method": "user_test",
                        "note": "人工确认移除 eval 并关联外部测试", "fix_commit": head_commit, "evidence_ids": [evidence["id"]]}
        self.okay(self.post(f"/api/reviews/{baseline['review_id']}/verification", verification))
        compared = self.okay(self.get(f"/api/review-comparison?base_review_id={baseline['review_id']}&target_review_id={target['review_id']}"))
        self.assertEqual(len(compared["verified_fixes"]), 1)
        self.assertEqual(len(self.okay(self.get(f"/api/reviews/{baseline['review_id']}/verification-events"))["events"]), 1)
        exported = self.okay(self.get(f"/api/reviews/{baseline['review_id']}/download?format=json"))
        self.assertEqual(exported["findings"][eval_index]["verification_record"]["fix_commit"], head_commit)
        self.okay(self.client.delete("/api/projects/" + scope["project_id"], headers=self.headers))
        self.assertGreaterEqual(self.get("/api/git/scopes/" + scope["git_scope_id"]).status_code, 400)
        retained = self.get("/api/jobs/" + imported_job["id"])
        self.assertNotIn(canary, retained.text)
        self.assertEqual(git("rev-parse", "HEAD"), head_commit)
        self.assertTrue((repo / "lib.py").exists())


if __name__ == "__main__":
    unittest.main()
