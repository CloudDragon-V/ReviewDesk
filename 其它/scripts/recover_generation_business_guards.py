"""--recover 仅重新审计、应用已保存提案；不读取凭据、不重发模型请求、不改原结果。"""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import http.client
import json
from pathlib import Path
import socket
import sys
import urllib.request
from unittest.mock import patch

from run_generation_business_live import (
    Evidence, Workbench, CredentialStore, case_hash, generation, load_cases,
    must_finish, now, run_lock,
)
from run_generation_business_checks import audit_sources, run_checks


MODEL = "gpt-6.2-sol"
CONTRACT_FIELDS = ("id", "title", "files", "active_path", "checks", "risk", "requirement_summary")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def source_files(revision):
    """同时核验数据库/证据中每个源码的内容指纹，拒绝重复路径。"""
    files = {}
    for source in revision["sources"]:
        if source["path"] in files or sha(source["content"]) != source["sha256"]:
            raise ValueError("源码路径重复或保存的SHA256不匹配")
        files[source["path"]] = source["content"]
    return files


@contextmanager
def deny_external_calls():
    """恢复过程不给凭据；父进程模型/HTTP/socket入口全部禁止，子进程沿用审计钩子。"""
    attempts = []

    def deny(label):
        def blocked(*args, **kwargs):
            attempts.append(label)
            raise RuntimeError("本地恢复禁止外部调用或修改凭据：" + label)
        return blocked

    with ExitStack() as stack:
        stack.enter_context(patch.object(CredentialStore, "get_key", return_value=""))
        for owner, name in (
            (CredentialStore, "set_key"), (CredentialStore, "delete_key"),
            (generation, "start_generation"),
            (generation.OpenAIClient, "complete"), (generation.DeepSeekClient, "complete"),
            (urllib.request, "urlopen"), (urllib.request.OpenerDirector, "open"),
            (http.client.HTTPConnection, "request"), (http.client.HTTPConnection, "connect"),
            (http.client.HTTPSConnection, "connect"), (socket, "create_connection"),
            (socket, "getaddrinfo"), (socket.socket, "connect"), (socket.socket, "connect_ex"),
            (socket.socket, "sendto"), (socket.socket, "sendall"), (socket.socket, "bind"),
        ):
            stack.enter_context(patch.object(owner, name, side_effect=deny(name)))
        yield attempts


