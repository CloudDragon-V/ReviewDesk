"""Compare version-linked measurements and optionally attach related test results."""

import json
import math
import re
import statistics

from .production_store import bounded_json


QUALITY_CHECKS = {"functionality", "robustness"}


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _summary(metrics: dict, label: str, reasons: list[str]) -> dict | None:
    values = metrics.get("values")
    if (not isinstance(values, list) or not 1 <= len(values) <= 1000
            or any(type(value) not in (int, float) for value in values)):
        reasons.append(f"{label}缺少有效测量数组；bool 不作为数值。")
        return None
    try:
        if any(not math.isfinite(value) or value < 0 for value in values):
            raise ValueError()
        # Casting also bounds pathological arbitrary-size JSON integers.
        numbers = [float(value) for value in values]
        if any(not math.isfinite(value) for value in numbers):
            raise ValueError()
    except (ValueError, OverflowError):
        reasons.append(f"{label}包含负数、NaN、Inf 或超出表示范围的测量，不能比较。")
        return None
    if "repeats" in metrics and (type(metrics["repeats"]) is not int or metrics["repeats"] != len(numbers)):
        reasons.append(f"{label}repeats 与实际样本数不一致。")
    ordered = sorted(numbers)
    middle = len(ordered) // 2
    median = ordered[middle] if len(ordered) % 2 else ordered[middle - 1] + (ordered[middle] - ordered[middle - 1]) / 2
    try:
        deviation = statistics.stdev(numbers) if len(numbers) >= 2 else None
        if deviation is not None and not math.isfinite(deviation):
            raise ValueError()
    except (ValueError, OverflowError):
        reasons.append(f"{label}标准差超出可表示范围。")
        deviation = None
    return {"n": len(numbers), "min": min(numbers), "median": median, "max": max(numbers), "stdev": deviation}


def _matched_version(workspace, store, record: dict, label: str, reasons: list[str]) -> bool:
    """Recheck immutable hashes and registered commits, not just the saved flag."""
    before = len(reasons)
    if record.get("match_status") != "matched":
        reasons.append(f"{label}记录未通过源码/提交匹配。")
    try:
        revision = workspace.knowledge.get_revision(record.get("revision_id"))
        expected = {source["path"]: source["sha256"] for source in revision["sources"]}
    except (ValueError, TypeError, KeyError):
        reasons.append(f"{label}对应源码快照不存在或不可读取。")
        return False
    if revision["project_id"] != record.get("project_id"):
        reasons.append(f"{label}所属项目与源码快照不一致。")
    hashes = record.get("source_hashes")
    if (not expected or not isinstance(hashes, dict) or hashes != expected
            or any(not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) for digest in hashes.values())):
        reasons.append(f"{label}源文件哈希未完整匹配对应版本。")
    commit = record.get("commit")
    scopes = store.list("git_scope", revision_id=record.get("revision_id"))
    if record.get("git_scope_id"):
        scopes = [scope for scope in scopes if scope["id"] == record["git_scope_id"]]
        if not scopes:
            reasons.append(f"{label}引用的 Git 范围不存在或不属于该源码版本。")
    if scopes or commit is not None:
        if (not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit)
                or not any(scope.get("head_commit") == commit
                           and scope.get("project_id") == record.get("project_id")
                           and scope.get("target_revision_id") == record.get("revision_id") for scope in scopes)):
            reasons.append(f"{label}提交未匹配该源码版本的已登记 Git 目标提交。")
    return len(reasons) == before


def _environment(record: dict, label: str, reasons: list[str]) -> dict:
    environment = record.get("environment")
    if not isinstance(environment, dict) or not environment:
        reasons.append(f"{label}缺少运行环境对象。")
        return {}
    return environment


def _warmup(metrics: dict, label: str, reasons: list[str]) -> dict:
    warmup = metrics.get("warmup")
    if warmup is None:
        return {}
    if (not isinstance(warmup, dict) or type(warmup.get("iterations")) is not int
            or not 0 <= warmup["iterations"] <= 1_000_000 or warmup.get("excluded") is not True):
        reasons.append(f"{label}预热记录需填写 warmup.iterations 和 excluded=true。")
        return {}
    return warmup


def _change(base: float, target: float, goal: str) -> dict:
    delta = target - base
    percent = delta / base * 100 if base else None
    if percent is not None and not math.isfinite(percent):
        percent = None
    outcome = "unchanged" if delta == 0 else "improved" if (delta < 0) == (goal == "lower") else "regressed"
    return {"delta": delta, "percent_change": percent, "outcome": outcome}


