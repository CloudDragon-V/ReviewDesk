"""Freeze and evaluate provisional v0.5 task fixtures without paid/model execution.

Run --freeze first. Evaluation refuses changed fixtures, evaluator or core source.
The labels were authored with knowledge of the implementation, not by independent
human judges; this is an auditable development candidate set, not a blind study.
"""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
EVALUATION = ROOT / "其它/evaluation/v05"
CASES = EVALUATION / "cases.json"
MANIFEST = EVALUATION / "freeze_manifest.json"
ENGINE_FILES = [ROOT / "后端功能/reviewdesk" / (name + ".py") for name in
                ("models", "analysis", "context", "quality_dimensions", "quality_rules", "service", "storage", "api")]
DIMENSIONS = ("robustness", "functionality", "efficiency")
TASK_DIMENSION = {f"{prefix}0{number}": dimension for prefix, dimension in zip("BFE", DIMENSIONS) for number in range(1, 5)}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_new(path, value):
    """Never silently replace frozen inputs or a prior result."""
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def load_cases():
    dataset = json.loads(CASES.read_text(encoding="utf-8"))
    cases = dataset["cases"]
    seen, counts = set(), Counter()
    for case in cases:
        if case["id"] in seen or case["task"] not in TASK_DIMENSION:
            raise ValueError("重复样例或未知任务。")
        seen.add(case["id"])
        if case["dimension"] != TASK_DIMENSION[case["task"]]:
            raise ValueError("样例方向与任务不一致。")
        expected = {"positive": True, "hard_negative": False, "missing_context": None}
        if case["kind"] not in expected or case["expected_candidate"] is not expected[case["kind"]]:
            raise ValueError("样例类型与暂定标签不一致。")
        if not case["files"] or not all(isinstance(row["content"], str) for row in case["files"]):
            raise ValueError("样例必须包含源码文本。")
        counts[case["task"], case["kind"]] += 1
    if len(cases) != 36 or any(counts[task, kind] != 1 for task in TASK_DIMENSION for kind in expected):
        raise ValueError("应为12任务各正例、困难负例、缺上下文各1题，共36题。")
    return dataset


def frozen_inputs():
    paths = [CASES, Path(__file__).resolve(), *ENGINE_FILES]
    return {path.relative_to(ROOT).as_posix(): digest(path) for path in paths}


def freeze():
    dataset = load_cases()
    if MANIFEST.exists():
        validate_freeze()
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    manifest = {"schema_version": 1, "frozen_at": utc_now(), "case_count": len(dataset["cases"]),
                "inputs_sha256": frozen_inputs(), "execution_before_freeze": False,
                "label_status": dataset["label_status"],
                "scope": "新建完整场景与既有单元测试分开；同一代理知道实现，非外部独立金标或模型盲测。",
                "policy": "冻结后只运行当前源码；不得按这些结果修改规则并沿用本冻结记录。"}
    write_new(MANIFEST, manifest)
    return manifest


def validate_freeze():
    if not MANIFEST.exists():
        raise ValueError("请先运行 --freeze，再执行评价。")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    current = frozen_inputs()
    changed = [path for path in set(current) | set(manifest["inputs_sha256"])
               if current.get(path) != manifest["inputs_sha256"].get(path)]
    if changed:
        raise ValueError("冻结后文件已变动，不能沿用本轮评价：" + ", ".join(sorted(changed)))
    return manifest


def stats(values):
    return {"n": len(values), "min": min(values), "median": statistics.median(values), "max": max(values),
            "stdev": statistics.stdev(values) if len(values) > 1 else None}


def score(rows):
    supported = [row for row in rows if row["local_supported"]]
    scored = [row for row in supported if row["expected_candidate"] is not None]
    known_positive = [row for row in scored if row["expected_candidate"]]
    known_negative = [row for row in scored if not row["expected_candidate"]]
    tp = sum(row["target_candidate_found"] for row in known_positive)
    fp = sum(row["target_candidate_found"] for row in known_negative)
    return {"cases_n": len(rows), "kind_denominators": dict(Counter(row["kind"] for row in rows)),
            "locally_supported_cases_n": len(supported), "not_locally_covered_cases_n": len(rows) - len(supported),
            "scored_known_label_cases_n": len(scored), "positive_denominator": len(known_positive),
            "negative_denominator": len(known_negative), "candidate_true_positive": tp,
            "candidate_false_positive": fp, "candidate_false_negative": len(known_positive) - tp,
            "candidate_true_negative": len(known_negative) - fp,
            "provisional_candidate_precision": tp / (tp + fp) if tp + fp else None,
            "provisional_candidate_recall": tp / len(known_positive) if known_positive else None,
            "oracle_unknown_cases_n": sum(row["expected_candidate"] is None for row in rows),
            "unknown_cases_with_candidate_n": sum(row["expected_candidate"] is None and row["target_candidate_found"] for row in rows),
            "unverified_target_findings_n": sum(row["target_unverified_findings_n"] for row in rows),
            "model_run_cases_n": 0,
            "false_positive_case_ids": [row["id"] for row in known_negative if row["target_candidate_found"]],
            "missed_case_ids": [row["id"] for row in known_positive if not row["target_candidate_found"]]}


