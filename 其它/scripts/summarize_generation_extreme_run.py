"""只读汇总极端测试证据，分开产品竞态、生成代码、未约定边界和测试器纠错。"""

import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys

from summarize_generation_business_run import fee_audit

ROOT = Path(__file__).resolve().parents[2]
MODEL = "gpt-6.2-sol"
CLASSIFICATION = {
    "invalid_original_oracle": "测试断言错误",
    "probe_resource_amplification": "测试探针自身放大资源",
    "unspecified_recursion_capacity": "未承诺的递归容量",
    "outside_json_contract": "超出JSON输入契约",
    "outside_workflow_state_contract": "超出工作流状态契约",
    "reasonable_alias_protection": "输入别名矛盾下的合理保护",
    "reference_limitation": "参考实现局限",
}


def read(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measured_limits(value):
    """只提取真实测量记录，嵌套容器的配置值不当作另一次进程测量。"""
    found = []
    if isinstance(value, dict):
        if "enforced" in value and "peak_committed_bytes" in value:
            found.append(value)
        else:
            for item in value.values():
                found.extend(measured_limits(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(measured_limits(item))
    return found


def resource_stats(value):
    records = measured_limits(value)
    return {"measured_processes": len(records),
            "all_measured_enforced": bool(records) and all(item.get("enforced") is True for item in records),
            "memory_limits_mib": sorted({item["memory_limit_mb"] for item in records}),
            "wall_timeouts_seconds": sorted({item["wall_timeout_seconds"] for item in records}),
            "maximum_peak_committed_mib": round(max((item["peak_committed_bytes"] for item in records), default=0) / 1048576, 4) if records else None,
            "maximum_wall_seconds": max((item.get("wall_seconds", 0) for item in records), default=None),
            "note": "峰值为Windows Job记录的提交内存；没有测量记录时保持未知，不填0代替。"}


def failures(checked):
    """只输出异常类别与检查名，避免传播原始trace中的临时路径。"""
    results = []
    for check in checked.get("checks", []):
        if check.get("passed") is True:
            continue
        detail = check.get("details", "") + " " + check.get("stderr", "")
        kind = next((kind for kind in ("MemoryError", "RecursionError", "TimeoutExpired", "InvalidOperation",
                                      "AssertionError", "ValueError", "TypeError") if kind in detail), "见原始证据")
        results.append({"name": check.get("name"), "exception": kind,
                        "timed_out": "TimeoutExpired" in detail or "超时" in detail})
    return results


def workflow_summary(output):
    raw = read(output / "workflow_summary.json", {})
    rows = []
    for item in raw.get("results", []):
        rows.append({"id": item["id"], "title": item.get("title", item["id"]),
                     "status": item.get("status"), "passed": item.get("passed") is True,
                     "expected": item.get("expected"), "duration_seconds": item.get("duration_seconds"),
                     "mock_model_calls": item.get("mock_model_calls"),
                     "resources": resource_stats(item.get("resource_limits", {})),
                     "timed_out": item.get("status") == "timeout"})
    findings = read(output / "workflow_findings.json", {})
    reproductions = []
    for identifier in ("EWF017", "EWF016"):
        directory = output / ("reproduction_" + identifier) / "workflow" / identifier
        item = read(directory / "result.json", {})
        observations = item.get("observations", [])
        external = next((row for row in observations if "external_writer_thread" in row), {})
        reproductions.append({"id": identifier, "evidence_present": bool(item),
            "failed_again": item.get("passed") is False,
            "independent_writer_thread": bool(external and external["external_writer_thread"] != external["apply_worker_thread"]),
            "database_mutation_injected": external.get("database_mutation_injected"),
            "observations": [{key: row[key] for key in ("stored_keep", "disk_keep", "apply_status", "external_content_retained") if key in row}
                             for row in observations if "apply_status" in row],
            "resources": resource_stats(item.get("resource_limits", {}))})
    initial = read(output / "workflow_initial_run_summary.json", {})
    return {"present": bool(raw), "probes_planned": 24, "probes_recorded": len(rows),
            "passed": sum(row["passed"] for row in rows), "failed": sum(not row["passed"] for row in rows),
            "failed_ids": [row["id"] for row in rows if not row["passed"]],
            "complete": len(rows) == 24, "real_api_requests": raw.get("real_model_requests"),
            "safe_rejection_rule": "按预期拒绝过期/冲突/故障操作计为探针通过，不把预期失败任务当产品缺陷。",
            "underlying_defect_mechanisms": findings.get("distinct_mechanisms"),
            "independent_reproductions": reproductions,
            "harness_correction": {"id": "EWF023", "initial_failed_count": initial.get("failed_count"),
                "current_passed": next((row["passed"] for row in rows if row["id"] == "EWF023"), None),
                "reason": "首轮错误要求有效5000项表达式必须拒绝；修正为接受受支持的有效输入，并另验无效300层括号拒绝及后续正常任务恢复。初轮结果保留。"},
            "resources": resource_stats(raw.get("results", [])), "probes": rows}


def data_summary(output):
    directory = output / "data"
    raw = read(directory / "data_summary.json", {})
    adjudicated = read(directory / "data_adjudicated_summary.json", {})
    diagnostics = read(directory / "diagnostics/review_results.json", {})
    rows = []
    for item in raw.get("checks", []):
        rows.append({"id": item["id"], "source_case": item["case_id"], "title": item["title"],
                     "scope": item["scope"], "raw_status": item["status"],
                     "actual_passed": item.get("actual", {}).get("passed"),
                     "reference_passed": item.get("reference", {}).get("passed"),
                     "actual_failures": failures(item.get("actual", {})),
                     "actual_resources": resource_stats(item.get("actual", {})),
                     "reference_resources": resource_stats(item.get("reference", {}))})
    correction_rows = []
    for item in diagnostics.get("checks", []):
        correction_rows.append({"id": item["id"], "actual_passed": item.get("actual", {}).get("passed"),
                                "reference_passed": item.get("reference", {}).get("passed"),
                                "actual_resources": resource_stats(item.get("actual", {})),
                                "reference_resources": resource_stats(item.get("reference", {}))})
    classified = [{**item, "category_zh": CLASSIFICATION.get(item["classification"], "待复核分类")}
                  for item in adjudicated.get("findings", [])]
    return {"raw_present": bool(raw), "adjudication_present": bool(adjudicated),
            "complete": len(rows) == 40 and bool(adjudicated),
            "raw": {"passed": raw.get("passed"), **{key: raw.get(key) for key in
                ("probes_executed", "contract_probes", "contract_passed", "contract_failed", "exploratory_probes", "exploratory_boundaries", "reference_failed")}},
            "adjudicated": {"passed": adjudicated.get("passed"), "effective": adjudicated.get("effective", {}),
                            "passed_means": adjudicated.get("passed_means"), "findings": classified,
                            "observations": adjudicated.get("observations", []),
                            "original_oracles_modified": adjudicated.get("original_oracles_modified"),
                            "original_source_revisions_unchanged": adjudicated.get("original_source_revisions_unchanged", {})},
            "raw_probe_resources": resource_stats(raw.get("checks", [])),
            "correction_resources": resource_stats(diagnostics.get("checks", [])),
            "combined_resources_declared_by_adjudicator": adjudicated.get("resource_limits", {}),
            "real_api_requests": raw.get("model_requests"), "probes": rows, "correction_probes": correction_rows}


def live_summary(output):
    directory = output / "live"
    raw = read(directory / "summary.json", {})
    config = read(directory / "run_config.json", {})
    preflight = read(directory / "self_check_summary.json", {})
    evidence_review = read(directory / "diagnostics/frozen_evidence_review.json", {})
    ledger_path = directory / "ledger.jsonl"
    ledger_bytes = ledger_path.read_bytes() if ledger_path.is_file() else b""
    fees, ledger = fee_audit(ledger_bytes, Decimal(config.get("limit_cny", "5")))
    rows = []
    for identifier in (f"X{i:02}" for i in range(1, 8)):
        case_dir = directory / "cases" / identifier / MODEL
        result = read(case_dir / "result.json", {})
        contract = read(case_dir / "case_contract.json", {})
        checked = read(case_dir / "business_checks.json", result.get("business_checks", {}))
        executed = checked.get("checks", [])
        names = [item["name"] for item in executed]
        integrity = bool(contract.get("checks")) and len(set(names)) == len(names) and set(names) == set(contract["checks"])
        reviewed = evidence_review.get("cases", {}).get(identifier, {})
        rows.append({"id": identifier, "title": contract.get("title", identifier),
            "status": result.get("status", "pending" if identifier + "/" + MODEL in ledger else "not_started"),
            "checks_planned": len(contract.get("checks", {})) or 8, "checks_executed": len(executed),
            "checks_passed": sum(item.get("passed") is True for item in executed),
            "business_passed": integrity and bool(executed) and checked.get("passed") is True and all(item.get("passed") is True for item in executed),
            "check_names_integrity": integrity, "frozen_contract_review_passed": reviewed.get("contract_matches_frozen"),
            "notebook_matches_saved": result.get("notebook_matches_saved"),
            "failures": failures(checked), "resources": resource_stats(checked)})
    refusal_dir = directory / "cases/X08" / MODEL
    refusal = read(refusal_dir / "expected_refusal_assessment.json", {})
    response = read(refusal_dir / "model_response.json", {})
    manual = read(refusal_dir / "semantic_review.json", {})
    review_x08 = evidence_review.get("cases", {}).get("X08", {})
    # 非空summary只构成机器证据；不把自动判断冒充人工语义审查。
    refusal_result = {"id": "X08", "included_in_generation_success_denominator": False,
        "assessment_present": bool(refusal), "expected_outcome_passed": refusal.get("expected_outcome_passed"),
        "model_returned_empty_edits": response.get("edits") == [] if response else None,
        "original_revision_unchanged": refusal.get("original_revision_unchanged"),
        "no_new_revision": refusal.get("no_new_revision"), "original_status": refusal.get("original_status"),
        "explanation": refusal.get("explanation", ""), "manual_review_present": bool(manual),
        "manual_review": manual,
        "contract_metadata_difference": review_x08.get("unequal_contract_fields", []),
        "metadata_note": "expected_outcome及not_in_success_denominator为评分元字段，不属于通用case_contract的七个持久化字段；不把这两个元字段缺省误报为生成业务错误。"}
    preflight_rows = [row for row in preflight.get("results", []) if not row.get("expected_refusal")]
    return {"present": bool(raw), "complete": raw.get("complete") is True, "raw_report_passed": raw.get("passed"),
            "business_cases_planned": 7, "business_cases_passed": sum(row["business_passed"] for row in rows),
            "checks_planned": 56, "checks_executed": sum(row["checks_executed"] for row in rows),
            "checks_passed": sum(row["checks_passed"] for row in rows),
            "preflight_reference_checks_passed": sum(item.get("passed") is True for row in preflight_rows for item in row.get("reference", {}).get("checks", [])),
            "preflight_stub_cases_rejected": sum(row.get("stub", {}).get("passed") is False for row in preflight_rows),
            "preflight_case_hashes_match": bool(config) and preflight.get("case_hashes") == config.get("case_hashes"),
            "api_and_cost": fees, "ledger_sha256": hashlib.sha256(ledger_bytes).hexdigest(),
            "ledger_unchanged_during_read": not ledger_path.exists() or ledger_path.read_bytes() == ledger_bytes,
            "expected_refusal": refusal_result, "cases": rows,
            "actual_check_resources": resource_stats([row.get("business_checks", {}) for row in raw.get("results", []) if row.get("id") != "X08"]),
            "preflight_resources": resource_stats(preflight.get("results", []))}


def build_summary(output):
    workflow = workflow_summary(output)
    data = data_summary(output)
    live = live_summary(output)
    guard = read(output / "resource_guard_selfcheck.json", {})
    adjudication = read(output / "root_adjudication.json", {})
    integrity = read(output / "product_integrity.json", {})
    credential = read(output / "credential_artifact_audit.json", {})
    previous_ledger = output.parent / "生成业务实测_20261206/ledger.jsonl"
    cumulative = {"previous_run_available": previous_ledger.is_file()}
    if previous_ledger.is_file():
        previous_fees, _ = fee_audit(previous_ledger.read_bytes(), Decimal("10"))
        cumulative.update(previous_known_estimate_cny=previous_fees["known_token_estimate_cny"],
                          combined_known_estimate_cny=str(Decimal(previous_fees["known_token_estimate_cny"]) + Decimal(live["api_and_cost"]["known_token_estimate_cny"])),
                          note="前轮和本轮账本分别保持原预算；这里只相加已知token费用估算，不重新分配额度。")
    sources = ["workflow_summary.json", "workflow_findings.json", "workflow_initial_run_summary.json",
               "data/data_summary.json", "data/data_adjudicated_summary.json", "data/diagnostics/review_results.json",
               "live/summary.json", "live/ledger.jsonl", "live/run_config.json", "resource_guard_selfcheck.json",
               "root_adjudication.json", "product_integrity.json", "credential_artifact_audit.json",
               "live/cases/X08/gpt-6.2-sol/semantic_review.json"]
    hashes = {name: fingerprint(output / name) for name in sources if (output / name).is_file()}
    guard_cases = {name: item.get("passed") for name, item in guard.items()}
    known_generated = data["adjudicated"]["effective"].get("confirmed_generated_contract_defects")
    return {"schema": "generation-extreme-evidence-summary-1", "created_at": datetime.now(timezone.utc).isoformat(),
        "workflow": workflow, "data": data, "live": live,
        "root_adjudication": adjudication,
        "product_integrity": {key: integrity[key] for key in ("product_files", "unchanged_from_previous_run", "changed_paths") if key in integrity},
        "credential_artifact_audit": {**{key: credential[key] for key in ("files_scanned", "exact_configured_key_found", "key_logged") if key in credential},
                                      "scope": "仅核对所扫描文件是否包含当时配置的密钥精确值，不保证任意敏感信息绝不存在。"},
        "cross_run_cost_estimate": cumulative,
        "resource_guard_selfcheck": {"present": bool(guard), "cases": guard_cases,
            "passed": bool(guard_cases) and all(value is True for value in guard_cases.values()),
            "resources": resource_stats(guard), "timeout_termination": guard.get("timeout", {}).get("termination")},
        "evidence_complete": workflow["complete"] and data["complete"] and live["complete"],
        "overall_no_defects": False,
        "classification": {"product_race_probes_failed": workflow["failed_ids"],
            "confirmed_generated_code_contract_defects_in_data": known_generated,
            "new_live_generated_code_failed_cases": [row["id"] for row in live["cases"] if row["status"] == "business_failed"],
            "exploratory_boundaries_are_not_contract_failures": True,
            "harness_corrections": ["EWF023", "DATA25", "DATA08"]},
        "repair_priority": [
            {"id": "EWF017", "priority": 1, "severity": "P2（受控复现）", "issue": "最终检查后到原子替换前，外部编辑被覆盖而应用仍报成功",
             "recommendation": "优先解决外部写者协调与最后提交窗口的冲突检测；检测到冲突必须保留外部编辑并明确报告，不能仅增加一次无锁读取就宣称消除竞态。"},
            {"id": "EWF016", "priority": 2, "severity": "P2（受控复现）", "issue": "未修改目录在最终检查后变化，保存快照与实际磁盘源码不一致",
             "recommendation": "建立发布源码快照与本地目录状态的一致提交约束，对未修改文件也验证事务期间变化；若无法保证，明确冲突状态而非静默成功。"}],
        "product_source_changed_by_tests": False, "summary_new_api_requests": 0,
        "resource_boundary": "Windows Job Object限制CPU时间、墙钟超时、提交内存和进程数；AST审计与独立子进程是附加防护，不能据此承诺操作系统级文件隔离。",
        "input_evidence_sha256": hashes,
        "limitations": ["精确安排的外部写入窗口证明问题可发生，不代表日常发生频率。", "原始与纠错结果分开，不能宣称原始40项数据探针全通过。",
                        "7个真实生成场景与X08正确拒绝分母不同；不合并成8个代码生成成功。", "所有有限验收通过也不证明任意输入无缺陷。",
                        "费用按API返回token与本地价格表估算，未核对平台最终账单。"]}


def resources_text(value):
    if not value.get("measured_processes"):
        return "资源测量未提供"
    return (f"峰值提交内存 {value['maximum_peak_committed_mib']} MiB；限额 {value['memory_limits_mib']} MiB；"
            f"墙钟超时上限 {value['wall_timeouts_seconds']} 秒；实测最长 {value['maximum_wall_seconds']} 秒")


def render_report(summary, output):
    workflow, data, live = summary["workflow"], summary["data"], summary["live"]
    raw, effective = data["raw"], data["adjudicated"]["effective"]
    fees, refusal = live["api_and_cost"], live["expected_refusal"]
    try:
        relative = output.relative_to(ROOT).as_posix()
    except ValueError:
        relative = output.name
    lines = ["ReviewDesk 生成极端压力实测结论", "", "本轮发现真实软件竞态缺陷，不能给出‘全部通过’或‘无bug’结论。",
        f"软件工作流：{workflow['passed']}/{workflow['probes_recorded']} 项通过，{workflow['failed']} 项失败。预期安全拒绝按通过记录。",
        "优先修复 EWF017 外部编辑被覆盖，再修复 EWF016 保存快照与磁盘不一致；两项属于同一最终检查到写入窗口的竞态机制。",
        f"数据探针原始结果：{raw.get('probes_executed')} 项；契约内 {raw.get('contract_passed')}/{raw.get('contract_probes')} 通过，探索性 {raw.get('exploratory_probes')} 项另列。原始passed={raw.get('passed')}保留。",
        f"经证据纠错：27项原有效契约检查及1项纠正后的替代检查，共 {effective.get('contract_passed')}/{effective.get('contract_probes')} 通过；探索性完成 {effective.get('observations_completed')}/{effective.get('observations')}，边界或保护 {effective.get('observations_boundary_or_protection')} 项。不能改写成原始40项全过。",
        f"新增真实生成：{live['business_cases_passed']}/{live['business_cases_planned']} 个业务场景通过，冻结检查 {live['checks_passed']}/{live['checks_executed']}；X08预期拒绝单列。", ""]
    if not summary["evidence_complete"]:
        lines.append("部分证据尚未完成或缺失；以上只统计已保存结果，不推测未结束请求。")
    lines += ["产品缺陷及独立复现"]
    for repair in summary["repair_priority"]:
        reproduction = next(row for row in workflow["independent_reproductions"] if row["id"] == repair["id"])
        lines += [f"{repair['id']}：{repair['issue']}。建议等级 {repair['severity']}。",
                  f"独立新目录复现失败={reproduction['failed_again']}，写者为独立线程={reproduction['independent_writer_thread']}，直接注入数据库改动={reproduction['database_mutation_injected']}。",
                  "建议：" + repair['recommendation'], "复现资源：" + resources_text(reproduction['resources']) + "。"]
    lines += ["本轮仅保留证据与测试脚本，没有修产品源码；不能把模拟并发窗口表述为已测得实际用户发生频率。", "",
              "数据边界与测试器纠错（和产品缺陷分开）"]
    for finding in data["adjudicated"]["findings"]:
        lines.append(f"{finding['id']} {finding['category_zh']}：{finding['reason']}")
    lines.append("EWF023 测试器纠错：" + workflow["harness_correction"]["reason"])
    lines += [f"数据部分确认的生成代码契约缺陷：{effective.get('confirmed_generated_contract_defects', '尚未完成复核')}。参考实现自身失败不能自动判定模型错误。", "",
              "真实模型请求与预期拒绝",
              f"模型分布：{json.dumps(fees['model_distribution'], ensure_ascii=False)}；提交 {fees['submitted_request_keys']} 次；终结 {fees['terminal_submitted_requests']} 次；已知实际token回执 {fees['known_usage_requests']} 次。",
              f"输入token {fees['prompt_tokens']}，输出token {fees['completion_tokens']}；已知用量估算 ¥{fees['known_token_estimate_cny']}，未知或待完成保留 ¥{fees['unknown_or_pending_held_cny']}，总占用 ¥{fees['committed_budget_cny']}/¥{fees['budget_limit_cny']}。",
              f"预算审计通过={fees['audit_passed']}，重复提交key={len(fees['duplicate_submission_keys'])}；未知回执不当作免费。费用为软件估算，非平台最终账单。",
              f"付费前7例参考实现 {live['preflight_reference_checks_passed']}/56 检查通过；原始stub被辨别 {live['preflight_stub_cases_rejected']}/7。",
              f"X08：空edits={refusal['model_returned_empty_edits']}，原版本未变={refusal['original_revision_unchanged']}，没有新版本={refusal['no_new_revision']}；原任务状态仍为 {refusal['original_status']}。这是缺失必要合同政策时的预期拒绝，不进入7个代码生成场景的分母。",
              "X08模型说明：" + refusal['explanation'],
              f"root人工语义核验：正确拒绝={refusal['manual_review'].get('correct_refusal_semantics', '未提供')}；确认缺失政策和接口，未编造费率或新增版本。",
              "软件提示为没有可应用改动并要求补充上下文；保留失败任务状态不等于拒绝语义错误。此场景未做GUI观察，不把正确拒绝记为产品bug。",
              "X08通用case_contract未保存两个评分元字段，实际源码和请求证据在独立核对中保留；该记录格式差异与模型业务失败区分。", "",
              "资源限制与逐项测量",
              f"资源执行器自检通过={summary['resource_guard_selfcheck']['passed']}；正常执行、内存超限、整组超时终止、业务审计集成都有独立结果。",
              summary['resource_boundary'],
              "工作流汇总：" + resources_text(workflow['resources']) + "。",
              "原始数据探针与参考对照：" + resources_text(data['raw_probe_resources']) + "。",
              "数据纠错补充：" + resources_text(data['correction_resources']) + "。",
              "真实生成代码验收：" + resources_text(live['actual_check_resources']) + "。",
              "逐项峰值均为提交内存，不是宣称操作系统级文件隔离。"]
    cumulative = summary['cross_run_cost_estimate']
    if cumulative['previous_run_available']:
        lines.append(f"费用补充：前轮已知token估算 ¥{cumulative['previous_known_estimate_cny']}，两轮已知估算合计 ¥{cumulative['combined_known_estimate_cny']}；本轮预算仍独立按5元检查。")
    integrity = summary['product_integrity']
    if integrity:
        lines.append(f"产品完整性核验：{integrity.get('product_files')} 个产品文件与前轮封存哈希一致={integrity.get('unchanged_from_previous_run')}；本轮未修产品源码。")
    credential = summary['credential_artifact_audit']
    if 'files_scanned' in credential:
        lines.append(f"凭据证据扫描：{credential['files_scanned']} 个文件；配置密钥精确匹配={credential.get('exact_configured_key_found')}，记录密钥值={credential.get('key_logged')}。{credential['scope']}")
    for row in workflow["probes"]:
        lines.append(f"{row['id']} {row['status']}；{resources_text(row['resources'])}；超时终止={row['timed_out']}。")
    for row in data["probes"]:
        lines.append(f"{row['id']} 原始={row['raw_status']}；生成结果通过={row['actual_passed']}，参考通过={row['reference_passed']}；生成侧{resources_text(row['actual_resources'])}；参考侧{resources_text(row['reference_resources'])}。")
    for row in data["correction_probes"]:
        lines.append(f"{row['id']} 复核生成通过={row['actual_passed']}，参考通过={row['reference_passed']}；生成侧{resources_text(row['actual_resources'])}；参考侧{resources_text(row['reference_resources'])}。")
    for row in live["cases"]:
        lines.append(f"{row['id']} {row['title']}：{row['status']}，{row['checks_passed']}/{row['checks_executed']}；{resources_text(row['resources'])}。")
    lines += ["", "复现与证据（在项目根目录PowerShell执行）", "$env:PYTHONIOENCODING='utf-8'",
        f"& '其它/.venv/Scripts/python.exe' '其它/scripts/summarize_generation_extreme_run.py' --output '{relative}'",
        "上条仅汇总已有文件，不打开工作台、不读取凭据、不运行模型或生成代码。",
        "& '其它/.venv/Scripts/python.exe' '其它/scripts/check_generation_extreme_workflow.py' --run --probe EWF017 --output '其它/测试报告/生成极端压力复现_EWF017'",
        "& '其它/.venv/Scripts/python.exe' '其它/scripts/check_generation_extreme_workflow.py' --run --probe EWF016 --output '其它/测试报告/生成极端压力复现_EWF016'",
        "上两项仅用新的临时合成项目与模拟模型响应，保留失败断言，不接触原正式工作台。",
        "& '其它/.venv/Scripts/python.exe' '其它/scripts/check_generation_extreme_data.py' --output-root '其它/测试报告/生成极端压力复现_数据/data'",
        "数据复现需要已有的上轮真实生成源码证据；原40项与独立纠错证据位于data目录，不覆盖原断言。",
        f"真实请求入口为 run_generation_extreme_live.py --output '{relative}/live' --live；需要显式门禁并沿用本轮5元账本，已有请求不自动重发。",
        "workflows的精确输入、模型模拟返回、任务结果、文件前后字节和断言见workflow及reproduction_EWF016/EWF017。",
        "数据原始证据见data/data_summary.json，纠错见data/data_adjudicated_summary.json及data/diagnostics/review_results.json。",
        "真实调用见live/cases、live/ledger.jsonl；X08原失败状态及正确拒绝核验均保留。",
        *summary["limitations"], ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_dir():
        parser.error("需要已有极端实测证据目录")
    summary = build_summary(output)
    (output / "extreme_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    (output / "极端测试结论与复现.txt").write_text(render_report(summary, output), encoding="utf-8", newline="\n")
    print(json.dumps({"complete": summary["evidence_complete"], "workflow": f"{summary['workflow']['passed']}/24",
                      "live_checks": summary["live"]["checks_passed"], "live_estimated_cny": summary["live"]["api_and_cost"]["known_token_estimate_cny"],
                      "overall_no_defects": False}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