def compare_benchmarks(workspace, request: dict) -> dict:
    """Return same-project, version-bound sample comparisons without executing code.

    Missing measurement conditions yield comparable=False and reasons. Malformed
    requests, missing records and cross-project references are rejected instead.
    """
    allowed = {"base_evidence_id", "target_evidence_id", "correctness_evidence_ids", "goal"}
    if not isinstance(request, dict) or set(request) - allowed:
        raise ValueError("性能对照参数格式无效。")
    bounded_json(request, 16384)
    evidence_ids = request.get("correctness_evidence_ids", [])
    if (not isinstance(evidence_ids, list) or len(evidence_ids) > 20
            or any(not isinstance(item, str) for item in evidence_ids) or len(set(evidence_ids)) != len(evidence_ids)):
        raise ValueError("正确性证据需要最多 20 个不重复的记录 ID。")
    store = workspace._production_store()
    base = store.get("evidence", request.get("base_evidence_id"))
    target = store.get("evidence", request.get("target_evidence_id"))
    if base["project_id"] != target["project_id"]:
        raise ValueError("只能比较同一项目的性能证据。")
    tests = [store.get("evidence", identifier, project_id=base["project_id"]) for identifier in evidence_ids]
    reasons: list[str] = []
    goal = request.get("goal")
    if not isinstance(goal, str) or goal not in {"lower", "higher"}:
        reasons.append("目标必须明确为 lower（越小越好）或 higher（越大越好）。")
    if base["id"] == target["id"]:
        reasons.append("两边是同一条证据，不能作为优化前后对照。")
    same_source = base.get("source_hashes") == target.get("source_hashes")

    output = {"schema_version": 1, "project_id": base["project_id"], "goal": goal,
              "externally_reported": True, "independently_executed": False,
              "comparable": False, "reasons": reasons, "changes": None, "outcome": "unknown",
              "metric_name": None, "unit": None, "workload": None, "environment": None, "warmup": None,
              "correctness": {"base_evidence_ids": [], "target_evidence_ids": [],
                              "base_checks": [], "target_checks": [], "coverage_complete": None},
              "comparison_basis": "repeat_measurements" if same_source else "code_versions",
              "notes": ["对照同一源码版本的两次测量。"] if same_source else [],
              "limitations": []}
    metrics_by_side = {}
    for side, record, label in (("base", base, "基准"), ("target", target, "目标")):
        if record.get("kind") != "benchmark" or record.get("status") != "passed" or record.get("exit_code") != 0:
            reasons.append(f"{label}需要执行通过且退出状态为 0 的 benchmark 记录。")
        version_matched = _matched_version(workspace, store, record, label, reasons)
        metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
        metrics_by_side[side] = metrics
        for field in ("name", "unit", "workload"):
            if not _text(metrics.get(field)):
                reasons.append(f"{label}缺少指标字段 metrics.{field}。")
        environment = _environment(record, label, reasons)
        warmup = _warmup(metrics, label, reasons)
        output[side] = {"evidence_id": record["id"], "revision_id": record.get("revision_id"),
                        "commit": record.get("commit"), "version_basis": "commit_and_source_hashes" if record.get("commit") else "source_hashes",
                        "version_matched": version_matched, "summary": _summary(metrics, label, reasons),
                        "metric_name": metrics.get("name"), "unit": metrics.get("unit"),
                        "workload": metrics.get("workload"), "environment": environment, "warmup": warmup}
        passing, checks = [], set()
        for test in tests:
            if test.get("revision_id") != record.get("revision_id"):
                continue
            problems: list[str] = []
            valid_version = _matched_version(workspace, store, test, "测试", problems)
            check_list = test.get("metrics", {}).get("quality_checks", []) if isinstance(test.get("metrics"), dict) else []
            if isinstance(check_list, dict):
                check_list = [check for check, passed in check_list.items() if passed is True or passed == "passed"]
            if (test.get("kind") == "test" and test.get("status") == "passed" and test.get("exit_code") == 0
                    and valid_version and test.get("source_hashes") == record.get("source_hashes")
                    and test.get("commit") == record.get("commit")
                    and _canonical(test.get("environment")) == _canonical(environment)
                    and isinstance(check_list, list) and all(isinstance(check, str) for check in check_list)):
                passing.append(test["id"])
                checks.update(set(check_list) & QUALITY_CHECKS)
        output["correctness"][side + "_evidence_ids"] = passing
        output["correctness"][side + "_checks"] = sorted(checks)
    for field, label in (("name", "指标名"), ("unit", "单位"), ("workload", "工作负载"), ("warmup", "预热策略")):
        if _canonical(metrics_by_side["base"].get(field)) != _canonical(metrics_by_side["target"].get(field)):
            reasons.append(f"两边{label}不同，不能按同条件比较。")
    if _canonical(base.get("environment")) != _canonical(target.get("environment")):
        reasons.append("两边运行环境不同，不能按同条件比较。")
    output.update(metric_name=metrics_by_side["base"].get("name"), unit=metrics_by_side["base"].get("unit"),
                  workload=metrics_by_side["base"].get("workload"), environment=output["base"]["environment"],
                  warmup=output["base"]["warmup"])
    output["reasons"] = list(dict.fromkeys(reasons))
    if not reasons:
        output["comparable"] = True
        output["changes"] = {field: _change(output["base"]["summary"][field], output["target"]["summary"][field], goal)
                             for field in ("min", "median", "max")}
        output["outcome"] = output["changes"]["median"]["outcome"]
    # Fails closed if any future extension accidentally produces nonfinite JSON.
    bounded_json(output)
    return output
