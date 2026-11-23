"""Project journal integration checks against existing SQLite and HTTP workflows."""

from unittest.mock import patch

from fastapi.testclient import TestClient
from reviewdesk.models import ReviewResult, Usage
from reviewdesk.web_api import create_app
from test_production_v5 import ProductionFixture


class ReviewJournalTests(ProductionFixture):
    def test_real_workflow_and_previous_project_history_after_restart(self):
        first = self.import_files()
        project_id, original = first["project_id"], first["revision_id"]
        # Re-import an identical snapshot; it must keep its original creation job.
        self.assertFalse(self.import_files(project_id=project_id)["created"])
        job_id = self.workbench.generate_review({"revision_id": original, "use_ai": False, "use_ruff": False})
        review_id = self.finished(job_id)["review_id"]
        report = self.workbench.get_review(review_id)["report"]
        self.assertTrue(report["findings"])
        steps = [{"actor": "仓管员", "title": "领料", "detail": "领用电池", "sim_minute": 120, "status": "succeeded"}]
        evidence = self.workbench.import_evidence(original, self.evidence(original,
            metrics={"run_id": "factory-run-1", "lab_events": steps}, summary="一次工厂运行"))
        self.workbench.verify_finding(review_id, 0, {"verification_status": "supported",
            "method": "user_test", "evidence_ids": [evidence["id"]], "note": "检查测试记录"})
        opened = self.workbench.open_editor(original, "main.py")
        save = {"revision_id": original, "path": "main.py", "expected_sha256": opened["expected_sha256"]}
        self.finished(self.workbench.save_editor(save | {"content": opened["content"]}))
        edit_job = self.workbench.save_editor(save | {"content": "def run(text):\n    return text\n"})
        edited = self.finished(edit_job)["revision_id"]
        self.import_files(name="另一个项目")

        self.workbench.close()
        front = self.root / "front"
        front.mkdir()
        (front / "index.html").write_text("test", encoding="utf-8")
        with TestClient(create_app(self.root / "data", front), base_url="http://127.0.0.1") as client:
            endpoint = f"/api/projects/{project_id}/journal"
            self.assertEqual(client.get(endpoint).status_code, 403)
            headers = {"X-ReviewDesk-Token": client.get("/api/bootstrap").json()["token"]}
            response = client.get(endpoint, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(client.get(endpoint, headers=headers, params={"limit": 101}).status_code, 422)
            result = response.json()
        self.assertEqual(result["project_id"], project_id)
        self.assertIsNone(result["next_cursor"])
        edit, check, external, review, imported = result["events"]
        self.assertEqual([e["kind"] for e in result["events"]], ["edit", "verification", "evidence", "review", "import"])
        self.assertEqual((imported["revision_id"], imported["file_count"]), (original, 1))
        self.assertEqual((edit["revision_id"], edit["path"], edit["job_id"]), (edited, "main.py", edit_job))
        self.assertEqual((review["review_id"], review["job_id"], review["mode"], review["finding_count"]),
                         (review_id, job_id, "local", len(report["findings"])))
        self.assertEqual((check["review_id"], check["finding_index"], check["evidence_ids"]), (review_id, 0, [evidence["id"]]))
        self.assertEqual((external["evidence_id"], external["lab_events"], external["created_at"]),
                         (evidence["id"], steps, evidence["created_at"]))
        self.assertNotIn("expected_sha256", str(result))
        self.assertNotIn("source_hashes", str(result))

    def test_pagination_with_ties_and_new_activity_between_pages(self):
        first, other = self.import_files(), self.import_files(name="another")
        project, revision = first["project_id"], first["revision_id"]
        evidence = self.evidence(revision, status="failed", exit_code=2)
        with patch("reviewdesk.production_store.utc_now", return_value="2030-01-01T00:00:00+00:00"):
            for _ in range(5):
                self.workbench.import_evidence(revision, evidence)
        complete = self.workbench.project_journal(project)
        page = self.workbench.project_journal(project, 2)
        seen = list(page["events"])
        with patch("reviewdesk.production_store.utc_now", return_value="2030-01-02T00:00:00+00:00"):
            self.workbench.import_evidence(revision, evidence)
        with self.assertRaises(ValueError):
            self.workbench.project_journal(other["project_id"], 2, page["next_cursor"])
        while page["next_cursor"]:
            page = self.workbench.project_journal(project, 2, page["next_cursor"])
            seen.extend(page["events"])
        self.assertEqual(seen, complete["events"])
        self.assertEqual(len({event["id"] for event in seen}), 6)
        self.assertEqual(seen[0]["status"], "failed")
        self.assertEqual(len(self.workbench.project_journal(other["project_id"])["events"]), 1)
        with self.assertRaises(ValueError):
            self.workbench.project_journal("missing")

    def test_model_and_unlinked_historical_revision_and_report(self):
        first = self.import_files()
        project = first["project_id"]
        with self.workbench.store.connect() as db:
            db.execute("DELETE FROM jobs WHERE kind = 'import'")
        report = ReviewResult(project_name="production", mode="partial", usage=Usage(model="gpt-fixture"))
        saved = self.workbench._review_store().save(first["revision_id"], report)
        review, revision = self.workbench.project_journal(project)["events"]
        self.assertEqual((review["kind"], review["review_id"], review["mode"], review["model"], review["finding_count"]),
                         ("review", saved["id"], "partial", "gpt-fixture", 0))
        self.assertIsNone(review["job_id"])
        self.assertEqual(revision["kind"], "revision")
        self.assertNotIn("job_id", revision)
