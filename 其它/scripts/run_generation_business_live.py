"""显式 --live 的 GPT 生成业务验证；逐请求预算账本、断点续跑，绝不自动重发。"""

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "后端功能"))
from reviewdesk import generation_workflow as generation
from reviewdesk.api import ApiError
from reviewdesk.providers import provider_for_model
from reviewdesk.storage import CredentialStore
from reviewdesk.workbench import Workbench
from run_generation_business_checks import ALLOWED_STDLIB, run_checks


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def run_lock(output):
    """同目录只允许一个付费执行者；进程退出后系统自动释放锁，支持断点续跑。"""
    with (output / "run.lock").open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("该输出目录已有执行进程，禁止并发重复付费") from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def load_cases():
    """参考实现仅保留给离线oracle自检，不拼入工作台项目或模型上下文。"""
    cases = []
    for suffix in ("a", "b"):
        path = ROOT / "其它/tests" / f"generation_business_cases_{suffix}.py"
        spec = importlib.util.spec_from_file_location(f"business_cases_{suffix}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cases.extend(module.CASES)
    identifiers = set()
    for case in cases:
        identifier = case["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", identifier) or identifier in identifiers:
            raise ValueError("业务案例ID不规范或重复")
        identifiers.add(identifier)
        if case["active_path"] not in case["files"] or not case.get("checks"):
            raise ValueError(f"{identifier} 缺少活动文件或业务断言")
    return cases


class Evidence:
    def __init__(self, output):
        self.output = output
        self.secrets = []

    def safe(self, value):
        if isinstance(value, str):
            for secret in self.secrets:
                if secret:
                    value = value.replace(secret, "[REDACTED]")
            return value
        if isinstance(value, dict):
            return {key: self.safe(item) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [self.safe(item) for item in value]
        return value

    def write(self, relative, data):
        target = self.output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(self.safe(data), stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)

    def sources(self, relative, files):
        # 源码也经过精确凭据脱敏；禁止参考实现传入此函数。
        for name, content in files.items():
            path = Path(name)
            if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
                raise ValueError("拒绝写出源码路径")
            target = self.output / relative / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.safe(content), encoding="utf-8", newline="")


class Ledger:
    """追加并fsync后才允许提交；不明确的请求保留预留额且永不重发。"""
    def __init__(self, evidence, limit):
        self.evidence, self.limit = evidence, limit
        config = evidence.output / "run_config.json"
        if config.exists() and Decimal(json.loads(config.read_text(encoding="utf-8"))["limit_cny"]) != limit:
            raise ValueError("账本预算与本轮原始配置不一致，禁止另开额度")
        self.path = evidence.output / "ledger.jsonl"
        self.events = []
        if self.path.exists():
            for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
                try:
                    self.events.append(json.loads(line))
                except ValueError:
                    raise ValueError(f"账本第{number}行损坏，停止而不猜测收费状态") from None

    def latest(self):
        result = {}
        for event in self.events:
            result[event["key"]] = {**result.get(event["key"], {}), **event}
        return result

    def committed(self):
        return sum((Decimal(item.get("charged_cny", item["reserved_cny"]))
                    for item in self.latest().values()), Decimal(0))

    def append(self, key, event, **fields):
        data = self.evidence.safe({"key": key, "event": event, "time": now(), **fields})
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(data, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.events.append(data)

    def reserve(self, key, estimate, **fields):
        if key in self.latest():
            raise ValueError("该案例/模型已有请求记录，禁止重复预留和重发")
        if not estimate.is_finite() or estimate <= 0 or self.committed() + estimate > self.limit:
            return False
        self.append(key, "reserved_before_submission", reserved_cny=str(estimate), **fields)
        return True

    def terminal(self, key, job):
        reserved = Decimal(self.latest()[key]["reserved_cny"])
        usage = job.get("usage") or {}
        charged, known = reserved, False
        if usage.get("actual") is True and all(type(usage.get(field)) is int and usage[field] >= 0
                                               for field in ("prompt_tokens", "completion_tokens")):
            try:
                cost = Decimal(usage["estimated_cost_cny"])
                if cost.is_finite() and cost >= 0:
                    charged, known = cost, True
            except (KeyError, TypeError, InvalidOperation):
                pass
        self.append(key, "terminal", job_id=job["id"], job_status=job["status"],
                    charged_cny=str(charged), usage_known=known, usage=usage,
                    cost_basis="API返回token乘软件价格表，非平台账单" if known else "用量未知，保留发送前预留额")


def wait_job(workspace, job_id, label):
    """轮询超过常见网络超时仍等待原任务终结，不把轮询超时当作可重试。"""
    started, next_update = time.monotonic(), time.monotonic() + 20
    while True:
        job = workspace.store.get_job(job_id)
        if job["status"] not in {"queued", "running"}:
            return job
        if time.monotonic() >= next_update:
            print(f"[{label}] 原任务仍在{job['status']}，已等待{int(time.monotonic()-started)}秒；不重发", flush=True)
            next_update += 20
        time.sleep(.15)


def must_finish(workspace, job_id, label):
    job = wait_job(workspace, job_id, label)
    if job["status"] != "succeeded":
        raise RuntimeError(f"{label}失败：{job.get('error', '')}")
    return job


def case_hash(case):
    return hashlib.sha256(json.dumps(case, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@contextmanager
def observe_model_call(evidence, relative):
    """仅旁路保存实际调用参数与解析返回，不改参数、返回值，也不增加调用。"""
    original = generation.OpenAIClient.complete

    def observed(client, instructions, context, *args, **kwargs):
        safe_instructions, safe_context = evidence.safe(instructions), evidence.safe(context)
        evidence.write(relative / "model_request.json", {
            "instructions": safe_instructions, "context": safe_context,
            "instructions_sha256": hashlib.sha256(safe_instructions.encode()).hexdigest(),
            "context_sha256": hashlib.sha256(safe_context.encode()).hexdigest(),
            "model": args[0] if args else kwargs.get("model"), "list_field": kwargs.get("list_field"),
            "recorded_at": now(), "reference_implementation_included": False})
        try:
            response, usage = original(client, instructions, context, *args, **kwargs)
        except ApiError as exc:
            evidence.write(relative / "model_error.json", {"kind": exc.kind, "message": str(exc),
                           "usage": asdict(exc.usage) if exc.usage else None})
            raise
        evidence.write(relative / "model_response.json", response)
        evidence.write(relative / "model_response_usage.json", asdict(usage))
        return response, usage

    generation.OpenAIClient.complete = observed
    try:
        yield
    finally:
        generation.OpenAIClient.complete = original


def self_check(cases, evidence):
    def one(case):
        reference = case.get("reference_files")
        expected = run_checks(reference, case["checks"]) if reference else {"passed": False, "error": "无参考实现，无法验证oracle"}
        original = run_checks(case["files"], case["checks"])
        discriminating = bool(original.get("checks")) and any(not check["passed"] for check in original["checks"])
        # 新模块正是需求目标时，原始项目无法导入它，是有效但未运行断言的负对照。
        missing = set(reference or {}) - set(case["files"])
        missing_roots = {path.split("/")[0].removesuffix(".py") for path in missing}
        imported = set()
        for code in [*case["checks"].values(), *case["files"].values()]:
            for node in ast.walk(ast.parse(code)):
                if isinstance(node, ast.Import):
                    imported.update(item.name.split(".")[0] for item in node.names)
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    imported.add((node.module or "").split(".")[0])
        required_text = case["requirement_summary"] + "\n" + "\n".join(case["files"].values())
        requested_missing = {root for root in imported & missing_roots
                             if root + ".py" in required_text or root + "." in required_text}
        existing_roots = {path.split("/")[0].removesuffix(".py") for path in case["files"]}
        unknown_imports = imported - ALLOWED_STDLIB - existing_roots
        rejected_missing = bool(expected["passed"] and not original.get("checks") and requested_missing
                                and unknown_imports <= requested_missing
                                and "导入不在白名单" in original.get("audit", {}).get("error", ""))
        discriminating = discriminating or rejected_missing
        result = {"id": case["id"], "title": case["title"], "reference": expected, "stub": original,
                  "passed": bool(expected["passed"] and discriminating), "stub_detected": discriminating,
                  "stub_rejected_missing_module": sorted(requested_missing) if rejected_missing else [],
                  "reference_checks_executed": len(expected.get("checks", [])),
                  "stub_checks_executed": len(original.get("checks", [])), "case_hash": case_hash(case)}
        evidence.write(Path("self_check") / case["id"] / "result.json", result)
        print(f"[self-check {case['id']}] reference={expected['passed']} stub_detected={discriminating}", flush=True)
        return result
    # 自检没有网络请求；案例相互隔离，可以并行减少准备时间。
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one, cases))
    summary = {"mode": "offline_self_check", "network_calls": 0, "passed": all(r["passed"] for r in results),
               "case_hashes": {case["id"]: case_hash(case) for case in cases},
               "cases": len(results), "results": results, "finished_at": now()}
    evidence.write("self_check_summary.json", summary)
    return summary


def replay(directory, cases):
    evidence = Evidence(directory)
    config = json.loads((directory / "run_config.json").read_text(encoding="utf-8"))
    results = []
    for case in cases:
        case_id, model = case["id"], "gpt-6.2-sol"
        if case_hash(case) != config.get("case_hashes", {}).get(case_id):
            raise ValueError(f"{case_id} 离线回放定义与冻结指纹不一致")
        original = directory / "cases" / case_id / model
        recovery = directory / "guard_recovery" / case_id / model
        location = original
        if not (original / "after.json").exists() and (recovery / "result.json").exists():
            recovered = json.loads((recovery / "result.json").read_text(encoding="utf-8"))
            if recovered.get("passed") and recovered.get("original_artifacts_unchanged"):
                location = recovery
        source = location / "after.json"
        if not source.exists():
            results.append({"id": case_id, "model": model, "passed": False, "status": "not_applied"})
            continue
        contract = json.loads((original / "case_contract.json").read_text(encoding="utf-8"))
        if contract["checks"] != case["checks"]:
            raise ValueError(f"{case_id} 已保存断言与冻结定义不一致")
        stored = json.loads(source.read_text(encoding="utf-8"))
        if any(hashlib.sha256(s["content"].encode()).hexdigest() != s["sha256"] for s in stored["sources"]):
            raise ValueError(f"{case_id} 保存的源码指纹不一致")
        files = {s["path"]: s["content"] for s in stored["sources"]}
        checks = run_checks(files, case["checks"])
        results.append({"id": case_id, "model": model, "checks": checks, "passed": checks["passed"],
                        "source_evidence": location.relative_to(directory).as_posix()})
        print(f"[replay {case_id}/{model}] business_pass={checks['passed']}", flush=True)
    summary = {"mode": "offline_replay", "network_calls": 0, "results": results,
               "passed": bool(results) and all(r["passed"] for r in results), "finished_at": now()}
    evidence.write("replay_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".json", summary)
    return summary


def perform_case(workspace, case, model, evidence, ledger):
    """单场景可复用入口；追加需求须继续传入同一Evidence/Ledger，不能新开预算。"""
    if provider_for_model(model) != "openai":
        raise ValueError("用户要求只测GPT，拒绝其他提供方")
    key = case["id"] + "/" + model
    relative = Path("cases") / case["id"] / model
    result = {"id": case["id"], "title": case["title"], "model": model, "risk": case["risk"],
              "requirement_summary": case["requirement_summary"], "started_at": now(), "passed": False,
              "paid_request_submitted": False, "status": "preparing", "automatic_retry": False}
    jobs = []
    try:
        evidence.write(relative / "case_contract.json", {k: case[k] for k in
            ("id", "title", "files", "active_path", "checks", "risk", "requirement_summary")})
        # 只传原始需求项目；reference_files不进入import、preview或请求序列化。
        drafts = []
        if case.get("base_revision_id"):
            before = workspace.get_revision(case["base_revision_id"])
            original = {"revision_id": before["revision_id"], "project_id": before["project_id"]}
            base_files = {source["path"]: source["content"] for source in before["sources"]}
            if set(case["files"]) != set(base_files):
                raise ValueError("迭代需求必须基于相同已保存文件集合；新增模块由生成补丁创建")
            for path, content in case["files"].items():
                if content != base_files[path]:
                    opened = workspace.open_editor(original["revision_id"], path)
                    drafts.append({**{k: opened[k] for k in ("path", "expected_sha256", "disk_sha256")}, "content": content})
            if not drafts:
                raise ValueError("迭代案例没有新增需求草稿")
            result["iteration_base_revision_id"] = original["revision_id"]
            evidence.write(relative / "drafts.json", drafts)
        else:
            imported = must_finish(workspace, workspace.import_files(
                f"业务实测 {case['id']} {model}", [{"path": name, "content": text} for name, text in case["files"].items()],
                new_project=True), key + " import")
            jobs.append(imported)
            original = imported["result"]
            before = workspace.get_revision(original["revision_id"])
        evidence.write(relative / "before.json", before)
        evidence.sources(relative / "source_before", {s["path"]: s["content"] for s in before["sources"]})
        preview = generation.preview_generation(workspace, revision_id=original["revision_id"],
            active_path=case["active_path"], drafts=drafts, model=model, mode="ai", budget=24000,
            max_cost_cny=str(ledger.limit))
        evidence.write(relative / "preview.json", preview)
        if not preview["generation_allowed"]:
            result.update(status="budget_blocked", details=preview["budget_error"])
            return result
        estimate = Decimal(preview["estimated_cost_cny"])
        if not ledger.reserve(key, estimate, model=model, case_id=case["id"],
                              preview_id=preview["preview_id"], revision_id=original["revision_id"]):
            result.update(status="budget_blocked", details="总预算不足，未发送请求")
            return result
        result["reserved_cny"] = str(estimate)
        with observe_model_call(evidence, relative):
            try:
                job_id = generation.start_generation(workspace, preview["preview_id"])
            except ValueError as exc:
                # start_generation 的同步 ValueError 在提交前；不需要收费重试。
                ledger.append(key, "rejected_before_submission", charged_cny="0", reason=str(exc))
                raise
            result["paid_request_submitted"] = True
            ledger.append(key, "submitted", job_id=job_id)
            print(f"[{key}] 已提交真实请求，预留¥{estimate}", flush=True)
            generated = wait_job(workspace, job_id, key)
        jobs.append(generated)
        ledger.terminal(key, generated)
        evidence.write(relative / "usage.json", generated.get("usage"))
        result["usage"] = generated.get("usage")
        result["generation_job_id"] = job_id
        if generated["status"] != "succeeded":
            failure_kind = ("software_validation_rejected" if generated.get("request_status") == "response_received"
                            else "model_response_or_transport_failure")
            result.update(status="generation_failed", failure_kind=failure_kind, details=generated.get("error", ""))
            error_path = evidence.output / relative / "model_error.json"
            if error_path.exists():
                result["model_error_kind"] = json.loads(error_path.read_text(encoding="utf-8"))["kind"]
            return result
        proposal = generated["result"]
        evidence.write(relative / "proposal.json", proposal)
        evidence.write(relative / "diff.json", [{k: edit.get(k) for k in ("path", "action", "before", "after", "diff", "reason")} for edit in proposal["edits"]])
        if not proposal.get("edits") or not proposal.get("proposal_id"):
            raise ValueError("缺少可检查的生成补丁")
        proposed_files = {source["path"]: source["content"] for source in before["sources"]}
        proposed_files.update({edit["path"]: edit["after"] for edit in proposal["edits"]})
        # 不运行候选代码，先做AST审计；危险候选不会进入业务执行。
        from run_generation_business_checks import audit_sources
        try:
            result["proposal_audit"] = audit_sources(proposed_files, case["checks"])
        except (ValueError, SyntaxError) as exc:
            result.update(status="execution_protection_rejected", failure_kind="AST_audit", details=str(exc))
            return result
        applied = must_finish(workspace, generation.apply_generation(workspace, proposal["proposal_id"],
            original["revision_id"]), key + " apply")
        jobs.append(applied)
        latest = applied["result"]
        after = workspace.get_revision(latest["revision_id"])
        after_files = {source["path"]: source["content"] for source in after["sources"]}
        evidence.write(relative / "after.json", after)
        evidence.sources(relative / "source_after", after_files)
        old_preserved = workspace.get_revision(original["revision_id"]) == before
        journal = workspace.project_journal(original["project_id"])
        notebook = generation.notebook(workspace, latest["revision_id"])
        evidence.write(relative / "journal.json", journal)
        evidence.write(relative / "notebook.json", notebook)
        # 实际对子进程中的项目文件compile/import，再逐条执行业务断言。
        checked = run_checks(after_files, case["checks"])
        evidence.write(relative / "business_checks.json", checked)
        result.update(status="business_passed" if checked["passed"] else "business_failed",
            failure_kind=checked.get("failure_kind", ""), compiled=checked.get("audit", {}).get("compiled", False),
            old_revision_preserved=old_preserved, source_revision_id=original["revision_id"],
            result_revision_id=latest["revision_id"], changed_paths=latest["changed_paths"],
            created_paths=latest.get("created_paths", []), business_checks=checked,
            journal_recorded=any(event["kind"] == "generation" and event["revision_id"] == latest["revision_id"] for event in journal["events"]),
            notebook_present=bool(notebook["memory"]), notebook_matches_saved=notebook["memory"] == after["program"]["generation_memory"])
        result["passed"] = bool(checked["passed"] and old_preserved and result["journal_recorded"] and result["notebook_present"])
        return result
    except Exception as exc:
        result.update(status="workflow_failed", error_type=type(exc).__name__, details=str(exc))
        return result
    finally:
        result["finished_at"] = now()
        evidence.write(relative / "jobs.json", jobs)
        evidence.write(relative / "result.json", result)
        if key in ledger.latest():
            ledger.append(key, "result_recorded", result_status=result["status"], passed=result["passed"])
        print(f"[{key}] {result['status']}；累计预留/已知估算¥{ledger.committed()}/{ledger.limit}", flush=True)


def live(cases, models, evidence, limit):
    with run_lock(evidence.output):
        return _live_locked(cases, models, evidence, limit)


def _live_locked(cases, models, evidence, limit):
    self_check_path = evidence.output / "self_check_summary.json"
    if not self_check_path.exists():
        raise ValueError("真实调用前必须先在同一输出目录运行 --self-check")
    preflight = json.loads(self_check_path.read_text(encoding="utf-8"))
    if not preflight.get("passed") or any(preflight.get("case_hashes", {}).get(case["id"]) != case_hash(case) for case in cases):
        raise ValueError("参考实现/原始stub自检未全部通过或案例已变化，未发送请求")
    ledger = Ledger(evidence, limit)
    workspace = Workbench(evidence.output / "workbench")
    try:
        # 仅从系统凭据读取；不接受环境变量、命令行key或报告内key。
        secret = CredentialStore("ReviewDesk/OpenAI").get_key()
        if not secret:
            raise ValueError("Windows凭据管理器没有GPT密钥；未发送任何请求")
        evidence.secrets.append(secret)
        workspace.set_key(secret, False, "openai")
        secret = ""
        results, stopped, budget_stopped, early_stop = [], False, False, None
        last_failure, failure_count = None, 0

        def repeated_failure(result):
            nonlocal last_failure, failure_count, early_stop
            if result.get("status") not in {"generation_failed", "workflow_failed"}:
                last_failure, failure_count = None, 0
                return False
            signature = (result["status"], result.get("model_error_kind"),
                         result.get("failure_kind"), result.get("error_type"))
            failure_count = failure_count + 1 if signature == last_failure else 1
            last_failure = signature
            if failure_count >= 3:
                early_stop = {"reason": "连续三次同类生成/工作流失败，停止后续付费请求", "signature": signature,
                              "consecutive_failures": failure_count}
                return True
            return False
        for case in cases:
            for model in models:
                key = case["id"] + "/" + model
                previous = ledger.latest().get(key)
                result_path = Path("cases") / case["id"] / model / "result.json"
                if previous:
                    # 断点续跑只核对旧任务，不重新调用模型；RAM提案不可跨进程恢复。
                    if previous.get("job_id") and "charged_cny" not in previous:
                        job = wait_job(workspace, previous["job_id"], key + " resumed")
                        ledger.terminal(key, job)
                        evidence.write(Path("cases") / case["id"] / model / "recovered_job.json", job)
                    path = evidence.output / result_path
                    result = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
                        "id": case["id"], "model": model, "status": "previous_request_not_retried",
                        "passed": False, "details": "已有预留/提交记录；结果或内存提案未恢复，不自动重发"}
                    evidence.write(result_path, result)
                    results.append(result)
                    print(f"[{key}] 读取既有记录，不重复付费", flush=True)
                    if repeated_failure(result):
                        stopped = True
                        break
                    continue
                if ledger.committed() >= limit:
                    stopped = budget_stopped = True
                    break
                result = perform_case(workspace, case, model, evidence, ledger)
                results.append(result)
                evidence.write("summary.json", {"mode": "live", "complete": False, "results": results,
                    "budget_limit_cny": str(limit), "committed_estimate_cny": str(ledger.committed()), "updated_at": now()})
                if result["status"] == "budget_blocked":
                    stopped = budget_stopped = True
                    break
                if repeated_failure(result):
                    stopped = True
                    print("连续三次同类失败，停止剩余请求；不自动重试。", flush=True)
                    break
            if stopped:
                break
        summary = {"mode": "live", "complete": not stopped, "budget_stopped": budget_stopped, "early_stop": early_stop,
            "budget_limit_cny": str(limit), "committed_estimate_cny": str(ledger.committed()),
            "requests_reserved": len(ledger.latest()), "results": results,
            "passed": bool(results) and not stopped and ledger.committed() <= limit and all(r["passed"] for r in results),
            "finished_at": now(), "cost_note": "API返回token按软件价格表估算，非平台最终账单；未知用量保留预留额",
            "execution_note": "AST白名单、独立子进程、审计hook与20秒超时；不是操作系统沙箱"}
        evidence.write("summary.json", summary)
        return summary
    finally:
        workspace.close()
        workspace.session_key = workspace.openai_session_key = ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--models", default="gpt-6.2-sol")
    parser.add_argument("--case-ids", default="")
    parser.add_argument("--max-cost-cny", default="10", help="本轮所有请求累计保守预算，不是每次请求预算")
    gate = parser.add_mutually_exclusive_group(required=True)
    gate.add_argument("--live", action="store_true")
    gate.add_argument("--self-check", action="store_true")
    gate.add_argument("--replay", type=Path, metavar="OUTPUT")
    arguments = parser.parse_args()
    try:
        cases = load_cases()
        if {case["id"] for case in cases} != {f"B{i:02}" for i in range(1, 25)} or any(len(case["checks"]) < 8 for case in cases):
            raise ValueError("主业务集必须恰好为B01–B24且每例至少8条独立断言")
        selected = set(filter(None, arguments.case_ids.split(",")))
        if selected - {case["id"] for case in cases}:
            raise ValueError("--case-ids 包含未知场景")
        cases = [case for case in cases if not selected or case["id"] in selected]
        models = list(dict.fromkeys(filter(None, arguments.models.split(","))))
        if not models or any(provider_for_model(model) != "openai" for model in models):
            raise ValueError("本轮只允许GPT模型；禁止DeepSeek请求")
        limit = Decimal(arguments.max_cost_cny)
        if not limit.is_finite() or not 0 < limit <= 10:
            raise ValueError("总费用上限必须大于0且不超过10元")
        if arguments.replay:
            summary = replay(arguments.replay.resolve(), cases)
        else:
            if not arguments.output:
                raise ValueError("需要 --output NEWDIR")
            output = arguments.output.resolve()
            existed = output.exists()
            output.mkdir(parents=True, exist_ok=True)
            evidence = Evidence(output)
            config = {"models": models, "case_ids": [case["id"] for case in cases],
                      "case_hashes": {case["id"]: case_hash(case) for case in cases},
                      "limit_cny": str(limit), "schema": "generation-business-1"}
            config_path = output / "run_config.json"
            if config_path.exists():
                if json.loads(config_path.read_text(encoding="utf-8")) != config:
                    if arguments.self_check and not (output / "ledger.jsonl").exists():
                        evidence.write("run_config.json", config)
                    else:
                        raise ValueError("续跑配置/案例定义变化；请使用新输出目录，避免混合证据")
            elif existed and any(output.iterdir()):
                raise ValueError("输出目录已有其他内容；请选择新目录")
            else:
                evidence.write("run_config.json", config)
            summary = live(cases, models, evidence, limit) if arguments.live else self_check(cases, evidence)
        print(json.dumps({"passed": summary["passed"], "mode": summary["mode"], "finished_at": summary["finished_at"]}, ensure_ascii=False), flush=True)
        return 0 if summary["passed"] else 1
    except Exception as exc:
        # 不输出异常中的可能敏感运行对象或凭据。
        print(f"停止：{type(exc).__name__}；{str(exc) if isinstance(exc, ValueError) else '请核对本地状态；不会自动重发请求'}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
