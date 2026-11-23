"""Synthetic external records exercise comparability; no reviewed code runs."""

from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from reviewdesk.benchmark_comparison import compare_benchmarks
from reviewdesk.production_store import ProductionStore


class BenchmarkComparisonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = ProductionStore(Path(self.temp.name) / "production.db")
        self.revisions = {}
        for revision_id, content in (("before", "value = 1\n"), ("after", "value = 2\n")):
            self.revisions[revision_id] = {"project_id": "project", "revision_id": revision_id,
                                          "sources": [{"path": "main.py", "sha256": hashlib.sha256(content.encode()).hexdigest()}]}
        self.workspace = SimpleNamespace(_production_store=lambda: self.store,
                                         knowledge=SimpleNamespace(get_revision=self.revision))
        self.environment = {"os": "synthetic-os", "hardware": "synthetic-cpu-ram", "runtime": "synthetic-python"}
        self.base = self.save("before", values=[10, 12, 11])
        self.target = self.save("after", values=[7, 9, 8])
        self.before_test = self.save("before", kind="test")
        self.after_test = self.save("after", kind="test")
        self.request = {"base_evidence_id": self.base["id"], "target_evidence_id": self.target["id"],
                        "correctness_evidence_ids": [self.before_test["id"], self.after_test["id"]], "goal": "lower"}

    def tearDown(self):
        self.temp.cleanup()

    def revision(self, identifier):
        if identifier not in self.revisions:
            raise ValueError("missing synthetic snapshot")
        return self.revisions[identifier]

    def save(self, revision_id, *, kind="benchmark", values=None, project="project", changes=None):
        metrics = ({"name": "latency", "values": values or [10, 12], "repeats": len(values or [10, 12]),
                    "unit": "ms", "workload": "synthetic: 1000 identical inputs", "warmup": {"iterations": 1, "excluded": True}}
                   if kind == "benchmark" else {"quality_checks": ["functionality", "robustness"]})
        record = {"kind": kind, "status": "passed", "exit_code": 0, "match_status": "matched",
                  "source_hashes": {s["path"]: s["sha256"] for s in self.revisions[revision_id]["sources"]},
                  "commit": None, "environment": self.environment.copy(), "metrics": metrics,
                  "command": "synthetic fixture; never execute", "externally_reported": True}
        record.update(changes or {})
        return self.store.save("evidence", project, record, revision_id=revision_id)

    def changed(self, record, **changes):
        copy = deepcopy(record)
        copy.update(changes)
        for key in ("id", "created_at"):
            copy.pop(key, None)
        return self.store.save("evidence", copy["project_id"], copy, revision_id=copy["revision_id"])

    def compare(self, **changes):
        return compare_benchmarks(self.workspace, self.request | changes)

    def assert_blocked(self, result, fragment):
        self.assertFalse(result["comparable"])
        self.assertIsNone(result["changes"])
        self.assertEqual(result["outcome"], "unknown")
        self.assertTrue(any(fragment in reason for reason in result["reasons"]), result["reasons"])

    def test_comparable_reports_denominators_sample_statistics_and_external_limits(self):
        count = len(self.store.list("evidence"))
        result = self.compare()
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertTrue(result["externally_reported"])
        self.assertFalse(result["independently_executed"])
        self.assertEqual(result["metric_name"], "latency")
        self.assertEqual(result["unit"], "ms")
        self.assertEqual(result["base"]["summary"], {"n": 3, "min": 10, "median": 11, "max": 12, "stdev": 1})
        self.assertEqual(result["target"]["summary"]["median"], 8)
        self.assertEqual(result["changes"]["median"]["delta"], -3)
        self.assertAlmostEqual(result["changes"]["median"]["percent_change"], -3 / 11 * 100)
        self.assertEqual(result["outcome"], "improved")
        self.assertEqual(result["correctness"]["base_evidence_ids"], [self.before_test["id"]])
        self.assertIsNone(result["correctness"]["coverage_complete"])
        self.assertEqual(len(self.store.list("evidence")), count)

    def test_regression_unchanged_and_higher_goal_are_explicit(self):
        slower = self.save("after", values=[20, 22, 21])
        regression = self.compare(target_evidence_id=slower["id"])
        self.assertEqual(regression["outcome"], "regressed")
        self.assertTrue(all(change["outcome"] == "regressed" for change in regression["changes"].values()))
        self.assertEqual(self.compare(target_evidence_id=slower["id"], goal="higher")["outcome"], "improved")
        same = self.save("after", values=[10, 12, 11])
        result = self.compare(target_evidence_id=same["id"])
        self.assertEqual(result["outcome"], "unchanged")
        self.assertEqual(result["changes"]["median"]["percent_change"], 0)

    def test_environment_metric_unit_workload_and_warmup_must_match(self):
        for field, value, fragment in (("name", "memory_peak", "指标名不同"), ("unit", "s", "单位不同"),
                                       ("workload", "different workload", "工作负载不同"),
                                       ("warmup", {"iterations": 3, "excluded": True}, "预热策略不同")):
            record = self.changed(self.target, metrics=self.target["metrics"] | {field: value})
            with self.subTest(field=field):
                self.assert_blocked(self.compare(target_evidence_id=record["id"]), fragment)
        record = self.changed(self.target, environment=self.environment | {"hardware": "other CPU"})
        self.assert_blocked(self.compare(target_evidence_id=record["id"]), "运行环境不同")

    def test_metric_identity_is_required_and_optional_setup_can_be_omitted(self):
        for field in ("name", "unit", "workload"):
            metrics = deepcopy(self.target["metrics"])
            metrics.pop(field)
            record = self.changed(self.target, metrics=metrics)
            with self.subTest(field=field):
                self.assert_blocked(self.compare(target_evidence_id=record["id"]), field)
        record = self.changed(self.target, environment={"runtime": "synthetic-python"})
        self.assert_blocked(self.compare(target_evidence_id=record["id"]), "运行环境不同")
        other = self.changed(self.base, environment={"runtime": "synthetic-python"})
        self.assertTrue(self.compare(base_evidence_id=other["id"], target_evidence_id=record["id"])["comparable"])
        bare = []
        for record in (self.base, self.target):
            metrics = {key: value for key, value in record["metrics"].items() if key not in {"warmup", "repeats"}}
            bare.append(self.changed(record, metrics=metrics))
        result = self.compare(base_evidence_id=bare[0]["id"], target_evidence_id=bare[1]["id"])
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["target"]["summary"]["n"], 3)
        missing_warmup = self.compare(target_evidence_id=bare[1]["id"])
        self.assert_blocked(missing_warmup, "预热策略不同")
        warm = self.changed(self.target, metrics=self.target["metrics"] | {"warmup": {"iterations": 1, "excluded": False}})
        self.assert_blocked(self.compare(target_evidence_id=warm["id"]), "excluded=true")

    def test_source_hashes_are_rechecked_even_when_saved_match_flag_says_matched(self):
        wrong = self.changed(self.target, source_hashes={"main.py": "0" * 64})
        self.assert_blocked(self.compare(target_evidence_id=wrong["id"]), "源文件哈希未完整匹配")
        missing = self.changed(self.target, source_hashes={})
        self.assert_blocked(self.compare(target_evidence_id=missing["id"]), "源文件哈希未完整匹配")
        mismatch = self.changed(self.target, match_status="mismatched")
        self.assert_blocked(self.compare(target_evidence_id=mismatch["id"]), "未通过源码/提交匹配")

    def test_commit_is_rechecked_against_registered_scope(self):
        commits = {"before": "a" * 40, "after": "b" * 40}
        scopes = {}
        for revision, commit in commits.items():
            scopes[revision] = self.store.save("git_scope", "project", {"target_revision_id": revision, "head_commit": commit}, revision_id=revision)
        base = self.changed(self.base, commit=commits["before"], git_scope_id=scopes["before"]["id"])
        target = self.changed(self.target, commit=commits["after"], git_scope_id=scopes["after"]["id"])
        first = self.changed(self.before_test, commit=commits["before"])
        second = self.changed(self.after_test, commit=commits["after"])
        request = {"base_evidence_id": base["id"], "target_evidence_id": target["id"],
                   "correctness_evidence_ids": [first["id"], second["id"]]}
        result = self.compare(**request)
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["base"]["version_basis"], "commit_and_source_hashes")
        wrong = self.changed(target, commit="c" * 40)
        self.assert_blocked(self.compare(**(request | {"target_evidence_id": wrong["id"]})), "提交未匹配")

    def test_correctness_records_are_optional_context(self):
        result = self.compare(correctness_evidence_ids=[])
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["correctness"]["base_checks"], [])
        self.assertEqual(result["correctness"]["target_evidence_ids"], [])
        self.assertTrue(self.compare(correctness_evidence_ids=[self.before_test["id"]])["comparable"])
        only_function = self.changed(self.after_test, metrics={"quality_checks": ["functionality"]})
        result = self.compare(correctness_evidence_ids=[self.before_test["id"], only_function["id"]])
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["correctness"]["target_checks"], ["functionality"])
        object_checks = self.changed(self.after_test, metrics={"quality_checks": {"functionality": True, "robustness": False}})
        result = self.compare(correctness_evidence_ids=[object_checks["id"]])
        self.assertTrue(result["comparable"])
        self.assertEqual(result["correctness"]["target_checks"], ["functionality"])
        robust = self.changed(self.after_test, metrics={"quality_checks": ["robustness"]})
        result = self.compare(correctness_evidence_ids=[self.before_test["id"], only_function["id"], robust["id"]])
        self.assertTrue(result["comparable"], result["reasons"])

    def test_failed_wrong_version_or_environment_test_does_not_support_correctness(self):
        for change in ({"status": "failed", "exit_code": 1}, {"match_status": "mismatched"},
                       {"source_hashes": {"main.py": "0" * 64}}, {"environment": self.environment | {"os": "another"}},
                       {"commit": "d" * 40}, {"kind": "profile"}):
            test = self.changed(self.after_test, **change)
            with self.subTest(change=change):
                result = self.compare(correctness_evidence_ids=[self.before_test["id"], test["id"]])
                self.assertTrue(result["comparable"], result["reasons"])
                self.assertEqual(result["correctness"]["target_evidence_ids"], [])
                self.assertEqual(result["correctness"]["target_checks"], [])

    def test_zero_baseline_keeps_absolute_difference_but_no_percentage(self):
        zero = self.save("before", values=[0, 0])
        result = self.compare(base_evidence_id=zero["id"])
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["changes"]["median"]["delta"], 8)
        self.assertIsNone(result["changes"]["median"]["percent_change"])
        self.assertEqual(result["outcome"], "regressed")

    def test_single_measurement_is_comparable_but_repeat_mismatch_is_rejected(self):
        once = self.save("after", values=[8])
        result = self.compare(target_evidence_id=once["id"])
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["target"]["summary"]["n"], 1)
        self.assertIsNone(result["target"]["summary"]["stdev"])
        self.assertEqual(result["changes"]["median"]["delta"], -3)
        wrong = self.changed(self.target, metrics=self.target["metrics"] | {"repeats": 99})
        self.assert_blocked(self.compare(target_evidence_id=wrong["id"]), "样本数不一致")

    def test_negative_bool_nonfinite_and_extreme_measurements_fail_closed(self):
        for values in ([-1, 2], [True, 2]):
            record = self.changed(self.target, metrics=self.target["metrics"] | {"values": values, "repeats": 2})
            result = self.compare(target_evidence_id=record["id"])
            self.assertFalse(result["comparable"])
            self.assertIsNone(result["target"]["summary"])
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.assertRaises(ValueError):
                self.changed(self.target, metrics=self.target["metrics"] | {"values": [1, value]})
        enormous = self.save("after", values=[1e308, 1e308])
        result = self.compare(target_evidence_id=enormous["id"])
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["target"]["summary"]["median"], 1e308)
        self.assertIsNone(result["changes"]["median"]["percent_change"])

    def test_independent_measurements_of_the_same_source_are_comparable(self):
        self.assert_blocked(self.compare(target_evidence_id=self.base["id"]), "同一条证据")
        duplicate = self.save("before", values=[7, 8, 9])
        result = self.compare(target_evidence_id=duplicate["id"])
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["comparison_basis"], "repeat_measurements")
        self.assertEqual(result["changes"]["median"]["delta"], -3)
        self.revisions["after"]["sources"] = deepcopy(self.revisions["before"]["sources"])
        duplicate_revision = self.save("after", values=[7, 8, 9])
        self.assertTrue(self.compare(target_evidence_id=duplicate_revision["id"])["comparable"])

    def test_goal_is_explicit_and_matching_custom_units_are_supported(self):
        self.assert_blocked(self.compare(goal="automatic"), "目标必须明确")
        custom = self.changed(self.target, metrics=self.target["metrics"] | {"unit": "custom score"})
        self.assert_blocked(self.compare(target_evidence_id=custom["id"]), "单位不同")
        base = self.changed(self.base, metrics=self.base["metrics"] | {"unit": "custom score"})
        result = self.compare(base_evidence_id=base["id"], target_evidence_id=custom["id"])
        self.assertTrue(result["comparable"], result["reasons"])
        self.assertEqual(result["unit"], "custom score")

    def test_failed_unrun_or_wrong_evidence_kind_cannot_be_benchmarks(self):
        for change in ({"status": "failed", "exit_code": 1}, {"status": "not_run"}, {"kind": "test"}):
            record = self.changed(self.target, **change)
            with self.subTest(change=change):
                self.assert_blocked(self.compare(target_evidence_id=record["id"]), "benchmark 记录")

    def test_cross_project_missing_and_duplicate_ids_are_rejected(self):
        other = self.save("after", project="another")
        with self.assertRaises(ValueError):
            self.compare(target_evidence_id=other["id"])
        other_test = self.save("after", kind="test", project="another")
        with self.assertRaises(ValueError):
            self.compare(correctness_evidence_ids=[other_test["id"]])
        with self.assertRaises(ValueError):
            self.compare(target_evidence_id="absent")
        with self.assertRaises(ValueError):
            self.compare(correctness_evidence_ids=[self.before_test["id"], self.before_test["id"]])


if __name__ == "__main__":
    unittest.main()
