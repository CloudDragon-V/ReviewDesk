"""在实际B04结果上连续追加三轮需求；共享原账本，--live显式门禁，失败即停。"""

import argparse
from decimal import Decimal
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

from run_generation_business_live import (
    ROOT, Evidence, Ledger, Workbench, CredentialStore, case_hash, now,
    perform_case, run_lock,
)
from run_generation_business_checks import run_checks


MODEL = "gpt-6.2-sol"
DEFINITIONS = ROOT / "其它/tests/generation_business_iterations.py"


def load_builders():
    """只加载预先冻结的需求构造器；源码输入必须来自上轮实际已应用版本。"""
    tests = str(DEFINITIONS.parent)
    if tests not in sys.path:
        sys.path.insert(0, tests)
    spec = importlib.util.spec_from_file_location("generation_business_iterations", DEFINITIONS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if len(module.BUILDERS) != 3:
        raise ValueError("连续迭代定义必须恰好包含I01、I02、I03三轮")
    return module.BUILDERS


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def verified_revision(workspace, directory, result, project_id=None):
    """交叉检查已保存结果、after证据与同一工作台数据库，拒绝注入其他项目源码。"""
    if result.get("passed") is not True or not result.get("result_revision_id"):
        raise ValueError("依赖轮次没有通过业务验收，不允许继续追加需求")
    after = read_json(directory / "after.json")
    if after["revision_id"] != result["result_revision_id"]:
        raise ValueError("after证据与结果版本ID不一致")
    stored = workspace.get_revision(result["result_revision_id"])
    if stored != after:
        raise ValueError("after证据与持久化版本不一致")
    if project_id is not None and stored["project_id"] != project_id:
        raise ValueError("迭代轮次跨越了不同项目")
    return stored, {source["path"]: source["content"] for source in stored["sources"]}


def recovered_result(output, directory, original, frozen):
    """仅采纳独立本地恢复结果；原请求与原失败保留，不能据此重发模型请求。"""
    recovery = output / "guard_recovery" / directory.parent.name / MODEL
    result_path = recovery / "result.json"
    if original.get("status") != "execution_protection_rejected" or not result_path.exists():
        return original, directory
    result = read_json(result_path)
    if result.get("passed") is not True:
        return original, directory
    if (result.get("model_requests") != 0 or result.get("original_artifacts_unchanged") is not True
            or result.get("checks_sha256") != frozen["checks_sha256"]
            or result.get("case_sha256") != frozen["case_sha256"]
            or result.get("source_revision_id") != frozen["source_revision_id"]):
        raise ValueError("本地恢复结果与原迭代输入不一致")
    # 后续合法请求可以追加同一本账本；这里只复核原场景文件，不要求账本永远不再追加。
    prefix = directory.relative_to(output).as_posix() + "/"
    originals = result.get("original_artifact_sha256", {})
    if not originals or any(hashlib.sha256((output / name).read_bytes()).hexdigest() != fingerprint
                            for name, fingerprint in originals.items() if name.startswith(prefix)):
        raise ValueError("本地恢复后原迭代证据发生变化")
    return result, recovery


def run_iterations(output, builders=None):
    """沿同项目revision串行运行；builders参数仅便于离线夹具验证，CLI固定冻结定义。"""
    output = output.resolve()
    if not output.is_dir() or not (output / "run_config.json").is_file():
        raise ValueError("需要已存在的正式业务实测输出目录，不能新开工作台或账本")
    builders = tuple(builders) if builders is not None else load_builders()
    if len(builders) != 3:
        raise ValueError("必须提供三轮冻结构造器")
    with run_lock(output):
        evidence = Evidence(output)
        config = read_json(output / "run_config.json")
        if config.get("models") != [MODEL]:
            raise ValueError("本轮仅允许沿用GPT-6.2 Sol正式结果")
        limit = Decimal(config["limit_cny"])
        if not limit.is_finite() or not 0 < limit <= 10:
            raise ValueError("原账本总额度必须大于0且不超过10元")
        if not (output / "ledger.jsonl").is_file() or not (output / "workbench").is_dir():
            raise ValueError("缺少原账本或持久化工作台，禁止创建新的独立额度")
        baseline_dir = output / "cases/B04" / MODEL
        baseline = read_json(baseline_dir / "result.json")
        if baseline.get("passed") is not True:
            raise ValueError("B04未通过业务验收；本次不发起迭代请求")
        ledger = Ledger(evidence, limit)
        if "B04/" + MODEL not in ledger.latest():
            raise ValueError("原账本没有B04请求记录，无法确认同一实测链")
        frozen = {"model": MODEL, "base_case_id": "B04",
                  "base_revision_id": baseline["result_revision_id"],
                  "definitions_sha256": hashlib.sha256(DEFINITIONS.read_bytes()).hexdigest(),
                  "base_case_hash": config.get("case_hashes", {}).get("B04"),
                  "limit_cny": str(limit), "schema": "generation-business-iterations-1"}
        frozen_path = output / "iterations_config.json"
        if frozen_path.exists():
            if read_json(frozen_path) != frozen:
                raise ValueError("迭代定义或基础版本发生变化；停止，不重试既有付费请求")
        else:
            evidence.write("iterations_config.json", frozen)
        workspace = Workbench(output / "workbench")
        results, stopped_reason = [], None
        summary = {"mode": "live_iterations", "model": MODEL, "base_case_id": "B04",
                   "base_revision_id": baseline["result_revision_id"], "started_at": now(),
                   "complete": False, "passed": False, "automatic_retry": False}
        try:
            revision, files = verified_revision(workspace, baseline_dir, baseline)
            project_id = revision["project_id"]
            summary["project_id"] = project_id
            for number, builder in enumerate(builders, 1):
                identifier = f"I{number:02}"
                key = identifier + "/" + MODEL
                relative = Path("cases") / identifier / MODEL
                case = builder(dict(files))
                if case.get("id") != identifier or set(case["files"]) != set(files):
                    raise ValueError("构造器必须在原文件集合上追加需求，新模块应由模型生成")
                if "reference_files" in case:
                    raise ValueError("连续实测构造器不得携带参考实现")
                case["base_revision_id"] = revision["revision_id"]
                constructed = {"case": case, "case_sha256": case_hash(case),
                               "checks_sha256": digest(case["checks"]),
                               "source_revision_id": revision["revision_id"],
                               "project_id": project_id, "previous_sources_sha256": digest(files),
                               "checks_count": len(case["checks"])}
                input_path = output / relative / "iteration_input.json"
                if input_path.exists():
                    if read_json(input_path) != constructed:
                        raise ValueError(f"{identifier}冻结输入或断言发生变化；不重复付费")
                else:
                    # 保存完整构造需求及断言hash，早于任何预留/模型请求。
                    evidence.write(relative / "iteration_input.json", constructed)
                previous = ledger.latest().get(key)
                result_directory = output / relative
                if previous:
                    result_path = output / relative / "result.json"
                    if not result_path.exists():
                        result = {"id": identifier, "model": MODEL, "passed": False,
                                  "status": "previous_request_not_retried",
                                  "details": "已有预留或提交记录但无完整结果；停止，不自动重发"}
                    else:
                        result = read_json(result_path)
                        result, result_directory = recovered_result(output, output / relative, result, constructed)
                    print(f"[{key}] 已有账本记录，只读取结果，不重复付费", flush=True)
                else:
                    if ledger.committed() >= limit:
                        stopped_reason = "shared_budget_exhausted"
                        break
                    if not workspace.openai_session_key:
                        # 延后读取：全部轮次已有结果时不读取系统凭据。
                        secret = CredentialStore("ReviewDesk/OpenAI").get_key()
                        if not secret:
                            raise ValueError("系统凭据没有GPT密钥；未发送新请求")
                        evidence.secrets.append(secret)
                        workspace.set_key(secret, False, "openai")
                        secret = ""
                    result = perform_case(workspace, case, MODEL, evidence, ledger)
                results.append(result)
                if result.get("passed") is not True:
                    stopped_reason = f"{identifier}:{result.get('status', 'failed')}"
                    print(f"[{key}] 未通过，停止依赖它的后续迭代", flush=True)
                    break
                revision, files = verified_revision(workspace, result_directory, result, project_id)
                summary.update(results=results, committed_estimate_cny=str(ledger.committed()))
                evidence.write("iterations_summary.json", summary)
            summary.update(complete=len(results) == 3 and stopped_reason is None,
                           passed=len(results) == 3 and stopped_reason is None and ledger.committed() <= limit,
                           stopped_reason=stopped_reason, results=results,
                           shared_budget_limit_cny=str(limit), committed_estimate_cny=str(ledger.committed()),
                           total_requests_in_shared_ledger=len(ledger.latest()), finished_at=now())
            return summary
        except Exception as exc:
            summary.update(results=results, stopped_reason="iteration_setup_or_evidence_error",
                           error_type=type(exc).__name__, details=str(exc), finished_at=now(),
                           committed_estimate_cny=str(ledger.committed()), shared_budget_limit_cny=str(limit))
            return summary
        finally:
            evidence.write("iterations_summary.json", summary)
            workspace.close()
            workspace.session_key = workspace.openai_session_key = ""


def replay_iterations(output):
    """只使用已保存case_contract与after重跑；不打开Workbench、不读取凭据或调用API。"""
    output = output.resolve()
    evidence = Evidence(output)
    results = []
    for number in range(1, 4):
        identifier = f"I{number:02}"
        directory = output / "cases" / identifier / MODEL
        if not (directory / "case_contract.json").is_file():
            results.append({"id": identifier, "status": "not_available", "passed": False,
                            "details": "该轮没有已应用源码与固定断言，不运行，也不发请求"})
            continue
        contract = read_json(directory / "case_contract.json")
        frozen = read_json(directory / "iteration_input.json")
        if (contract["checks"] != frozen["case"]["checks"]
                or digest(contract["checks"]) != frozen["checks_sha256"]
                or case_hash(frozen["case"]) != frozen["case_sha256"]):
            raise ValueError(f"{identifier}保存的断言或构造输入指纹不一致")
        original = read_json(directory / "result.json")
        _, after_directory = recovered_result(output, directory, original, frozen)
        if not (after_directory / "after.json").is_file():
            results.append({"id": identifier, "status": "not_available", "passed": False,
                            "details": "没有已应用源码，不重发请求"})
            continue
        after = read_json(after_directory / "after.json")
        files = {source["path"]: source["content"] for source in after["sources"]}
        checked = run_checks(files, contract["checks"])
        result = {"id": identifier, "status": "replayed", "passed": checked["passed"],
                  "checks": checked, "revision_id": after["revision_id"]}
        results.append(result)
        print(f"[replay {identifier}] business_pass={checked['passed']}", flush=True)
    summary = {"mode": "offline_iterations_replay", "network_calls": 0, "results": results,
               "passed": all(result["passed"] for result in results), "finished_at": now()}
    evidence.write("iterations_replay.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="原正式实测输出目录；复用其工作台、进程锁和10元总账本")
    gate = parser.add_mutually_exclusive_group(required=True)
    gate.add_argument("--live", action="store_true")
    gate.add_argument("--replay", type=Path, metavar="OUTPUT")
    arguments = parser.parse_args()
    try:
        if arguments.replay:
            result = replay_iterations(arguments.replay)
        else:
            if not arguments.output:
                raise ValueError("--live需要--output指向原正式实测目录")
            result = run_iterations(arguments.output)
        print(json.dumps({"mode": result["mode"], "passed": result["passed"],
                          "stopped_reason": result.get("stopped_reason")}, ensure_ascii=False), flush=True)
        return 0 if result["passed"] else 1
    except Exception as exc:
        print(f"停止：{type(exc).__name__}；{str(exc) if isinstance(exc, ValueError) else '请核对本地证据，不自动重发'}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
