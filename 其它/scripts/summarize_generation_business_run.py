"""只读汇总真实生成证据；分别报告业务结果、产品一致性缺陷与执行器误拦。"""

import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
MODEL = "gpt-6.2-sol"
ITERATIONS = ("I01", "I02", "I03")
UI_LABELS = {
    "generated_code_visible": "生成源码可见",
    "generation_journal_lists_gpt_6_2_sol": "审查日记列出实际生成模型",
    "before_revision_preserves_requirement_and_stub": "旧版本保留需求与未完成实现",
    "after_revision_opens_generated_code": "新版本能打开生成源码",
    "gpt_recommended_option_selected_observed": "GPT推荐模型选中状态可见",
    "no_requirement_error_visible": "无需求时显示提示",
    "no_generate_button_when_no_requirement": "无需求时不提供生成操作",
    "saved_notebook_visible": "已保存记事本可见",
}


def read_json(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fee_audit(raw, limit):
    """按请求key合并追加账本；账本事件不是多个请求，已知金额仍是软件估算。"""
    events = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    latest, submitted, terminal = {}, Counter(), set()
    for event in events:
        key = event["key"]
        latest[key] = {**latest.get(key, {}), **event}
        if event["event"] == "submitted":
            submitted[key] += 1
        if event["event"] == "terminal":
            terminal.add(key)
    known_total, held, committed = Decimal(0), Decimal(0), Decimal(0)
    prompt, completion, cache_hit, cache_write = 0, 0, 0, 0
    known = 0
    models, inconsistencies = Counter(), []
    rows = []
    for key, item in latest.items():
        amount = Decimal(item.get("charged_cny", item["reserved_cny"]))
        committed += amount
        usage = item.get("usage") or {}
        usable = (key in terminal and item.get("usage_known") is True and usage.get("actual") is True
                  and all(type(usage.get(name)) is int and usage[name] >= 0 for name in ("prompt_tokens", "completion_tokens")))
        if usable:
            known += 1
            cost = Decimal(usage["estimated_cost_cny"])
            known_total += cost
            prompt += usage["prompt_tokens"]
            completion += usage["completion_tokens"]
            cache_hit += usage.get("cache_hit_tokens", 0)
            cache_write += usage.get("cache_write_tokens", 0)
            if cost != amount:
                inconsistencies.append(key + ":账本金额与用量估算不一致")
        else:
            held += amount
        if key in submitted:
            models[item.get("model", key.split("/", 1)[1])] += 1
        rows.append({"key": key, "submitted": key in submitted, "terminal": key in terminal,
                     "usage_known": usable, "budget_occupied_cny": str(amount),
                     "prompt_tokens": usage.get("prompt_tokens") if usable else None,
                     "completion_tokens": usage.get("completion_tokens") if usable else None})
    duplicates = {key: count for key, count in submitted.items() if count > 1}
    return {"source": "ledger.jsonl", "reserved_request_keys": len(latest),
            "submitted_request_keys": len(submitted), "submission_events": sum(submitted.values()),
            "terminal_submitted_requests": len(set(submitted) & terminal), "known_usage_requests": known,
            "pending_submitted_requests": sorted(set(submitted) - terminal),
            "duplicate_submission_keys": duplicates, "model_distribution": dict(models),
            "prompt_tokens": prompt, "completion_tokens": completion,
            "cache_hit_tokens": cache_hit, "cache_write_tokens": cache_write,
            "known_token_estimate_cny": str(known_total), "unknown_or_pending_held_cny": str(held),
            "committed_budget_cny": str(committed), "budget_limit_cny": str(limit),
            "within_budget": committed <= limit, "inconsistencies": inconsistencies,
            "audit_passed": not duplicates and not inconsistencies and committed <= limit,
            "cost_basis": "API返回实际token乘软件价格表及固定预算换算系数；不是平台最终账单或实时汇率",
            "requests": rows}, latest


def choose_evidence(output, directory, original, contract):
    """只有原证据未改、零新增请求且业务断言合格的恢复结果才替代原评分。"""
    recovered_dir = output / "guard_recovery" / directory.parent.name / directory.name
    recovered = read_json(recovered_dir / "result.json")
    if original.get("status") != "execution_protection_rejected" or not recovered:
        return directory, original, "original", None
    reasons = []
    if (recovered.get("passed") is not True or recovered.get("model_requests") != 0
            or recovered.get("original_artifacts_unchanged") is not True
            or recovered.get("checks_sha256") != digest(contract.get("checks", {}))):
        reasons.append("恢复结果或冻结断言不合格")
    prefix = directory.relative_to(output).as_posix() + "/"
    hashes = recovered.get("original_artifact_sha256", {})
    case_hashes = {name: sha for name, sha in hashes.items() if name.startswith(prefix)}
    if not case_hashes or any(not (output / name).is_file() or file_sha(output / name) != sha
                              for name, sha in case_hashes.items()):
        reasons.append("原场景证据指纹不一致")
    if not (recovered_dir / "after.json").is_file():
        reasons.append("缺少实际应用源码")
    if reasons:
        return directory, original, "original", reasons
    return recovered_dir, recovered, "local_guard_recovery", None


def collect_case(output, identifier, model, ledger_entry):
    directory = output / "cases" / identifier / model
    original = read_json(directory / "result.json", {})
    contract = read_json(directory / "case_contract.json", {})
    request = read_json(directory / "model_request.json", {})
    context = json.loads(request["context"]) if request.get("context") else {}
    request_isolated = (request.get("reference_implementation_included") is False and bool(context.get("files"))
                        and all(contract.get("files", {}).get(name) == content for name, content in context["files"].items()))
    selected, result, source, rejection = choose_evidence(output, directory, original, contract)
    checked = read_json(selected / "business_checks.json", result.get("business_checks", {}))
    checks = checked.get("checks", [])
    frozen = contract.get("checks", {})
    names = [item["name"] for item in checks]
    integrity = (bool(frozen) and len(names) == len(set(names)) and set(names) == set(frozen))
    assertions_passed = bool(checks) and all(item.get("passed") is True for item in checks)
    business_passed = integrity and assertions_passed and checked.get("passed") is True
    if result.get("business_checks") is not None and checked != result["business_checks"]:
        integrity = business_passed = False
    after = read_json(selected / "after.json")
    notebook = read_json(selected / "notebook.json")
    consistency = None
    if after and notebook:
        saved = after["program"].get("generation_memory", "")
        rebuilt = notebook.get("memory", "")
        consistency = {"matches": saved == rebuilt, "same_lines_different_order":
                       saved != rebuilt and sorted(saved.splitlines()) == sorted(rebuilt.splitlines()),
                       "saved_sha256": hashlib.sha256(saved.encode()).hexdigest(),
                       "recomputed_sha256": hashlib.sha256(rebuilt.encode()).hexdigest()}
    if not original:
        status = "pending" if ledger_entry else "not_started"
    else:
        status = result.get("status", "unknown")
    row = {"id": identifier, "model": model, "title": contract.get("title", original.get("title", identifier)),
           "original_status": original.get("status", "not_recorded"), "effective_status": status,
           "evidence_source": source, "recovery_rejected_reasons": rejection,
           "frozen_checks": len(frozen), "checks_executed": len(checks),
           "checks_passed": sum(item.get("passed") is True for item in checks),
           "checks_failed": sum(item.get("passed") is not True for item in checks),
           "check_evidence_integrity": integrity, "business_passed": business_passed,
           "request_source_isolation_verified": request_isolated,
           "workflow_result_passed": result.get("passed") is True,
           "compiled": result.get("compiled"), "old_revision_preserved": result.get("old_revision_preserved"),
           "journal_recorded": result.get("journal_recorded"), "notebook_present": result.get("notebook_present"),
           "notebook_consistency": consistency,
           "full_workflow_consistency_passed": business_passed and result.get("passed") is True and bool(consistency and consistency["matches"]),
           "evidence_directory": selected.relative_to(output).as_posix(),
           "original_guard_detail": original.get("details", "") if original.get("status") == "execution_protection_rejected" else "",
           "failed_check_names": [item["name"] for item in checks if item.get("passed") is not True]}
    identities = {(item["name"], digest(frozen[item["name"]])) for item in checks if item["name"] in frozen}
    return row, identities, selected, contract


def group_counts(rows, identities):
    return {"cases_planned": len(rows), "cases_business_passed": sum(row["business_passed"] for row in rows),
            "cases_pending": sum(row["effective_status"] in {"pending", "not_started"} for row in rows),
            "checks_executed": sum(row["checks_executed"] for row in rows),
            "checks_passed": sum(row["checks_passed"] for row in rows),
            "checks_failed": sum(row["checks_failed"] for row in rows),
            "unique_check_definitions": len(identities), "unique_check_names": len({name for name, sha in identities}),
            "all_business_passed": bool(rows) and all(row["business_passed"] for row in rows)}


def supplementary(output, workload_path=None, diagnostic_paths=()):
    ui = read_json(output / "ui_snapshot/browser_verification.json", {})
    ui_checks = ui.get("checks", {})
    network = ui.get("network_audit", {})
    ui_result = {"present": bool(ui), "checks_executed": len(ui_checks),
                 "checks_passed": sum(value is True for value in ui_checks.values()),
                 "passed": set(ui_checks) == set(UI_LABELS) and all(ui_checks.values())
                           and network.get("provider_calls") == 0 and not network.get("blocked_attempts"),
                 "checks": {UI_LABELS.get(key, key): value for key, value in ui_checks.items()},
                 "model_calls": network.get("provider_calls"),
                 "scope": "真实请求证据数据库副本的浏览器回读；未从界面再次调用模型"}
    workload = read_json(workload_path or output / "workload_summary.json", {})
    # 只抽取公开数量和指纹，不复制可能含临时执行路径的stdout/traceback。
    workload_fields = ("mode", "passed", "network_calls", "model_requests", "estimated_cost_cny", "checks_planned",
                       "checks_passed", "checks_failed", "operations_planned", "operations_executed",
                       "operations_expected_success", "operations_expected_rejection", "operations_executed_is_lower_bound", "completed_segments",
                       "source_sha256", "workload_script_sha256", "checks_sha256")
    workload_result = {"present": bool(workload), **{key: workload[key] for key in workload_fields if key in workload},
                       "separate_from_frozen_business_score": True}
    if workload and workload.get("mode") != "actual_generated_source":
        workload_result.update(actual_generated_source_completed=False, passed=False)
    elif workload:
        workload_result["actual_generated_source_completed"] = True
    credential = read_json(output / "credential_artifact_audit.json", {})
    credential_result = {"present": bool(credential), **{key: credential[key] for key in
        ("credential_exact_match_found", "scanned_files", "key_value_logged") if key in credential},
        "scope": "仅检测所扫描文件是否包含当时配置的GPT密钥精确值；不保证任意敏感信息绝不存在"}
    fingerprints = read_json(output / "source_fingerprints.json", {})
    changed = []
    for name, fingerprint in fingerprints.items():
        path = (ROOT / name).resolve()
        if not path.is_relative_to(ROOT) or not path.is_file() or file_sha(path) != fingerprint:
            changed.append(name)
    product_names = {name for name in fingerprints if name.startswith(("后端功能/", "前端功能/"))}
    product_changes = [name for name in changed if name in product_names]
    harness_changes = [name for name in changed if name not in product_names]
    source_result = {"present": bool(fingerprints), "files": len(fingerprints),
                     "product_files": len(product_names), "product_matching": bool(product_names) and not product_changes,
                     "product_changed_paths": product_changes, "test_harness_changed_paths": harness_changes,
                     "note": "测试脚本在封存后的可见变更单独列出，不当作产品源码变更"}
    diagnostic = []
    default_diagnostics = [output / "diagnostics" / name for name in
                           ("B_group_diagnostic_results.json", "iteration_diagnostic_results.json")]
    for path in dict.fromkeys([*default_diagnostics, *diagnostic_paths]):
        data = read_json(path, {})
        if not data:
            continue
        raw_checks = data.get("checks", data.get("results", []))
        if isinstance(data.get("cases"), dict):
            raw_checks = [check for case in data["cases"].values() for check in case.get("actual", {}).get("checks", [])]
        if isinstance(raw_checks, dict):
            raw_checks = raw_checks.get("checks", [])
        diagnostic.append({"evidence_file": path.name, "present": bool(data), "passed": data.get("actual_passed", data.get("passed")),
                           "checks_executed": len(raw_checks),
                           "checks_passed": sum(item.get("passed") is True for item in raw_checks),
                           "actual_operation_counts": data.get("actual_operation_counts", {}),
                           "separate_from_frozen_business_score": True})
    return {"ui": ui_result, "workload": workload_result, "credential_audit": credential_result,
            "product_source_fingerprints": source_result, "additional_diagnostics": diagnostic}


def build_summary(output, workload_path=None, diagnostic_paths=()):
    """读取原证据，不打开Workbench、不读取凭据、不调用网络或执行业务代码。"""
    config = read_json(output / "run_config.json")
    if not config:
        raise ValueError("缺少原实测配置")
    raw = (output / "ledger.jsonl").read_bytes()
    fees, ledger = fee_audit(raw, Decimal(config["limit_cny"]))
    rows, baseline_ids, iteration_ids, selected = [], set(), set(), []
    for identifier in [*config["case_ids"], *ITERATIONS]:
        for model in config["models"]:
            row, identities, directory, contract = collect_case(output, identifier, model, ledger.get(identifier + "/" + model))
            rows.append(row)
            (iteration_ids if identifier in ITERATIONS else baseline_ids).update(identities)
            selected.append((row, directory, contract))
    baseline = group_counts([row for row in rows if row["id"] not in ITERATIONS], baseline_ids)
    iterations = group_counts([row for row in rows if row["id"] in ITERATIONS], iteration_ids)
    iterations["new_unique_definitions_beyond_baseline"] = len(iteration_ids - baseline_ids)
    combined = group_counts(rows, baseline_ids | iteration_ids)
    combined["counting_rule"] = "每个最终选用源码快照的每条冻结检查计一次；独立检查按名称与代码指纹去重；自检、重放、UI及负载另计"
    self_check = read_json(output / "self_check_summary.json", {})
    preflight_rows = self_check.get("results", [])
    preflight = {"present": bool(self_check), "passed": self_check.get("passed") is True,
                 "reference_checks_executed": sum(len(item.get("reference", {}).get("checks", [])) for item in preflight_rows),
                 "reference_checks_passed": sum(check.get("passed") is True for item in preflight_rows for check in item.get("reference", {}).get("checks", [])),
                 "stub_cases_detected": sum(item.get("stub_detected") is True for item in preflight_rows),
                 "stub_cases_missing_module_rejected_before_checks": sum(bool(item.get("stub_rejected_missing_module")) for item in preflight_rows),
                 "stub_checks_executed": sum(item.get("stub_checks_executed", 0) for item in preflight_rows),
                 "case_hashes_match_original_config": self_check.get("case_hashes") == config.get("case_hashes"),
                 "request_source_isolation_verified": all(row["request_source_isolation_verified"] for row in rows),
                 "reference_implementations_sent_to_model": False if all(row["request_source_isolation_verified"] for row in rows) else None,
                 "scope": "参考实现仅用于付费前自检；缺失必需新模块的负对照在AST阶段被拒绝，不计作已运行业务断言"}
    defects = []
    guard_events = []
    for row in rows:
        if row["notebook_consistency"] and not row["notebook_consistency"]["matches"]:
            defects.append({"id": row["id"], "model": row["model"], "kind": "GEN085_same_revision_notebook_order",
                            "severity": "低（P3）", **row["notebook_consistency"],
                            "description": "同一已保存源码的记事本文本与重建结果顺序不一致；可能造成文本diff或上下文顺序不稳定，本轮未发现业务后果或内容丢失"})
        if row["original_status"] == "execution_protection_rejected":
            detail = row["original_guard_detail"]
            kind = ("项目私有helper导入误拦" if "私有" in detail else "标准库re.compile误拦" if "compile" in detail
                    else "dict.__setitem__基类写入误拦" if "__setitem__" in detail else "待分类执行防护拒绝")
            guard_events.append({"id": row["id"], "type": kind, "original_status": row["original_status"],
                                 "original_detail": detail, "recovered_business_passed": row["evidence_source"] == "local_guard_recovery" and row["business_passed"],
                                 "new_model_requests_for_recovery": 0 if row["evidence_source"] == "local_guard_recovery" else None})
    additions = supplementary(output, workload_path, diagnostic_paths)
    unchanged = (output / "ledger.jsonl").read_bytes() == raw
    completed = not fees["pending_submitted_requests"] and combined["all_business_passed"] and unchanged
    summary = {"schema": "generation-business-summary-1", "created_at": datetime.now(timezone.utc).isoformat(),
               "baseline": baseline, "iterations": iterations, "combined_frozen_business": combined,
               "preflight": preflight, "api_and_cost": fees,
               "known_product_defects": {"case_count": len(defects), "distinct_defect_types": len({d["kind"] for d in defects}), "cases": defects,
                    "previous_offline_boundary_tests_included_in_current_counts": False},
               "test_executor_false_rejections": {"case_count": len(guard_events), "types": len({item["type"] for item in guard_events}), "cases": guard_events,
                    "scope": "测试执行器的白名单误拦；修正执行器后重新审计原提案、本地应用，未修改模型输出/业务断言/产品源码"},
               "supplementary": additions, "cases": rows, "ledger_stable_during_summary": unchanged,
               "ledger_sha256": hashlib.sha256(raw).hexdigest(),
               "business_measurement_complete": completed,
               "full_workflow_consistency_passed": completed and all(row["full_workflow_consistency_passed"] for row in rows),
               "claims_no_bugs": False,
               "limitations": ["测试环境为当前Windows源码运行环境，业务数据为合成数据；跨设备安装包、生产并发及长期运行不在本轮范围。",
                               "有限合成业务验收不能证明任意业务或输入无缺陷。", "AST与子进程审计属于执行防护，不是操作系统沙箱。",
                               "模型费用为已返回token的本地价格估算，未核对平台最终账单。", "参考自检、额外诊断、回放及负载不混入冻结业务评分。"]}
    return summary, selected


def render_report(summary, output):
    b, i, total = summary["baseline"], summary["iterations"], summary["combined_frozen_business"]
    fees = summary["api_and_cost"]
    defects = summary["known_product_defects"]
    guards = summary["test_executor_false_rejections"]
    extra = summary["supplementary"]
    try:
        directory = output.relative_to(ROOT).as_posix()
    except ValueError:
        directory = output.name
    lines = ["ReviewDesk 生成业务实测结论", "", "本报告仅汇总已保存证据，未再次调用模型。",
             f"初始业务：{b['cases_business_passed']}/{b['cases_planned']} 个场景通过，冻结检查 {b['checks_passed']}/{b['checks_executed']} 次通过。",
             f"连续迭代：{i['cases_business_passed']}/{i['cases_planned']} 轮通过，累计回归检查 {i['checks_passed']}/{i['checks_executed']} 次通过；相对初始业务新增 {i['new_unique_definitions_beyond_baseline']} 个独立检查。",
             f"合计：{total['unique_check_definitions']} 个独立业务检查，{total['checks_executed']} 次检查执行。重复回归按源码快照计执行次数，按名称与代码指纹去重。",
             "业务检查结果不等于软件无缺陷。",
             f"产品问题：{defects['case_count']} 个场景出现 {defects['distinct_defect_types']} 类同版本记事本一致性缺陷。",
             f"测试执行器问题：{guards['case_count']} 个原始场景被白名单误拦，共 {guards['types']} 种原因；原失败证据保留。", ""]
    if not summary["business_measurement_complete"]:
        lines.append("本轮尚未全部完成或有业务未通过；以下仅为当前证据，不代表未完成请求的结论。")
    for item in defects["cases"]:
        detail = "两份文本包含相同的行，仅顺序不同" if item["same_lines_different_order"] else "文本存在超出纯排序的差异，需进一步检查"
        lines.append(f"- {item['id']}：与已知 GEN085 同类；{detail}。严重度低（P3）；潜在影响为文本diff或上下文顺序不稳定，本轮未发现业务后果或内容丢失。")
    for item in guards["cases"]:
        outcome = "原提案本地恢复后业务检查通过，新增模型请求 0" if item["recovered_business_passed"] else "尚无合格恢复结果"
        lines.append(f"- {item['id']}：{item['type']}；{outcome}。")
    lines += ["", "请求与费用", f"模型分布：{json.dumps(fees['model_distribution'], ensure_ascii=False)}。",
              f"已提交 {fees['submitted_request_keys']} 次独立请求；已终结 {fees['terminal_submitted_requests']} 次；实际token用量已知 {fees['known_usage_requests']} 次。",
              f"输入token {fees['prompt_tokens']}，输出token {fees['completion_tokens']}。已知用量估算 ¥{fees['known_token_estimate_cny']}；未知/待完成保留 ¥{fees['unknown_or_pending_held_cny']}；总预算占用 ¥{fees['committed_budget_cny']}/¥{fees['budget_limit_cny']}。",
              fees["cost_basis"] + "。", f"账本审计通过：{fees['audit_passed']}；重复提交：{len(fees['duplicate_submission_keys'])}；汇总期间账本未变：{summary['ledger_stable_during_summary']}。", "",
              "证据与边界", f"付费前参考实现自检：{summary['preflight']['reference_checks_passed']}/{summary['preflight']['reference_checks_executed']} 条；原始未完成项目被识别 {summary['preflight']['stub_cases_detected']} 个。",
              f"其中 {summary['preflight']['stub_cases_missing_module_rejected_before_checks']} 个因需求指定的新模块不存在而在AST阶段拒绝，未执行该案例业务断言。请求源码隔离核对通过={summary['preflight']['request_source_isolation_verified']}；参考实现仅用于离线自检。",
              f"UI 回读：{extra['ui']['checks_passed']}/{extra['ui']['checks_executed']} 项通过；模型调用 {extra['ui']['model_calls']}。验证使用证据数据库副本。"]
    for label, passed in extra["ui"]["checks"].items():
        lines.append(f"- {label}：{'通过' if passed else '未通过'}")
    w = extra["workload"]
    if not w["present"]:
        lines.append("附加业务负载：尚无 workload_summary.json，未计入完成结果。")
    else:
        lines.append(f"附加业务负载：模式 {w.get('mode')}，通过={w.get('passed')}；操作 {w.get('operations_executed', '未知')}/{w.get('operations_planned', '未知')} 次，检查 {w.get('checks_passed', '未知')}/{w.get('checks_planned', '未知')}。负载操作另计，不加入上述独立业务检查。")
        lines.append(f"负载预期成功操作 {w.get('operations_expected_success', '未知')}，预期拒绝 {w.get('operations_expected_rejection', '未知')}；模型请求 {w.get('model_requests', '未知')}，新增费用估算 ¥{w.get('estimated_cost_cny', '未知')}。")
    for item in extra["additional_diagnostics"]:
        lines.append(f"额外诊断 {item['evidence_file']}：{item['checks_passed']}/{item['checks_executed']} 条；独立列出，不改变冻结评分。")
        for name, counts in item["actual_operation_counts"].items():
            lines.append(f"- {name} 实际覆盖：" + "，".join(f"{key}={value}" for key, value in counts.items()) + "。")
    c = extra["credential_audit"]
    if c["present"]:
        lines.append(f"凭据证据扫描：扫描 {c.get('scanned_files')} 个文件，发现配置GPT密钥精确匹配={c.get('credential_exact_match_found')}，记录密钥值={c.get('key_value_logged')}。{c['scope']}。")
    fp = extra["product_source_fingerprints"]
    if fp["present"]:
        lines.append(f"产品源码指纹：{fp['product_files']} 个文件，当前与封存值一致={fp['product_matching']}。")
        if fp['test_harness_changed_paths']:
            lines.append("封存后的测试脚本变更（与产品源码区分）：" + "、".join(fp['test_harness_changed_paths']) + "。")
    lines += ["", "逐场景结果（原状态 / 最终证据 / 通过检查数）"]
    for row in summary["cases"]:
        lines.append(f"{row['id']} {row['title']}：{row['original_status']} / {row['evidence_source']} / {row['checks_passed']}/{row['checks_executed']}；业务通过={row['business_passed']}。")
    lines += ["", "运行与离线复现（在项目根目录 PowerShell 执行）", "$env:PYTHONIOENCODING='utf-8'",
              f"& '其它/.venv/Scripts/python.exe' '其它/scripts/summarize_generation_business_run.py' --output '{directory}'",
              "上条命令只汇总已有文件，不执行项目、不访问网络。",
              f"& '其它/.venv/Scripts/python.exe' '其它/scripts/run_generation_business_live.py' --replay '{directory}'",
              "该命令使用已保存源码与冻结断言离线重放，包含合格恢复版本；不改原始结果、不调用模型。",
              f"& '其它/.venv/Scripts/python.exe' '其它/scripts/run_generation_business_iterations_live.py' --replay '{directory}'",
              "重放连续三轮实际已保存版本，无API调用。",
              "正式请求入口需要显式 --live，并使用同一输出目录、同一账本及原预算；已有请求不会自动重发。",
              f"& '其它/.venv/Scripts/python.exe' '其它/scripts/run_generation_business_live.py' --output '{directory}' --models gpt-6.2-sol --max-cost-cny 10 --live",
              f"& '其它/.venv/Scripts/python.exe' '其它/scripts/run_generation_business_iterations_live.py' --output '{directory}' --live",
              "此前离线100项边界测试与本轮业务检查分开，不能相加为本轮模型生成案例数。",
              *summary["limitations"], ""]
    return "\n".join(lines)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workload", type=Path)
    parser.add_argument("--diagnostic", type=Path, action="append", default=[])
    args = parser.parse_args()
    try:
        output = args.output.resolve()
        summary, selected = build_summary(output, args.workload, args.diagnostic)
        write_json(output / "综合结果.json", summary)
        (output / "测试结论与复现.txt").write_text(render_report(summary, output), encoding="utf-8", newline="\n")
        print(json.dumps({"business_complete": summary["business_measurement_complete"],
                          "executions": summary["combined_frozen_business"]["checks_executed"],
                          "unique_checks": summary["combined_frozen_business"]["unique_check_definitions"],
                          "known_product_defect_cases": summary["known_product_defects"]["case_count"],
                          "full_workflow_consistency_passed": summary["full_workflow_consistency_passed"]}, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, OSError) as exc:
        print(f"汇总失败：{type(exc).__name__}；请核对完整证据文件，原结果未修改。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
