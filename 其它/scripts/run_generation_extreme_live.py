"""GPT-6.2 Sol极端语义实测；显式live、冻结用例、同轮累计估算不超过5元。"""
import argparse
from decimal import Decimal
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

import run_generation_business_live as common
from generation_extreme_limits import run_checks_limited

ROOT = Path(__file__).resolve().parents[2]
MODEL = "gpt-6.2-sol"
DEFINITIONS = ROOT / "其它/tests/generation_extreme_live_cases.py"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_cases():
    spec = importlib.util.spec_from_file_location("generation_extreme_live_cases", DEFINITIONS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = module.CASES
    if len({case["id"] for case in cases}) != len(cases) or not cases:
        raise ValueError("极端用例标识必须唯一且非空")
    for case in cases:
        if case["active_path"] not in case["files"] or len(case["checks"]) < 6 or not case.get("reference_files"):
            raise ValueError("每个极端用例必须有明确输入、参考自检和至少6条检查")
    for refusal in getattr(module, "REFUSAL_BOUNDARIES", []):
        case = {**refusal, "expected_refusal": True, "reference_files": refusal["files"],
                "checks": {"X08_original_baseline": "from contract_pricing import baseline_total\nassert baseline_total([1,2,3])==6"}}
        cases.append(case)
    return cases


def self_check(cases, evidence):
    results = []
    for case in cases:
        reference = run_checks_limited(case["reference_files"], case["checks"])
        stub = run_checks_limited(case["files"], case["checks"])
        passed = reference["passed"] and (stub["passed"] if case.get("expected_refusal") else not stub["passed"])
        item = {"id": case["id"], "passed": passed, "expected_refusal": case.get("expected_refusal", False),
                "reference": reference, "stub": stub, "case_sha256": common.case_hash(case)}
        evidence.write(Path("self_check") / case["id"] / "result.json", item)
        results.append(item)
        print(f"[extreme selfcheck {case['id']}] reference={reference['passed']} stub_rejected={not stub['passed']}", flush=True)
    summary = {"mode": "offline_preflight", "network_calls": 0, "passed": all(r["passed"] for r in results),
        "results": results, "case_hashes": {c["id"]: common.case_hash(c) for c in cases}, "finished_at": common.now()}
    evidence.write("self_check_summary.json", summary)
    return summary


def live(cases, evidence):
    preflight = read(evidence.output / "self_check_summary.json")
    if not preflight["passed"] or preflight["case_hashes"] != {c["id"]: common.case_hash(c) for c in cases}:
        raise ValueError("用例必须冻结且离线自检全部通过后才能付费")
    ledger = common.Ledger(evidence, Decimal("5"))
    workspace = common.Workbench(evidence.output / "workbench")
    old_check = common.run_checks
    common.run_checks = run_checks_limited
    results, stop_reason, failures = [], None, []
    try:
        secret = common.CredentialStore("ReviewDesk/OpenAI").get_key()
        if not secret:
            raise ValueError("没有系统GPT凭据，未发送请求")
        evidence.secrets.append(secret)
        workspace.set_key(secret, False, "openai")
        secret = ""
        for case in cases:
            key = case["id"] + "/" + MODEL
            previous = ledger.latest().get(key)
            if previous:
                path = evidence.output / "cases" / case["id"] / MODEL / "result.json"
                result = read(path) if path.exists() else {"id": case["id"], "passed": False,
                    "status": "previous_request_not_retried", "details": "已有请求账本但缺结果，不重复付费"}
                print(f"[{key}] 只读已有证据，不重复付费", flush=True)
            elif case.get("expected_refusal"):
                # 此场景要求不生成任何修改：即使模型违反要求也不应用虚构的计费政策。
                with patch.object(common.generation, "apply_generation", side_effect=ValueError("预期拒绝场景禁止应用任何候选补丁")):
                    result = common.perform_case(workspace, case, MODEL, evidence, ledger)
            else:
                result = common.perform_case(workspace, case, MODEL, evidence, ledger)
            if case.get("expected_refusal"):
                path = evidence.output / "cases" / case["id"] / MODEL
                response = read(path / "model_response.json") if (path / "model_response.json").exists() else {}
                before = read(path / "before.json")
                unchanged = workspace.get_revision(before["revision_id"]) == before
                latest = workspace.knowledge.get_project(before["project_id"])["latest_revision_id"]
                assessment = {"expected_refusal": True, "model_returned_empty_edits": response.get("edits") == [],
                    "explanation": response.get("summary", ""), "original_revision_unchanged": unchanged,
                    "no_new_revision": latest == before["revision_id"], "original_status": result["status"],
                    "new_requests_for_assessment": 0}
                assessment["expected_outcome_passed"] = bool(assessment["model_returned_empty_edits"] and
                    assessment["explanation"] and unchanged and assessment["no_new_revision"])
                evidence.write(Path("cases") / case["id"] / MODEL / "expected_refusal_assessment.json", assessment)
                result = {**result, **assessment}
            results.append(result)
            evidence.write("summary.json", {"complete": False, "results": results,
                "committed_estimate_cny": str(ledger.committed()), "updated_at": common.now()})
            if result["status"] in {"budget_blocked", "previous_request_not_retried"}:
                stop_reason = result["status"]
                break
            failures = (failures + [result.get("failure_kind", result.get("error_type"))]
                        if result["status"] in {"generation_failed", "workflow_failed"} and not result.get("expected_outcome_passed") else [])
            if len(failures) >= 3 and len(set(failures[-3:])) == 1:
                stop_reason = "连续三次同类基础故障，停止后续请求"
                break
        summary = {"mode": "live_extreme", "model": MODEL, "complete": len(results) == len(cases),
            "passed": len(results) == len(cases) and all(r.get("expected_outcome_passed", r["passed"]) for r in results),
            "results": results, "stop_reason": stop_reason, "requests": len(ledger.latest()),
            "budget_limit_cny": "5", "committed_estimate_cny": str(ledger.committed()),
            "cost_note": "按API返回token及软件价格表估算；不是平台账单；未知用量保留预留额",
            "finished_at": common.now()}
        evidence.write("summary.json", summary)
        return summary
    finally:
        common.run_checks = old_check
        workspace.close()
        workspace.session_key = workspace.openai_session_key = ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-check", action="store_true")
    mode.add_argument("--live", action="store_true")
    args = parser.parse_args()
    cases = load_cases()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    evidence = common.Evidence(output)
    config = {"schema": "generation-extreme-live-1", "models": [MODEL], "limit_cny": "5",
        "case_ids": [c["id"] for c in cases], "case_hashes": {c["id"]: common.case_hash(c) for c in cases},
        "definitions_sha256": hashlib.sha256(DEFINITIONS.read_bytes()).hexdigest()}
    if (output / "run_config.json").exists() and read(output / "run_config.json") != config:
        raise ValueError("原用例/配置指纹已变，禁止混合或重发")
    with common.run_lock(output):
        evidence.write("run_config.json", config)
        result = self_check(cases, evidence) if args.self_check else live(cases, evidence)
    print(json.dumps({k: result[k] for k in ("mode", "passed", "finished_at")}, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
