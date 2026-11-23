"""Offline v5 contracts, counterevidence and requirement-to-request regressions."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from reviewdesk.analysis import analyze_sources
from reviewdesk.api import ApiError
from reviewdesk.context import estimate_tokens
from reviewdesk.models import Analysis, Context, Finding, ReviewResult, SourceFile, Usage
from reviewdesk.quality_dimensions import (DIMENSIONS, TASKS, annotate_static_finding,
                                           normalize_review_dimensions, normalize_specification)
from reviewdesk.service import (ReviewService, merge_findings, render_report,
                                review_context_evidence, targeted_review_evidence, validate_findings)
from reviewdesk.storage import ReportStore, result_from_dict


def analyze(code):
    return analyze_sources([SourceFile("sample.py", textwrap.dedent(code).lstrip("\n"))])


def rules(code):
    return {finding.rule_id: finding for finding in analyze(code).findings}


class QualityContractTests(unittest.TestCase):
    def test_dimensions_are_independent_of_legacy_category_and_severity(self):
        finding = Finding("a.py", 1, 1, "optimization", "high", "title", "code", "fix")
        self.assertEqual(annotate_static_finding(finding).review_dimensions, [])
        self.assertEqual(annotate_static_finding(replace(finding, rule_id="PY006")).review_dimensions,
                         ["robustness", "functionality"])
        self.assertEqual(annotate_static_finding(replace(finding, rule_id="PY011")).review_dimensions, [])
        self.assertEqual(normalize_review_dimensions(["efficiency", "robustness"]),
                         ["robustness", "efficiency"])
        for invalid in ([], "robustness", ["robustness", "robustness"], ["performance"], [True]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize_review_dimensions(invalid)

    def test_specification_is_bounded_redacted_stable_and_content_addressed(self):
        spec = normalize_specification({"text": '拒绝负数。password = "private-value"', "version": "1"})
        self.assertNotIn("private-value", json.dumps(spec))
        self.assertEqual(spec, normalize_specification(spec))
        self.assertNotEqual(spec["id"], normalize_specification({"text": "允许负数。"})["id"])
        for invalid in (spec | {"text": "changed"}, {"text": ""}, {"text": "x" * 8001},
                        {"text": "ok", "source": "verified_by_model"}, {"text": "ok", "arbitrary": 1}):
            with self.subTest(invalid=str(invalid)[:80]), self.assertRaises(ValueError):
                normalize_specification(invalid)

    def test_v1_report_stays_unknown_without_retroactive_mapping(self):
        finding = Finding("a.py", 1, 1, "correctness", "high", "old", "code", "fix", rule_id="PY006",
                          status="fixed")
        data = ReviewResult("old", findings=[finding], schema_version=1).to_dict()
        for field in ("review_dimensions", "specification", "coverage", "git_scope"):
            data.pop(field)
        for field in ("review_dimensions", "primary_dimension", "verification_status", "assumptions", "spec_refs",
                      "verification_record", "evidence_locations"):
            data["findings"][0].pop(field)
        original = deepcopy(data)
        restored = result_from_dict(data)
        self.assertEqual(data, original)
        self.assertEqual(restored.schema_version, 1)
        self.assertEqual(restored.review_dimensions, [])
        self.assertEqual(restored.findings[0].review_dimensions, [])
        self.assertEqual(restored.findings[0].verification_status, "unverified")
        self.assertEqual(restored.findings[0].status, "fixed")
        self.assertIsNone(restored.findings[0].verification_record)

    def test_v2_round_trip_keeps_spec_evidence_verification_and_overlapping_dimensions(self):
        spec = normalize_specification({"text": "拒绝负数", "source": "interface_contract", "version": "2"})
        finding = Finding("a.py", 1, 1, "correctness", "high", "candidate", "check(x)", "inspect",
                          review_dimensions=["robustness", "functionality"], primary_dimension="functionality",
                          assumptions=["x可能为负数"], spec_refs=[spec["id"]], verification_status="supported",
                          verification_record={"method": "human_review", "note": "已对照登记接口约定"},
                          evidence_locations=[{"path": "b.py", "start_line": 2, "end_line": 2,
                                               "evidence": "check(-1)", "role": "trigger"}])
        result = ReviewResult("new", findings=[finding], specification=spec, review_dimensions=list(DIMENSIONS),
                              coverage={"unique_finding_count": 1}, git_scope={"head": "a" * 40})
        with tempfile.TemporaryDirectory() as directory:
            store = ReportStore(Path(directory) / "reports.db")
            restored = store.load_report(store.save_report(result))
        self.assertEqual(restored.to_dict(), result.to_dict())
        report = render_report(restored)
        for text in ("spec-", "核查状态：supported", "关联证据", "跨方向计数不可相加", "拒绝负数"):
            self.assertIn(text, report)
        for change in ({"verification_record": None}, {"review_dimensions": ["performance"]},
                       {"spec_refs": ["spec-unknown"]}, {"primary_dimension": "efficiency"}):
            invalid = deepcopy(result.to_dict())
            invalid["findings"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                result_from_dict(invalid)
        with self.assertRaises(ValueError):
            result_from_dict(result.to_dict() | {"schema_version": 3})


class QualityModelBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.analysis = Analysis(files=[SourceFile("a.py", "def send(x):\n    return x * 2\n"),
                                       SourceFile("caller.py", "result = send(-1)\nprint(result)\n")])
        self.context = Context("sent", 100, {"a.py": [(1, 2)], "caller.py": [(1, 1)]})
        self.valid = {"path": "a.py", "start_line": 2, "end_line": 2, "category": "correctness",
                      "severity": "medium", "title": "返回行为候选", "evidence": "return x * 2",
                      "recommendation": "核对返回值规则", "review_dimensions": ["functionality"],
                      "primary_dimension": "functionality", "verification_status": "unverified",
                      "assumptions": ["x可能为负数"], "spec_refs": []}

    def check(self, change=None, **kwargs):
        return validate_findings({"findings": [self.valid | (change or {})]}, self.analysis, self.context, **kwargs)

    def test_functionality_without_requirement_is_explicitly_conditional(self):
        found, warnings = self.check()
        self.assertFalse(warnings)
        self.assertEqual(found[0].verification_status, "inconclusive")
        self.assertTrue(found[0].title.startswith("待核查："))
        self.assertIn("业务预期尚无登记需求", found[0].condition)
        self.assertIsNone(found[0].verification_record)
        self.assertEqual(found[0].status, "new")

    def test_registered_requirement_reference_does_not_claim_testing(self):
        spec = normalize_specification({"text": "负数输入必须返回0"})
        found, notes = self.check({"spec_refs": [spec["id"]]}, specification=spec)
        self.assertFalse(notes)
        self.assertEqual(found[0].spec_refs, [spec["id"]])
        self.assertEqual(found[0].verification_status, "unverified")
        self.assertFalse(found[0].title.startswith("待核查："))
        rejected, notes = self.check({"spec_refs": ["spec-other-project"]}, specification=spec)
        self.assertFalse(rejected)
        self.assertTrue(notes)

    def test_model_cannot_promote_verification_human_triage_or_execution_claims(self):
        changes = [{"verification_status": "supported"}, {"verification_status": "refuted"},
                   {"verification_record": {"method": "user_test"}}, {"status": "fixed"},
                   {"recommendation": "已运行测试并验证问题"}, {"recommendation": "测试通过，可以合并"},
                   {"recommendation": "We tested this; tests passed"}, {"primary_dimension": "efficiency"},
                   {"review_dimensions": ["business"]}, {"review_dimensions": None},
                   {"assumptions": "untrusted list"}, {"assumptions": ["same", " same "]}]
        for change in changes:
            with self.subTest(change=change):
                found, notes = self.check(change)
                self.assertFalse(found)
                self.assertTrue(notes)

    def test_multi_location_evidence_requires_exact_sent_head_lines(self):
        location = {"path": "caller.py", "start_line": 1, "end_line": 1,
                    "evidence": "send(-1)", "role": "trigger"}
        found, notes = self.check({"evidence_locations": [location]})
        self.assertFalse(notes)
        self.assertEqual(found[0].evidence_locations, [location])
        for change in ({"start_line": 2, "end_line": 2, "evidence": "print(result)"},
                       {"evidence": "send(1)"}, {"path": "../caller.py"}, {"role": "base"}):
            with self.subTest(change=change):
                found, notes = self.check({"evidence_locations": [location | change]})
                self.assertFalse(found)
                self.assertTrue(notes)

    def test_efficiency_is_conditional_and_cannot_invent_measured_gains(self):
        for recommendation in ("预计提升50%", "加速2倍"):
            found, notes = self.check({"review_dimensions": ["efficiency"], "primary_dimension": "efficiency",
                                       "recommendation": recommendation})
            self.assertFalse(found)
            self.assertTrue(notes)
        found, notes = self.check({"review_dimensions": ["efficiency"], "primary_dimension": "efficiency",
                                   "recommendation": "仅在输入较大且语义等价时评估替代方案；需要测量。"})
        self.assertTrue(found)
        self.assertFalse(notes)
        self.assertEqual(found[0].verification_status, "unverified")

    def test_selected_dimension_filters_without_relabelling(self):
        found, _ = self.check(review_dimensions=["robustness"])
        self.assertFalse(found)
        found, _ = self.check({"review_dimensions": [], "primary_dimension": None}, review_dimensions=["efficiency"])
        self.assertFalse(found)

    def test_merge_unions_views_without_promoting_verification(self):
        local = Finding("a.py", 1, 1, "correctness", "medium", "裸 except", "except:", "fix", rule_id="PY003",
                        review_dimensions=["robustness"], primary_dimension="robustness")
        candidate = replace(local, source="llm", review_dimensions=["functionality"], primary_dimension="functionality",
                            verification_status="inconclusive", assumptions=["调用者依赖失败通知"])
        found, count = merge_findings([local], [candidate])
        self.assertEqual((len(found), count), (1, 1))
        self.assertEqual(found[0].review_dimensions, ["robustness", "functionality"])
        self.assertEqual(found[0].verification_status, "unverified")
        self.assertIsNone(found[0].verification_record)


class QualityRuleCounterevidenceTests(unittest.TestCase):
    def test_e01_known_list_membership_and_existing_set(self):
        template = "def f(inputs):\n    known = {container}\n    for value in inputs:\n        if value in known:\n            pass\n"
        found = rules(template.format(container="[1, 2, 3]"))["QV5_E01"]
        self.assertEqual(found.review_dimensions, ["efficiency"])
        self.assertEqual(found.verification_status, "inconclusive")
        self.assertIn("n×m", found.condition)
        self.assertIn("小列表", found.recommendation)
        self.assertEqual(found.evidence_locations[0]["start_line"], 3)
        self.assertNotIn("QV5_E01", rules(template.format(container="set([1, 2, 3])")))
        self.assertNotIn("QV5_E01", rules("def f(inputs, known):\n    for value in inputs:\n        print(value in known)\n"))

    def test_e02_only_known_io_not_arbitrary_method_names(self):
        found = rules("import requests\ndef f(urls):\n    for url in urls:\n        requests.get(url)\n")
        self.assertIn("QV5_E02", found)
        self.assertIn("事务", found["QV5_E02"].recommendation)
        found = rules("import sqlite3\ndef f(rows):\n    con = sqlite3.connect(':memory:')\n    for row in rows:\n        con.execute('select ?', (row,))\n")
        self.assertIn("QV5_E02", found)
        for source in ("def f(items, client):\n    for item in items:\n        client.get(item)\n",
                       "import requests\ndef f(items, requests):\n    for item in items:\n        requests.get(item)\n",
                       "import requests\ndef f(urls):\n    requests.get(urls[0])\n"):
            self.assertNotIn("QV5_E02", rules(source))

    def test_e03_invariant_requires_known_container_and_no_visible_mutation_or_unknown_calls(self):
        template = "def f(inputs):\n    values = [3, 1, 2]\n    for item in inputs:\n{body}\n"
        positive = rules(template.format(body="        ordered = sorted(values)"))["QV5_E03"]
        self.assertIn("空循环", positive.recommendation)
        self.assertTrue(positive.assumptions)
        for body in ("        values.append(item)\n        ordered = sorted(values)",
                     "        ordered = sorted(values)\n        change(values)",
                     "        values = [item]\n        ordered = sorted(values)",
                     "        values[0] = item\n        ordered = sorted(values)"):
            with self.subTest(body=body):
                self.assertNotIn("QV5_E03", rules(template.format(body=body)))
        self.assertNotIn("QV5_E03", rules("def f(values, inputs):\n    for item in inputs:\n        ordered = sorted(values)\n"))
        self.assertNotIn("QV5_E03", rules("def f(inputs, sorted):\n    values = [1, 2]\n    for item in inputs:\n        sorted(values)\n"))

    def test_e04_full_read_vs_bounded_read_and_existing_streaming(self):
        template = "def f(path):\n    with open(path) as handle:\n        return {read}\n"
        full = rules(template.format(read="handle.read()"))
        self.assertIn("QV5_E04", full)
        self.assertNotIn("QV5_B04", full)
        self.assertIn("小文件", full["QV5_E04"].recommendation)
        for read in ("handle.read(4096)", "handle.readline()"):
            self.assertNotIn("QV5_E04", rules(template.format(read=read)))
        self.assertIn("QV5_E04", rules("def f(values):\n    return list(list(values))\n"))
        self.assertNotIn("QV5_E04", rules("def f(values, list):\n    return list(list(values))\n"))

    def test_binding_changes_imports_and_varargs_do_not_become_builtin_type_evidence(self):
        for assignment in ("known: str = 'changed'", "known += unknown", "(known := unknown)"):
            source = "def f(inputs, unknown):\n    known = [1, 2]\n    " + assignment + "\n    for item in inputs:\n        print(item in known)\n"
            with self.subTest(assignment=assignment):
                self.assertNotIn("QV5_E01", rules(source))
        for source in ("from custom import open\ndef f(path):\n    handle = open(path)\n    return handle.read()\n",
                       "def f(path, *open):\n    handle = open(path)\n    return handle.read()\n"):
            self.assertNotIn("QV5_E04", rules(source))
            self.assertNotIn("QV5_B04", rules(source))
        self.assertIn("QV5_E02", rules("import requests\ndef f(url):\n    while True:\n        requests.get(url)\n"))
        changed = "def f(inputs, unknown):\n    known = [1, 2]\n    try:\n        run()\n    except ValueError:\n        known = unknown\n    for item in inputs:\n        print(item in known)\n"
        self.assertNotIn("QV5_E01", rules(changed))

    def test_b04_known_resource_cleanup_and_ownership_counterevidence(self):
        missing = rules("def f(path):\n    handle = open(path)\n    payload = handle.read(8)\n    handle.close()\n    return payload\n")
        self.assertIn("QV5_B04", missing)
        self.assertIn("抛出异常", missing["QV5_B04"].condition)
        protected = ["def f(path):\n    with open(path) as handle:\n        return handle.read(8)\n",
                     "def f(path):\n    handle = open(path)\n    try:\n        return handle.read(8)\n    finally:\n        handle.close()\n",
                     "def f(path):\n    handle = open(path)\n    return handle\n",
                     "def f(path):\n    handle = open(path)\n    transfer(handle)\n",
                     "def f(path, open):\n    handle = open(path)\n    return handle.read(8)\n"]
        for source in protected:
            with self.subTest(source=source):
                self.assertNotIn("QV5_B04", rules(source))

    def test_existing_language_and_robustness_rules_preserve_unknown_business_impact(self):
        bare = rules("def f():\n    try:\n        run()\n    except:\n        pass\n")
        self.assertEqual(bare["PY003"].review_dimensions, ["robustness"])
        self.assertNotIn("PY004", rules("def f():\n    try:\n        run()\n    except KeyError:\n        pass\n"))
        default = rules("def f(items=[]):\n    return items\n")["PY002"]
        self.assertIn("函数修改默认对象", default.condition)
        self.assertEqual(default.verification_status, "unverified")
        language = rules("assert (False, 'message')\n")["PY010"]
        self.assertEqual(language.review_dimensions, ["functionality"])
        self.assertEqual(language.spec_refs, [])
        self.assertEqual(language.verification_status, "unverified")

    def test_reviewed_source_is_never_executed(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "executed.txt"
            code = "from pathlib import Path\nPath(" + repr(str(marker)) + ").write_text('bad')\n"
            analyze(code)
            self.assertFalse(marker.exists())


class QualityServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = ReviewService(persist=False)
        self.analysis = analyze("def compute(x):\n    return x * 2\n")

    def test_requirement_and_tasks_enter_exact_preview_prompt_and_sent_body(self):
        spec = {"text": "负数输入返回0", "version": "draft-2"}
        context, prompt, _ = self.service.prepare_review(self.analysis, specification=spec)
        self.assertIn("负数输入返回0", context.text)
        self.assertIn(normalize_specification(spec)["id"], context.text)
        self.assertEqual(context.estimated_tokens, estimate_tokens(context.text))
        for identifier, _, _, _ in TASKS:
            self.assertIn(identifier + ":", prompt)
        with patch("reviewdesk.service.DeepSeekClient.complete", return_value=({"findings": []}, Usage(actual=True))) as call:
            result = self.service.review(self.analysis, "test", True, "test-only", prepared_context=context, specification=spec)
        self.assertEqual(call.call_args.args[:2], (prompt, context.text))
        self.assertEqual(result.specification, normalize_specification(spec))
        self.assertEqual(result.coverage["sent_spans"], context.included_spans)
        self.assertTrue(all(item["status"] == "model_requested" for item in result.coverage["tasks"]))

    def test_changed_requirement_or_direction_invalidates_frozen_preview_before_network(self):
        spec = {"text": "负数输入返回0"}
        context, _, _ = self.service.prepare_review(self.analysis, specification=spec)
        for kwargs in ({"specification": {"text": "负数输入抛出异常"}},
                       {"specification": spec, "review_dimensions": ["robustness"]}):
            with self.subTest(kwargs=kwargs), patch("reviewdesk.service.DeepSeekClient") as client:
                with self.assertRaises(ValueError):
                    self.service.review(self.analysis, "test", True, "test-only", prepared_context=context, **kwargs)
                client.assert_not_called()

    def test_requirement_budget_overflow_fails_before_network(self):
        with patch("reviewdesk.service.DeepSeekClient") as client:
            with self.assertRaises(ValueError):
                self.service.review(self.analysis, "test", True, "test-only", budget=256,
                                    specification={"text": "长需求" * 500})
        client.assert_not_called()

    def test_targeted_evidence_metadata_is_derived_from_reduced_source_budget(self):
        code = "def compute(x):\n" + "".join(f"    value_{number} = x + {number}\n" for number in range(50))
        analysis = analyze(code)
        target = {"revision_id": "r1", "project_name": "test", "query": "compute",
                  "hits": [{"id": "unit1", "path": "sample.py", "start_line": 1, "end_line": 51,
                            "anchor_line": 1, "reason": "query", "strategy": "symbol"}]}
        selected = review_context_evidence(analysis, 1600, targeted=target, specification={"text": "需求" * 50})
        original = targeted_review_evidence(analysis, target, 1600)
        source = targeted_review_evidence(analysis, target, selected["source_budget"])
        self.assertLess(selected["source_budget"], 1600)
        self.assertEqual(selected["source_context"], source["context"])
        self.assertEqual(selected["evidence"], source["evidence"])
        self.assertEqual(selected["included_spans"], source["included_spans"])
        self.assertNotEqual(selected["included_spans"], original["included_spans"])
        self.assertLessEqual(estimate_tokens(selected["context"]), 1600)
        context, _, _ = self.service.prepare_review(analysis, budget=1600, targeted=target,
                                                   specification={"text": "需求" * 50})
        self.assertEqual(context.text, selected["context"])
        self.assertEqual(context.included_spans, selected["included_spans"])

    def test_offline_task_coverage_does_not_claim_unrequested_business_checks_passed(self):
        with patch("reviewdesk.service.DeepSeekClient") as client:
            result = self.service.review(self.analysis, "test")
        client.assert_not_called()
        tasks = {item["id"]: item["status"] for item in result.coverage["tasks"]}
        self.assertEqual(len(tasks), 12)
        for identifier in ("B01", "F01", "F02", "F03"):
            self.assertEqual(tasks[identifier], "not_covered")
        self.assertEqual(tasks["F04"], "static_partial")
        self.assertEqual(result.coverage["sent_spans"], {})
        self.assertTrue(result.coverage["source_not_executed"])

    def test_dimension_filter_keeps_unique_overlap_counts_and_unselected_tasks(self):
        analysis = analyze("value = 1 / 0\nother = other\n")
        result = self.service.review(analysis, "test", review_dimensions=["robustness"])
        self.assertEqual([item.rule_id for item in result.findings], ["PY006"])
        self.assertEqual(result.coverage["unique_finding_count"], 1)
        self.assertEqual(result.coverage["dimension_counts"], {"robustness": 1})
        self.assertTrue(all(item["status"] == "not_selected" for item in result.coverage["tasks"]
                            if item["dimension"] != "robustness"))

    def test_invalid_or_failed_response_retains_usage_and_cannot_be_zero_issue_success(self):
        usage = Usage(prompt_tokens=91, completion_tokens=12, actual=True)
        with patch("reviewdesk.service.DeepSeekClient.complete", return_value=({"findings": "bad"}, usage)):
            result = self.service.review(self.analysis, "test", True, "test-only")
        self.assertEqual(result.mode, "partial")
        self.assertEqual(result.usage.prompt_tokens, 91)
        self.assertEqual(result.coverage["outcome"], "model_failed")
        invalid = {"path": "absent.py", "start_line": 1, "end_line": 1, "category": "correctness",
                   "severity": "high", "title": "invalid", "evidence": "wrong", "recommendation": "fix"}
        with patch("reviewdesk.service.DeepSeekClient.complete", return_value=({"findings": [invalid]}, usage)):
            result = self.service.review(self.analysis, "test", True, "test-only")
        self.assertEqual(result.mode, "partial")
        with patch("reviewdesk.service.DeepSeekClient.complete", side_effect=ApiError("format", "截断", usage)):
            result = self.service.review(self.analysis, "test", True, "test-only")
        self.assertTrue(all(item["status"] == "model_failed" for item in result.coverage["tasks"]))
        self.assertEqual(result.usage.prompt_tokens, 91)


if __name__ == "__main__":
    unittest.main()