def run(repeats, output):
    manifest = validate_freeze()
    dataset = load_cases()
    if output.exists() or output.with_suffix(".txt").exists():
        raise ValueError("结果文件已存在；请使用 --output 指定新的结果文件，保留原始记录。")
    sys.path.insert(0, str(ROOT / "后端功能"))
    from reviewdesk.analysis import analyze_sources
    from reviewdesk.models import SourceFile
    from reviewdesk.quality_dimensions import TASKS
    from reviewdesk.service import ReviewService

    support = {identifier: list(rules) for identifier, _, rules, _ in TASKS}
    started = utc_now()
    rows = []
    service = ReviewService(persist=False)
    with patch("reviewdesk.service.DeepSeekClient", side_effect=RuntimeError("evaluation forbids model requests")) as forbidden_model:
        for case in dataset["cases"]:
            duration_ns, outputs = [], []
            for _ in range(repeats):
                sources = [SourceFile(item["path"], item["content"]) for item in case["files"]]
                start = time.perf_counter_ns()
                analysis = analyze_sources(sources)
                report = service.review(analysis, case["id"], use_api=False, specification=case["specification"])
                duration_ns.append(time.perf_counter_ns() - start)
                outputs.append(report)
            target = [finding for finding in outputs[0].findings if finding.rule_id in support[case["task"]]]
            signatures = [[asdict(finding) for finding in report.findings] for report in outputs]
            if any(signature != signatures[0] for signature in signatures[1:]):
                raise ValueError(case["id"] + " 多次运行候选结果不一致，需保留排查后另建运行记录。")
            if any(finding.verification_status not in {"unverified", "inconclusive"} for report in outputs for finding in report.findings):
                raise ValueError("离线候选意外宣称已验证。")
            task_state = next(item["status"] for item in outputs[0].coverage["tasks"] if item["id"] == case["task"])
            rows.append({"id": case["id"], "task": case["task"], "dimension": case["dimension"], "kind": case["kind"],
                         "expected_candidate": case["expected_candidate"], "expectation_basis": case["expectation_basis"],
                         "local_supported": bool(support[case["task"]]), "local_support_rules": support[case["task"]],
                         "coverage_status": task_state, "target_candidate_found": bool(target),
                         "target_rule_ids": [finding.rule_id for finding in target], "target_unverified_findings_n": len(target),
                         "all_findings": signatures[0], "limitations": outputs[0].limitations,
                         "source_hashes": outputs[0].source_hashes, "specification": outputs[0].specification,
                         "input_files_n": len(case["files"]),
                         "input_utf8_bytes": sum(len(item["content"].encode("utf-8")) for item in case["files"]),
                         "input_lines": sum(len(item["content"].splitlines()) for item in case["files"]),
                         "duration_ns": duration_ns, "duration_ms_summary": stats([value / 1_000_000 for value in duration_ns]),
                         "model_executed": False, "reviewed_source_executed": False, "api_calls": 0, "cost_cny": "0"})
        calls = forbidden_model.call_count
    if calls:
        raise ValueError("评价意外尝试调用模型，结果不能计为离线执行。")
    validate_freeze()
    totals = [sum(row["duration_ns"][index] for row in rows) / 1_000_000 for index in range(repeats)]
    result = {"schema_version": 1, "started_at": started, "finished_at": utc_now(),
              "freeze_manifest_sha256": digest(MANIFEST), "frozen_at": manifest["frozen_at"],
              "inputs_sha256": manifest["inputs_sha256"], "label_status": dataset["label_status"],
              "api_calls": calls, "cost_cny": "0", "model_executed": False, "reviewed_source_executed": False,
              "environment": {"python": sys.version, "executable": sys.executable, "platform": platform.platform(),
                              "machine": platform.machine(), "processor": platform.processor(), "cpu_count": os.cpu_count()},
              "protocol": {"repeats_per_case": repeats, "warmup_runs": 0, "ruff_executed": False,
                           "timing_clock": "time.perf_counter_ns", "timing_scope": "analyze_sources + local ReviewService.review",
                           "timing_excludes": ["interpreter startup", "module imports", "fixture loading", "result serialization"],
                           "candidate_scoring": "仅对本地支持任务的正例/困难负例计候选筛选混淆矩阵；未知题和模型未运行任务不计真假。",
                           "unknown_verification": "源码定位和静态候选均不提升为实测通过；未知题出现条件化候选不自动算误报。"},
              "total": score(rows), "by_dimension": {dimension: score([row for row in rows if row["dimension"] == dimension]) for dimension in DIMENSIONS},
              "by_task": {task: score([row for row in rows if row["task"] == task]) for task in TASK_DIMENSION},
              "performance": {"reviewdesk_only": True, "cases_n": len(rows), "files_n": sum(row["input_files_n"] for row in rows),
                              "input_utf8_bytes": sum(row["input_utf8_bytes"] for row in rows), "input_lines": sum(row["input_lines"] for row in rows),
                              "sum_of_case_duration_per_repeat_ms": totals, "total_duration_ms_summary": stats(totals)},
              "limitations": ["标签和样例由了解实现的同一代理本轮自动构建；需要外部人员独立裁决，不能称独立真人或盲测。",
                              "完整场景新建且与既有测试文件分开，但共享同类Python语义模式；冻结不能消除作者对实现的了解。",
                              "每任务仅正例、困难负例、缺上下文各1题，样本很小；不代表真实项目准确率或完整缺陷覆盖率。",
                              "B01/F01/F02/F03没有本地规则，本轮模型未运行；未将其缺失候选伪装成正确、漏报或已覆盖。",
                              "候选筛选标签不是确认缺陷金标；带反证条件的提示也可能被暂定负例计为筛选假阳性，应人工复核。",
                              "本轮未执行目标源码、未调用Ruff、未请求模型；费用0来自实际零API请求，不是未知账单按0填。",
                              "耗时只测当前主机上ReviewDesk静态流水线，包含重复样本原始值；不能解释为受审项目加速。",
                              "样本不包含真实并发、真实性能测量或业务系统运行，不能证明功能/异常/效率三方向全部通过。"],
              "cases": rows}
    write_new(output, result)
    summary = ["ReviewDesk 0.5.0 冻结离线候选评价", "", "本轮自动构建、实现知情标签；非独立真人金标，模型未运行。",
               f"冻结时间：{manifest['frozen_at']}", f"样例：{len(rows)}（12任务各正例/困难负例/缺上下文各1题）",
               f"真实API调用：{calls}；实际API费用：0元；不执行受审源码。", ""]
    for dimension, values in result["by_dimension"].items():
        summary.append(f"{dimension}: 总题{values['cases_n']}；本地可支持题{values['locally_supported_cases_n']}；未覆盖题{values['not_locally_covered_cases_n']}；"
                       f"计分正例{values['positive_denominator']}、负例{values['negative_denominator']}；"
                       f"TP={values['candidate_true_positive']} FP={values['candidate_false_positive']} FN={values['candidate_false_negative']} TN={values['candidate_true_negative']}；"
                       f"标签未知题{values['oracle_unknown_cases_n']}。")
    summary.extend(["", "候选筛选假阳性题：" + ", ".join(result["total"]["false_positive_case_ids"]),
                    "本地支持任务漏候选题：" + ", ".join(result["total"]["missed_case_ids"]), "",
                    f"本机每轮36题计时段之和（毫秒，n={repeats}）：" + json.dumps(totals),
                    "仅ReviewDesk自身本地流水线耗时；不是受审程序速度或模型时延。", "", *result["limitations"], "",
                    "复核入口：cases.json、freeze_manifest.json、本结果JSON中的逐题源码哈希/全部候选/原始计时值。",
                    "复现：先核验冻结文件，再运行 其它/.venv/Scripts/python.exe 其它/scripts/evaluate_v05.py --output <新的JSON结果路径>。"])
    with output.with_suffix(".txt").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(summary) + "\n")
    print(json.dumps({"output": str(output), "sha256": digest(output), "total": result["total"],
                      "performance": result["performance"]}, ensure_ascii=False, allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path, default=EVALUATION / "results.json")
    args = parser.parse_args()
    if args.freeze:
        print(json.dumps(freeze(), ensure_ascii=False, indent=2))
        return
    if not 2 <= args.repeats <= 20:
        raise ValueError("重复次数需在2到20之间。")
    run(args.repeats, args.output)


if __name__ == "__main__":
    main()