def artifact_hashes(output, directory):
    """原账本、配置和该场景的所有原始证据均只读；另存指纹证明未被覆盖。"""
    paths = [output / name for name in ("ledger.jsonl", "run_config.json", "self_check_summary.json")]
    paths.extend(path for path in directory.rglob("*") if path.is_file())
    return {path.relative_to(output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(paths) if path.is_file()}


def verify_contract(output, directory, config, cases):
    """普通场景对照冻结夹具；迭代场景只读原来已构造的case与断言指纹。"""
    contract = read_json(directory / "case_contract.json")
    iteration_path = directory / "iteration_input.json"
    if iteration_path.exists():
        frozen_input = read_json(iteration_path)
        case = frozen_input["case"]
        if (case_hash(case) != frozen_input["case_sha256"]
                or case_hash(case["checks"]) != frozen_input["checks_sha256"]
                or len(case["checks"]) != frozen_input["checks_count"]):
            raise ValueError("迭代输入或断言指纹不一致")
    else:
        frozen_input = None
        case = cases.get(contract["id"])
        if not case or case_hash(case) != config["case_hashes"].get(contract["id"]):
            raise ValueError("原冻结案例定义发生变化，不能恢复")
    if {key: case[key] for key in CONTRACT_FIELDS} != contract:
        raise ValueError("原case_contract与冻结案例不一致")
    if contract["id"] != directory.parent.name or directory.name != MODEL:
        raise ValueError("案例标识或模型与证据目录不一致")
    return contract, case, frozen_input


def verify_proposal(workspace, directory, contract, case, iteration):
    """完整重放纯校验，不调用生成接口；精确比较原响应产生的全部编辑。"""
    before = read_json(directory / "before.json")
    revision_id = before["revision_id"]
    if workspace.get_revision(revision_id) != before:
        raise ValueError("原版本持久化内容与before证据不一致")
    files = source_files(before)
    drafts_path = directory / "drafts.json"
    drafts = read_json(drafts_path) if drafts_path.exists() else []
    if iteration:
        if (case.get("base_revision_id") != revision_id
                or iteration["source_revision_id"] != revision_id
                or iteration["project_id"] != before["project_id"]
                or iteration["previous_sources_sha256"] != case_hash(files)):
            raise ValueError("迭代原版本指纹或项目不一致")
    elif drafts:
        raise ValueError("普通案例不应包含未冻结的编辑器草稿")
    frozen = generation._freeze(workspace, revision_id, drafts)
    if frozen["files"] != contract["files"] or frozen["base_files"] != files:
        raise ValueError("草稿合并后的源码与冻结需求不一致")
    preview = read_json(directory / "preview.json")
    original = read_json(directory / "proposal.json")
    request = read_json(directory / "model_request.json")
    response = read_json(directory / "model_response.json")
    if (preview["revision_id"] != revision_id or original["revision_id"] != revision_id
            or preview["model"] != MODEL or request["model"] != MODEL
            or preview["mode"] != "ai" or original["mode"] != "ai"):
        raise ValueError("提案、请求或预览不属于同一原版本/模型")
    if (sha(request["instructions"]) != request["instructions_sha256"]
            or sha(request["context"]) != request["context_sha256"]
            or request.get("reference_implementation_included") is not False):
        raise ValueError("原请求指纹或参考实现隔离标记不一致")
    context = json.loads(request["context"])
    allowed = {item["path"] for item in preview["files"]}
    safe_files = generation._safe(frozen["files"])
    requirements = generation.compiler.scan_requirements(safe_files)
    expected_requirements = [{key: block[key] for key in ("id", "path", "start_line", "end_line", "text")}
                             for block in requirements]
    if (set(context["files"]) != allowed or not allowed.issubset(safe_files)
            or context["files"] != {name: safe_files[name] for name in context["files"]}
            or context["project_paths"] != sorted(safe_files)
            or context["requirements"] != expected_requirements
            or context["notebook"] != preview["memory"]):
        raise ValueError("原请求上下文与冻结源码、需求或记事本不一致")
    rebuilt = generation.compiler.make_proposal(frozen["files"], response, allowed_paths=allowed)
    generation._check_redaction_stability(frozen["files"], response, rebuilt, "")
    rebuilt, final = generation._with_drafts(rebuilt, frozen)
    generation._compile_snapshot(final)
    if any(generation._safe(rebuilt[key]) != original[key] for key in ("summary", "requirements", "edits")):
        raise ValueError("原模型响应重新校验后与已保存提案不同，拒绝替换提案")
    if rebuilt != generation._safe(rebuilt):
        raise ValueError("恢复提案包含敏感配置，不能绕过原脱敏边界")
    generated_job = workspace.store.get_job(read_json(directory / "result.json")["generation_job_id"])
    if generated_job["status"] != "succeeded" or generated_job["result"] != original:
        raise ValueError("已持久化的原模型任务与提案证据不一致")
    return before, frozen, rebuilt, final


def recover_one(workspace, output, directory, config, cases, evidence):
    """只恢复当前尚未应用的提案；已记录的恢复不二次应用。"""
    original = read_json(directory / "result.json")
    relative = Path("guard_recovery") / directory.parent.name / directory.name
    destination = output / relative
    protected = artifact_hashes(output, directory)
    previous_path = destination / "result.json"
    if previous_path.exists():
        previous = read_json(previous_path)
        # 后续正式迭代允许追加原账本；本案例、配置等原证据仍须一致。
        if ({name: value for name, value in previous.get("original_artifact_sha256", {}).items() if name != "ledger.jsonl"}
                != {name: value for name, value in protected.items() if name != "ledger.jsonl"}):
            raise ValueError("原始证据在恢复后发生变化")
        if previous.get("result_revision_id"):
            saved_after = read_json(destination / "after.json")
            if workspace.get_revision(previous["result_revision_id"]) != saved_after:
                raise ValueError("已恢复版本与after证据不一致")
        print(f"[recover {directory.parent.name}] 已有恢复记录，不再次应用", flush=True)
        return previous
    result = {"id": original["id"], "model": MODEL, "passed": False,
              "status": "recovery_preparing", "started_at": now(),
              "original_status": original["status"], "original_result_unchanged": True,
              "model_requests": 0, "new_cost_cny": "0", "automatic_retry": False,
              "original_artifact_sha256": protected}
    jobs = []
    try:
        if original["status"] != "execution_protection_rejected":
            raise ValueError("只能恢复执行防护拒绝的原始结果")
        contract, case, iteration = verify_contract(output, directory, config, cases)
        before, frozen, proposal, final = verify_proposal(workspace, directory, contract, case, iteration)
        result.update(case_sha256=case_hash(case), checks_sha256=case_hash(contract["checks"]),
                      source_revision_id=before["revision_id"], proposal_sha256=case_hash(proposal),
                      before_source_sha256={name: sha(text) for name, text in frozen["base_files"].items()},
                      proposed_source_sha256={name: sha(text) for name, text in final.items()})
        evidence.write(relative / "verification.json", result)
        try:
            audited = audit_sources(final, contract["checks"])
        except (ValueError, SyntaxError) as exc:
            result.update(status="execution_protection_rejected", details=str(exc))
            return result
        evidence.write(relative / "audit.json", audited)
        if (destination / "apply_submitted.json").exists():
            raise ValueError("已有本地应用提交记录；不自动重新应用，请检查该任务终态")
        with workspace.lock:
            generation._check_frozen(workspace, frozen)
            identifier = workspace._register_preview("generation_proposal", frozen=frozen, proposal=proposal,
                audit={"summary": proposal["summary"], "requirements": proposal["requirements"],
                       "model": MODEL, "mode": "ai"})
            # 先落本地提交意图；若进程在apply返回前中断，下一次也不会重复提交。
            evidence.write(relative / "apply_submitted.json", {"state": "before_apply", "source_revision_id": before["revision_id"], "time": now()})
            job_id = generation.apply_generation(workspace, identifier, before["revision_id"])
            evidence.write(relative / "apply_submitted.json", {"state": "submitted", "job_id": job_id, "time": now()})
        applied = must_finish(workspace, job_id, original["id"] + " local recovery apply")
        jobs.append(applied)
        after = workspace.get_revision(applied["result"]["revision_id"])
        files = source_files(after)
        if files != final:
            raise ValueError("实际应用的源码与原提案不一致")
        result["result_revision_id"] = after["revision_id"]
        evidence.write(relative / "after.json", after)
        evidence.sources(relative / "source_after", files)
        journal = workspace.project_journal(before["project_id"])
        notebook = generation.notebook(workspace, after["revision_id"])
        checked = run_checks(files, contract["checks"])
        evidence.write(relative / "journal.json", journal)
        evidence.write(relative / "notebook.json", notebook)
        evidence.write(relative / "business_checks.json", checked)
        result.update(status="business_passed" if checked["passed"] else "business_failed",
            failure_kind=checked.get("failure_kind", ""), business_checks=checked,
            compiled=checked.get("audit", {}).get("compiled", False),
            old_revision_preserved=workspace.get_revision(before["revision_id"]) == before,
            journal_recorded=any(event["kind"] == "generation" and event["revision_id"] == after["revision_id"] for event in journal["events"]),
            notebook_present=bool(notebook["memory"]),
            notebook_matches_saved=notebook["memory"] == after["program"]["generation_memory"],
            changed_paths=applied["result"]["changed_paths"], created_paths=applied["result"].get("created_paths", []))
        result["passed"] = all((checked["passed"], result["old_revision_preserved"], result["journal_recorded"], result["notebook_present"]))
        return result
    except Exception as exc:
        result.update(status="recovery_failed", error_type=type(exc).__name__, details=str(exc))
        return result
    finally:
        result["original_artifacts_unchanged"] = artifact_hashes(output, directory) == protected
        result["passed"] = result["passed"] and result["original_artifacts_unchanged"]
        result["finished_at"] = now()
        evidence.write(relative / "jobs.json", jobs)
        evidence.write(relative / "result.json", result)
        print(f"[recover {original['id']}] {result['status']}；新增模型请求0；原证据未改={result['original_artifacts_unchanged']}", flush=True)


def recover(output, cases=None):
    """复用原工作台和进程锁，分开保存恢复结果；cases仅供离线临时夹具验证。"""
    output = output.resolve()
    if not (output / "workbench").is_dir() or not (output / "ledger.jsonl").is_file():
        raise ValueError("需要已有正式实测目录；不能新建独立工作台/账本")
    with run_lock(output), deny_external_calls() as attempts:
        config = read_json(output / "run_config.json")
        if config.get("models") != [MODEL]:
            raise ValueError("只允许恢复原GPT-6.2 Sol实测")
        cases = {case["id"]: case for case in (load_cases() if cases is None else cases)}
        evidence = Evidence(output)
        ledger_before = (output / "ledger.jsonl").read_bytes()
        workspace = Workbench(output / "workbench")
        results = []
        summary = {"mode": "offline_guard_recovery", "started_at": now(), "passed": False,
                   "network_calls": 0, "new_model_requests": 0,
                   "execution_boundary": "AST审计与受限子进程防护，不是操作系统沙箱"}
        try:
            for path in sorted((output / "cases").glob("*/" + MODEL + "/result.json")):
                if read_json(path).get("status") == "execution_protection_rejected":
                    results.append(recover_one(workspace, output, path.parent, config, cases, evidence))
            unchanged = (output / "ledger.jsonl").read_bytes() == ledger_before
            summary.update(results=results, ledger_bytes_unchanged=unchanged,
                           ledger_sha256=hashlib.sha256(ledger_before).hexdigest(),
                           blocked_external_attempts=attempts,
                           passed=bool(results) and all(item["passed"] for item in results) and unchanged and not attempts,
                           finished_at=now())
            return summary
        finally:
            workspace.close()
            evidence.write("guard_recovery/summary.json", summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--recover", required=True, action="store_true", help="仅本地应用已保存且重新通过审计的提案")
    args = parser.parse_args()
    try:
        result = recover(args.output)
        print(json.dumps({key: result[key] for key in ("mode", "passed", "network_calls", "ledger_bytes_unchanged")}, ensure_ascii=False))
        return 0 if result["passed"] else 1
    except Exception as exc:
        print(f"停止：{type(exc).__name__}；{str(exc) if isinstance(exc, ValueError) else '本地证据或工作台状态异常；不重发请求'}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
