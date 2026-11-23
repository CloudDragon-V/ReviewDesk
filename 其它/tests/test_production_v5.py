"""Real temporary Git/SQLite checks for fixed production evidence boundaries."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from reviewdesk.git_review import LocalGit, changed_lines, classify_findings
from reviewdesk.models import Finding, ReviewResult, SourceFile
from reviewdesk.production_store import ProductionStore, bounded_json
from reviewdesk.production_workflow import ProductionWorkflow
from reviewdesk.review_store import ReviewStore
from reviewdesk.workbench import Workbench

ProductionWorkbench = Workbench if issubclass(Workbench, ProductionWorkflow) else type(
    "ProductionWorkbench", (ProductionWorkflow, Workbench), {})


class ProductionFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.credentials = patch("reviewdesk.storage.CredentialStore.get_key", return_value="")
        self.credentials.start()
        self.workbench = ProductionWorkbench(self.root / "data")

    def tearDown(self):
        self.workbench.close()
        self.credentials.stop()
        self.temp.cleanup()

    def finished(self, identifier):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            job = self.workbench.store.get_job(identifier)
            if job["status"] not in {"queued", "running"}:
                self.assertEqual(job["status"], "succeeded", job)
                return job["result"]
            time.sleep(.01)
        self.fail("temporary local task timed out")

    def import_files(self, name="production", content="def run(text):\n    return eval(text)\n", project_id=None):
        return self.finished(self.workbench.import_files(name, [{"path": "main.py", "content": content}],
                                                       project_id=project_id))

    def report(self, revision_id, *, findings=None):
        revision = self.workbench.get_revision(revision_id)
        report = ReviewResult(project_name=revision["project_name"], findings=([Finding(
            "main.py", 2, 2, "correctness", "high", "执行输入", "eval(text)", "验证输入", rule_id="PY001")]
            if findings is None else findings), source_hashes={s["path"]: s["sha256"] for s in revision["sources"]})
        return self.workbench._review_store().save(revision_id, report)

    def evidence(self, revision_id, **extra):
        revision = self.workbench.get_revision(revision_id)
        return {"kind": "test", "status": "passed", "environment": {"python": "test-fixture"},
                "source_hashes": {s["path"]: s["sha256"] for s in revision["sources"]},
                "exit_code": 0, "summary": "外部测试结果", **extra}


class ProductionTests(ProductionFixture):
    def test_specifications_are_immutable_project_scoped_and_bounded(self):
        first, second = self.import_files(), self.import_files("another")
        project = first["project_id"]
        spec = self.workbench.create_specification(project, {"text": "空输入返回 0", "version": "1"})
        self.assertEqual(spec["id"], self.workbench.create_specification(project, {"text": "空输入返回 0", "version": "1"})["id"])
        newer = self.workbench.create_specification(project, {"text": "空输入报错", "version": "2"})
        self.assertNotEqual(spec["id"], newer["id"])
        self.assertEqual(len(self.workbench.list_specifications(project)), 2)
        with self.assertRaises(ValueError):
            self.workbench.get_specification(second["project_id"], spec["id"])
        other = self.workbench.create_specification(second["project_id"], {"text": "空输入返回 0", "version": "1"})
        self.assertEqual(spec["id"], other["id"])
        for payload in ({"text": "x" * 8001}, {"text": "x", "source": "model"}, {"text": "x", "id": "forged"}):
            with self.assertRaises(ValueError):
                self.workbench.create_specification(project, payload)

    def test_external_evidence_keeps_failures_not_run_and_hash_mismatch_separate(self):
        revision = self.import_files()["revision_id"]
        good = self.workbench.import_evidence(revision, self.evidence(revision))
        self.assertEqual(good["match_status"], "matched")
        self.assertTrue(good["externally_reported"])
        failed = self.workbench.import_evidence(revision, self.evidence(revision, status="failed", exit_code=1))
        self.assertEqual(failed["status"], "failed")
        unrun = self.workbench.import_evidence(revision, self.evidence(revision, status="not_run", exit_code=None, environment={}))
        self.assertEqual(unrun["status"], "not_run")
        wrong = self.workbench.import_evidence(revision, self.evidence(revision, source_hashes={"main.py": "0" * 64}))
        self.assertEqual((wrong["status"], wrong["match_status"]), ("passed", "mismatched"))
        self.assertEqual(len(self.workbench.list_evidence(revision)), 4)
        for payload in (self.evidence(revision, source_hashes={"../secret.py": "0" * 64}),
                        self.evidence(revision, exit_code=1), self.evidence(revision, commit="HEAD"),
                        self.evidence(revision, environment={}), self.evidence(revision, metrics={"value": float("nan")})):
            with self.assertRaises(ValueError):
                self.workbench.import_evidence(revision, payload)

    def test_benchmark_requires_workload_units_and_sample_denominator(self):
        revision = self.import_files()["revision_id"]
        metrics = {"values": [10, 12], "repeats": 2, "unit": "ms", "workload": "1000 items"}
        result = self.workbench.import_evidence(revision, self.evidence(revision, kind="benchmark", metrics=metrics))
        self.assertEqual(result["metrics"], metrics)
        minimal = {"name": "duration", "values": [8], "unit": "ms", "workload": "1000 items"}
        result = self.workbench.import_evidence(revision, self.evidence(revision, kind="benchmark", metrics=minimal))
        self.assertEqual(result["metrics"]["repeats"], 1)
        self.assertNotIn("repeats", minimal)
        for broken in (metrics | {"repeats": 3}, metrics | {"values": [True]}, metrics | {"values": [-1, 2]},
                       metrics | {"unit": ""}, {}):
            with self.assertRaises(ValueError):
                self.workbench.import_evidence(revision, self.evidence(revision, kind="benchmark", metrics=broken))

    def test_import_and_compare_minimal_measurements_without_quality_gate(self):
        revision = self.import_files()["revision_id"]
        records = []
        for value in (12, 8):
            records.append(self.workbench.import_evidence(revision, self.evidence(revision, kind="benchmark",
                metrics={"name": "render", "values": [value], "unit": "frames/ms", "workload": "one screen"})))
        from reviewdesk.benchmark_comparison import compare_benchmarks
        result = compare_benchmarks(self.workbench, {"base_evidence_id": records[0]["id"],
            "target_evidence_id": records[1]["id"], "goal": "higher"})
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["changes"]["median"]["delta"], -4)
        self.assertEqual(result["outcome"], "regressed")
        self.assertEqual(result["comparison_basis"], "repeat_measurements")
        self.assertIsNone(result["target"]["summary"]["stdev"])

    def test_human_verification_is_audited_and_does_not_change_triage(self):
        revision = self.import_files()["revision_id"]
        report = self.report(revision)
        self.workbench.update_finding(report["id"], 0, "accepted")
        finding = self.workbench.get_review(report["id"])["report"]["findings"][0]
        self.assertEqual(finding.get("verification_status", "unverified"), "unverified")
        updated = self.workbench.verify_finding(report["id"], 0, {
            "verification_status": "supported", "method": "human_review", "note": "人工核对输入确实来自请求"})
        self.assertEqual(updated["report"]["findings"][0]["status"], "accepted")
        self.assertEqual(updated["report"]["findings"][0]["verification_status"], "supported")
        self.workbench.verify_finding(report["id"], 0, {
            "verification_status": "inconclusive", "method": "human_review", "note": "补充信息不足",
            "expected_event_id": updated["verification_event"]["id"]})
        self.assertEqual(len(self.workbench.list_verification_events(report["id"])), 2)
        evidence = self.workbench.import_evidence(revision, self.evidence(revision, source_hashes={"main.py": "0" * 64}))
        with self.assertRaises(ValueError):
            self.workbench.verify_finding(report["id"], 0, {"verification_status": "supported", "method": "user_test",
                                                          "note": "wrong version", "evidence_ids": [evidence["id"]]})
        with self.assertRaises(ValueError):
            self.workbench.verify_finding(report["id"], 0, {"verification_status": "supported", "method": "human_review",
                                                          "note": "不能假定修复", "fix_commit": "a" * 40})

    def test_report_absence_is_unreviewed_and_matching_is_one_to_one(self):
        revision = self.import_files()["revision_id"]
        before = self.report(revision)
        after = self.report(revision, findings=[])
        result = self.workbench.compare_reviews(before["id"], after["id"])
        self.assertEqual(len(result["not_rechecked"]), 1)
        self.assertEqual(result["verified_fixes"], [])
        same = self.report(revision)
        self.assertEqual(len(self.workbench.compare_reviews(before["id"], same["id"])["still_present"]), 1)
        another = self.report(self.import_files("other")["revision_id"])
        with self.assertRaises(ValueError):
            self.workbench.compare_reviews(before["id"], another["id"])

    def test_delete_cleans_production_records_and_event_links(self):
        imported = self.import_files()
        report = self.report(imported["revision_id"])
        self.workbench.create_specification(imported["project_id"], {"text": "契约"})
        self.workbench.import_evidence(imported["revision_id"], self.evidence(imported["revision_id"]))
        self.workbench.verify_finding(report["id"], 0, {"verification_status": "supported", "method": "human_review", "note": "人工检查"})
        self.workbench.delete_production_project(imported["project_id"])
        self.workbench.delete_project(imported["project_id"])
        self.assertEqual(ProductionStore(self.root / "data" / "production.db").list("evidence", project_id=imported["project_id"]), [])
        with self.assertRaises(ValueError):
            self.workbench.get_review(report["id"])

    def test_bounded_json_rejects_nonfinite_or_oversized_data(self):
        for value in ({"x": float("inf")}, {"x": "a" * 1000}, {"x": object()}):
            with self.assertRaises(ValueError):
                bounded_json(value, 512)


@unittest.skipUnless(shutil.which("git"), "Git unavailable; separate missing-Git test covers readable error")
class GitProductionTests(ProductionFixture):
    def git(self, *args, input=None):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        result = subprocess.run([shutil.which("git"), "-C", str(self.repo), "-c", "user.name=ReviewDesk Test",
                                 "-c", "user.email=test@example.invalid", "-c", "core.hooksPath=" + os.devnull, *args],
                                input=input, capture_output=True, check=True, env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return result.stdout.decode("utf-8").strip()

    def repository(self):
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        (self.repo / "lib.py").write_text("def calculate(value):\n    return value\n", encoding="utf-8")
        (self.repo / "caller.py").write_text("from lib import calculate\ndef run():\n    return calculate(1)\n", encoding="utf-8")
        (self.repo / "unrelated.py").write_text("answer = 42\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "lib.py").write_text("def calculate(value):\n    return value + 1\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "change")
        self.head = self.git("rev-parse", "HEAD")

    def test_fixed_git_import_double_sided_lines_dirty_exclusion_and_real_call_impact(self):
        self.repository()
        (self.repo / "caller.py").write_text("raise RuntimeError('DO NOT EXECUTE')\n", encoding="utf-8")
        (self.repo / "dirty.py").write_text("raise RuntimeError('DO NOT EXECUTE')\n", encoding="utf-8")
        status_before = self.git("status", "--porcelain")
        result = self.finished(self.workbench.import_git({"name": "git project", "repo_path": str(self.repo),
                                                        "base_ref": self.base, "head_ref": "HEAD"}))
        self.assertEqual((result["head_commit"], result["merge_base_commit"]), (self.head, self.base))
        self.assertTrue(result["workspace"]["dirty"])
        revision = self.workbench.get_revision(result["target_revision_id"])
        sources = {s["path"]: s["content"] for s in revision["sources"]}
        self.assertIn("calculate(1)", sources["caller.py"])
        self.assertNotIn("dirty.py", sources)
        self.assertIsNone(revision["source_path"])
        self.assertEqual(status_before, self.git("status", "--porcelain"))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        self.assertEqual(result["impact"]["changed_paths"], ["lib.py"])
        self.assertEqual(result["impact"]["analysis_paths"], ["caller.py", "lib.py"])
        hunk = result["changes"][0]["hunks"][0]
        self.assertEqual((hunk["old_start"], hunk["new_start"]), (2, 2))
        self.assertEqual([r["kind"] for r in hunk["lines"]], ["deleted", "added"])
        findings = [{"path": "lib.py", "start_line": 2, "end_line": 2}, {"path": "lib.py", "start_line": 1, "end_line": 1},
                    {"path": "unrelated.py", "start_line": 1, "end_line": 1}]
        self.assertEqual([r["origin"] for r in classify_findings(findings, result)], ["changed", "impact", "outside"])
        incomplete = {"changes": [{"path": "lib.py", "hunks": [], "hunks_truncated": True}],
                      "impact": {"analysis_paths": ["lib.py"]}}
        self.assertFalse(classify_findings(findings[:1], incomplete)[0]["classification_complete"])

    def test_queued_import_remains_fixed_when_head_moves(self):
        self.repository()
        gate = threading.Event()
        busy = self.workbench.submit("test_gate", lambda _: (gate.wait(10), {"ok": True})[1])
        try:
            job = self.workbench.import_git({"name": "fixed", "repo_path": str(self.repo), "base_ref": self.base, "head_ref": "HEAD"})
            (self.repo / "lib.py").write_text("value = 'later'\n", encoding="utf-8")
            self.git("add", ".")
            self.git("commit", "-m", "later")
        finally:
            gate.set()
        self.finished(busy)
        result = self.finished(job)
        self.assertEqual(result["head_commit"], self.head)
        self.assertNotEqual(result["head_commit"], self.git("rev-parse", "HEAD"))
        self.assertIn("value + 1", next(s["content"] for s in self.workbench.get_revision(result["revision_id"])["sources"] if s["path"] == "lib.py"))

    def test_git_evidence_commit_and_scope_checks_and_verified_fix(self):
        self.repository()
        first = self.finished(self.workbench.import_git({"name": "fix", "repo_path": str(self.repo), "base_ref": self.base, "head_ref": self.base}))
        original = self.report(first["revision_id"], findings=[Finding("lib.py", 2, 2, "correctness", "high", "缺少增量", "return value", "增加 1")])
        second = self.finished(self.workbench.import_git({"name": "fix", "repo_path": str(self.repo), "base_ref": self.base,
                                                         "head_ref": self.head, "project_id": first["project_id"]}))
        evidence = self.workbench.import_evidence(second["revision_id"], self.evidence(second["revision_id"], commit=self.head, git_scope_id=second["git_scope_id"]))
        self.assertEqual(evidence["match_status"], "matched")
        wrong = self.workbench.import_evidence(second["revision_id"], self.evidence(second["revision_id"], commit=self.base))
        self.assertEqual(wrong["match_status"], "mismatched")
        with self.assertRaises(ValueError):
            self.workbench.import_evidence(second["revision_id"], self.evidence(second["revision_id"], commit=self.head, git_scope_id=first["git_scope_id"]))
        self.workbench.verify_finding(original["id"], 0, {"verification_status": "supported", "method": "user_test",
            "note": "人工核对新提交并导入边界测试", "evidence_ids": [evidence["id"]], "fix_commit": self.head})
        after = self.report(second["revision_id"], findings=[])
        comparison = self.workbench.compare_reviews(original["id"], after["id"])
        self.assertEqual(len(comparison["verified_fixes"]), 1)
        self.assertEqual(comparison["not_rechecked"], [])

    def test_merge_base_preserved_and_nonancestor_base_does_not_pollute_diff(self):
        self.repository()
        self.git("checkout", "-b", "side", self.base)
        (self.repo / "unrelated.py").write_text("answer = 99\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "side")
        side = self.git("rev-parse", "HEAD")
        result = self.finished(self.workbench.import_git({"name": "merge", "repo_path": str(self.repo), "base_ref": side, "head_ref": self.head}))
        self.assertEqual(result["base_commit"], side)
        self.assertEqual(result["comparison_base_commit"], self.base)
        self.assertEqual(result["impact"]["changed_paths"], ["lib.py"])
        self.assertEqual(self.git("rev-parse", "HEAD"), side)

    def test_deleted_file_has_old_side_and_no_full_project_fallback(self):
        self.repository()
        (self.repo / "unrelated.py").unlink()
        self.git("add", "-A")
        self.git("commit", "-m", "delete isolated")
        result = self.finished(self.workbench.import_git({"name": "deleted", "repo_path": str(self.repo), "base_ref": self.head, "head_ref": "HEAD"}))
        self.assertEqual(result["impact"]["analysis_paths"], [])
        self.assertEqual(result["changes"][0]["status"], "deleted")
        self.assertEqual(result["changes"][0]["hunks"][0]["new_count"], 0)

    def test_missing_git_and_illegal_ref_are_readable(self):
        self.repository()
        with patch("reviewdesk.git_review.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "未找到 Git"):
                LocalGit(str(self.repo))
        with self.assertRaises(ValueError):
            LocalGit(str(self.repo)).commit("--upload-pack=bad")
        with self.assertRaises(ValueError):
            LocalGit(str(self.repo)).run("checkout", "main")

    def test_object_reader_skips_symlink_sensitive_and_nonpython_without_execution(self):
        self.repository()
        (self.repo / "secret_config.py").write_text("password = 'not-for-review'\n", encoding="utf-8")
        (self.repo / "large.py").write_text("#" + "x" * (256 * 1024), encoding="utf-8")
        (self.repo / "payload.py").write_text("from pathlib import Path\nPath('executed.txt').write_text('bad')\n", encoding="utf-8")
        (self.repo / "settings.json").write_text('{"api_key":"not-for-review"}', encoding="utf-8")
        self.git("add", ".")
        blob = self.git("hash-object", "-w", "--stdin", input=b"../../outside.py")
        self.git("update-index", "--add", "--cacheinfo", "120000," + blob + ",link.py")
        self.git("commit", "-m", "unsupported entries")
        result = self.finished(self.workbench.import_git({"name": "policy", "repo_path": str(self.repo), "base_ref": self.base, "head_ref": "HEAD"}))
        paths = {s["path"] for s in self.workbench.get_revision(result["revision_id"])["sources"]}
        self.assertIn("payload.py", paths)
        self.assertFalse(paths & {"secret_config.py", "link.py", "settings.json", "large.py"})
        self.assertFalse((self.repo / "executed.txt").exists())
        self.assertTrue(any("不在支持范围" in text for text in result["limitations"]))

    def test_git_rename_and_move_with_edit_keep_both_sides_as_documented(self):
        self.repository()
        self.git("mv", "lib.py", "renamed.py")
        self.git("commit", "-m", "rename")
        renamed_commit = self.git("rev-parse", "HEAD")
        first = self.finished(self.workbench.import_git({"name": "moves", "repo_path": str(self.repo),
            "base_ref": self.head, "head_ref": renamed_commit}))
        changes = {item["path"]: item for item in first["changes"]}
        self.assertEqual((changes["lib.py"]["status"], changes["renamed.py"]["status"]), ("deleted", "added"))
        self.assertTrue(all(row["new_line"] is None for h in changes["lib.py"]["hunks"] for row in h["lines"]))
        self.assertTrue(all(row["old_line"] is None for h in changes["renamed.py"]["hunks"] for row in h["lines"]))
        (self.repo / "package").mkdir()
        self.git("mv", "renamed.py", "package/moved.py")
        (self.repo / "package" / "moved.py").write_text("def calculate(value):\n    return value + 10\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "move and edit")
        second = self.finished(self.workbench.import_git({"name": "moves", "repo_path": str(self.repo),
            "base_ref": renamed_commit, "head_ref": "HEAD", "project_id": first["project_id"]}))
        changes = {item["path"]: item for item in second["changes"]}
        self.assertEqual(changes["renamed.py"]["status"], "deleted")
        self.assertEqual(changes["package/moved.py"]["status"], "added")
        self.assertIn("value + 10", changes["package/moved.py"]["hunks"][0]["lines"][1]["text"])
        self.assertTrue(any("不推断重命名" in note for note in second["limitations"]))


class ReviewStoreMigrationTests(unittest.TestCase):
    def test_concurrent_verification_only_one_current_event_is_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ReviewStore(Path(directory) / "reviews.db")
            report = store.save("revision", ReviewResult("conflict", findings=[Finding(
                "a.py", 1, 1, "correctness", "medium", "candidate", "code", "inspect")]))
            base = {"verification_status": "supported", "method": "human_review", "note": "initial"}
            first = store.update_verification(report["id"], 0, base)
            expected = first["verification_event"]["id"]

            def update(status):
                try:
                    return store.update_verification(report["id"], 0, base | {"verification_status": status},
                                                     expected_event_id=expected)
                except ValueError as exc:
                    return str(exc)

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(update, ["refuted", "inconclusive"]))
            self.assertEqual(sum(isinstance(item, dict) for item in results), 1)
            self.assertEqual(len(store.list_verification_events(report["id"])), 2)
            self.assertIn("没有覆盖", next(item for item in results if isinstance(item, str)))
            with self.assertRaises(ValueError):
                store.update_verification(report["id"], 0, base)

    def test_v1_backup_idempotent_concurrent_save_and_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reviews.db"
            report = ReviewResult("legacy")
            with closing(sqlite3.connect(path)) as db:
                with db:
                    db.execute("CREATE TABLE reviews(id TEXT PRIMARY KEY,revision_id TEXT NOT NULL,created_at TEXT NOT NULL,report_json TEXT NOT NULL)")
                    db.execute("INSERT INTO reviews VALUES(?,?,?,?)", ("old", "revision", report.created_at, json.dumps(report.to_dict())))
                    db.execute("PRAGMA user_version=1")
            store = ReviewStore(path)
            self.assertTrue(path.with_name("reviews.db.v1-backup.sqlite").exists())
            self.assertEqual(store.get("old")["report"]["project_name"], "legacy")
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: store.save("revision", report, task_id="same-job"), range(8)))
            self.assertEqual(len({r["id"] for r in results}), 1)
            self.assertEqual(len(store.list("revision")), 2)
            with self.assertRaises(ValueError):
                store.save("other-revision", report, task_id="same-job")
            store.delete_revisions(["revision"])
            self.assertEqual(store.list("revision"), [])
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM review_tasks").fetchone()[0], 0)

    def test_diff_physical_lines_and_bounded_long_line(self):
        before = [SourceFile("a.py", "value = '\u2028'\nold = 1\n")]
        after = [SourceFile("a.py", "value = '\u2028'\nnew = 2\n")]
        changes, _ = changed_lines(before, after)
        self.assertEqual(changes[0]["hunks"][0]["new_start"], 2)
        changes, limitations = changed_lines([], [SourceFile("a.py", "x" * 3000)])
        self.assertTrue(changes[0]["hunks"][0]["lines"][0]["text_truncated"])
        self.assertTrue(limitations)


if __name__ == "__main__":
    unittest.main()
