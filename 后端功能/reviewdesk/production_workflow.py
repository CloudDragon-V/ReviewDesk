"""Production review metadata without running the reviewed code or external tools."""

from copy import deepcopy
import hashlib
import math
import re

from .analysis import MAX_FILES
from .git_review import LocalGit, changed_lines, impact_scope
from .production_store import ProductionStore, bounded_json


def _object(payload: object, allowed: set[str], *, maximum: int = 65536) -> dict:
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise ValueError("请求字段无效或包含不支持的字段。")
    bounded_json(payload, maximum)
    return deepcopy(payload)


def _text(value: object, label: str, maximum: int, *, required: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise ValueError(f"{label}必须是长度不超过 {maximum} 的文本。")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{label}不能为空。")
    return value


def _commit(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        raise ValueError("提交标识必须是完整的小写 Git SHA，不能使用可移动分支名。")
    return value


class ProductionWorkflow:
    """Mixin using Workbench's existing knowledge, queue, and report stores."""

    def _production_store(self) -> ProductionStore:
        with self.lock:
            if not hasattr(self, "_production"):
                self._production = ProductionStore(self.directory / "production.db")
            return self._production

    def create_specification(self, project_id: str, payload: dict) -> dict:
        """Register an immutable requirement/contract snapshot in one project."""
        from .quality_dimensions import normalize_specification
        payload = _object(payload, {"text", "title", "source", "version", "confirmed_by"})
        with self.lock:
            self.knowledge.get_project(project_id)
            spec = normalize_specification(payload)
            if not spec:
                raise ValueError("需求内容不能为空。")
            return self._production_store().save("specification", project_id, spec, identifier=spec["id"])

    def get_specification(self, project_id: str, specification_id: str) -> dict:
        """Reject a specification reference from another project."""
        self.knowledge.get_project(project_id)
        return self._production_store().get("specification", specification_id, project_id=project_id)

    def list_specifications(self, project_id: str) -> list[dict]:
        """List up to 200 recent immutable specifications for this project."""
        self.knowledge.get_project(project_id)
        return self._production_store().list("specification", project_id=project_id)

    def import_git(self, request: dict) -> str:
        """Fix references before queuing; import merge-base and head as existing revisions."""
        request = _object(request, {"name", "repo_path", "base_ref", "head_ref", "project_id"})
        name = _text(request.get("name", ""), "项目名称", 200, required=True)
        project_id = request.get("project_id")
        if project_id is not None:
            self.knowledge.snapshot_project(project_id)
        repository = LocalGit(request.get("repo_path"))
        base_commit = repository.commit(request.get("base_ref"))
        head_commit = repository.commit(request.get("head_ref"))
        merge_bases = repository.run("merge-base", "--all", base_commit, head_commit).decode("ascii").splitlines()
        if len(merge_bases) != 1:
            raise ValueError("基础与目标提交没有唯一共同祖先；当前不支持无关历史或多重合并基础。")
        merge_base = _commit(merge_bases[0])
        workspace = repository.workspace()

        def generate(job_id: str) -> dict:
            # Re-read neither branch nor HEAD here: moving refs cannot change this job.
            before, base_limits, raw_before = repository.sources(merge_base)
            after, target_limits, raw_after = repository.sources(head_commit)
            changes, diff_limits = changed_lines(before, after)
            base_result = self._index(job_id, name, before, "python", base_limits,
                                      project_id=project_id, new_project=project_id is None)
            target_result = self._index(job_id, name, after, "python", target_limits,
                                        project_id=base_result["project_id"])
            base_revision = self.knowledge.get_revision(base_result["revision_id"])
            target_revision = self.knowledge.get_revision(target_result["revision_id"])
            impact = impact_scope(base_revision, target_revision, changes)
            limits = list(dict.fromkeys(base_limits + target_limits + diff_limits + impact["limitations"]))
            if workspace["dirty"]:
                limits.append("工作区存在未提交变更；此次导入完全使用已固定的提交对象，不包含这些变更。")
            data = {"repo_path": str(repository.path), "base_ref": request["base_ref"], "head_ref": request["head_ref"],
                    "base_commit": base_commit, "head_commit": head_commit, "merge_base_commit": merge_base,
                    "comparison_base_commit": merge_base, "base_revision_id": base_result["revision_id"],
                    "target_revision_id": target_result["revision_id"], "workspace": workspace,
                    "changes": changes, "impact": impact, "limitations": limits,
                    "original_source_hashes": {"base": raw_before, "target": raw_after},
                    "source_hashes": {source["path"]: source["sha256"] for source in target_revision["sources"]}}
            scope = self._production_store().save("git_scope", target_result["project_id"], data,
                                                  revision_id=target_result["revision_id"])
            return {**scope, "git_scope_id": scope["id"]}

        with self.lock:
            if project_id is not None:
                self.knowledge.snapshot_project(project_id)
            return self.submit("git_import", generate)

    def get_git_scope(self, identifier: str) -> dict:
        """Read a fixed, locally created scope and verify its revision owner still exists."""
        scope = self._production_store().get("git_scope", identifier)
        revision = self.knowledge.get_revision(scope["target_revision_id"])
        if revision["project_id"] != scope["project_id"]:
            raise ValueError("Git 范围与项目版本不一致。")
        return {**scope, "git_scope_id": scope["id"]}

    def list_git_scopes(self, project_id: str) -> list[dict]:
        """List recent fixed scopes; every entry declares its exact target revision."""
        self.knowledge.get_project(project_id)
        return [{**scope, "git_scope_id": scope["id"]}
                for scope in self._production_store().list("git_scope", project_id=project_id)]

    def import_evidence(self, revision_id: str, payload: dict) -> dict:
        """Import an external result, retaining failures and version mismatches as such."""
        payload = _object(payload, {"kind", "status", "source_hashes", "commit", "environment", "command",
                                    "summary", "metrics", "exit_code", "git_scope_id"}, maximum=262144)
        with self.lock:
            revision = self.knowledge.get_revision(revision_id)
            kind, status = payload.get("kind"), payload.get("status")
            if kind not in {"test", "benchmark", "profile"} or status not in {"not_run", "passed", "failed"}:
                raise ValueError("外部证据类型或执行状态无效。")
            hashes = payload.get("source_hashes")
            if not isinstance(hashes, dict) or not 1 <= len(hashes) <= MAX_FILES:
                raise ValueError(f"外部证据必须提供最多 {MAX_FILES} 个源文件 SHA-256。")
            expected = {source["path"]: source["sha256"] for source in revision["sources"]}
            if set(hashes) - set(expected):
                raise ValueError("外部证据引用了当前版本不存在的文件。")
            if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes.values()):
                raise ValueError("源文件哈希必须是完整的小写 SHA-256。")
            mismatches = []
            if set(hashes) != set(expected):
                mismatches.append("源文件哈希没有覆盖当前版本的全部已导入文件。")
            if any(expected[path] != digest for path, digest in hashes.items()):
                mismatches.append("一个或多个源文件 SHA-256 与当前快照不匹配。")
            commit = _commit(payload.get("commit"))
            scopes = self._production_store().list("git_scope", revision_id=revision_id)
            scope_id = payload.get("git_scope_id")
            if scope_id is not None:
                scope = self.get_git_scope(scope_id)
                if scope["target_revision_id"] != revision_id or scope["project_id"] != revision["project_id"]:
                    raise ValueError("外部证据的 Git 范围不属于当前源码版本。")
                scopes = [scope]
            if scopes and not any(scope["head_commit"] == commit for scope in scopes):
                mismatches.append("提交标识缺失或不匹配该源码版本的已登记 Git 目标提交。")
            elif commit is not None and not scopes:
                mismatches.append("该提交未登记为此版本的 Git 目标提交，不能核对提交来源。")
            environment = payload.get("environment", {})
            if not isinstance(environment, dict) or len(environment) > 30:
                raise ValueError("运行环境必须为最多 30 项的 JSON 对象。")
            bounded_json(environment, 16384)
            if status != "not_run" and not environment:
                raise ValueError("已执行的结果需要填写运行环境。")
            command = _text(payload.get("command", ""), "执行命令说明", 4000)
            summary = _text(payload.get("summary", ""), "结果摘要", 8000)
            exit_code = payload.get("exit_code")
            if exit_code is not None and (type(exit_code) is not int or not -2147483648 <= exit_code <= 2147483647):
                raise ValueError("退出状态必须是整数或 null。")
            metrics = payload.get("metrics", {})
            if not isinstance(metrics, dict):
                raise ValueError("测量指标必须是 JSON 对象。")
            bounded_json(metrics, 65536)
            if status == "not_run" and (exit_code is not None or metrics):
                raise ValueError("未执行记录不能包含退出状态或实测指标。")
            if status == "passed" and exit_code != 0:
                raise ValueError("通过记录需要明确的退出状态 0。")
            if kind == "benchmark" and status == "passed":
                values = metrics.get("values")
                if (not isinstance(values, list) or not 1 <= len(values) <= 1000
                        or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values)):
                    raise ValueError("测量 values 需包含 1～1000 个非负有限数值。")
                metrics.setdefault("repeats", len(values))
                if type(metrics["repeats"]) is not int or metrics["repeats"] != len(values):
                    raise ValueError("repeats 与实际样本数不一致。")
                _text(metrics.get("unit"), "测量单位", 100, required=True)
                _text(metrics.get("workload"), "测量负载或数据规模", 2000, required=True)
            data = {"kind": kind, "status": status, "source_hashes": hashes, "commit": commit,
                    "environment": environment, "command": command, "summary": summary, "metrics": metrics,
                    "exit_code": exit_code, "git_scope_id": scope_id, "match_status": "mismatched" if mismatches else "matched",
                    "mismatches": mismatches, "externally_reported": True,
                    "limitations": []}
            return self._production_store().save("evidence", revision["project_id"], data, revision_id=revision_id)

    def list_evidence(self, revision_id: str) -> list[dict]:
        """Include failed, not-run and mismatched evidence instead of counting it as passed."""
        self.knowledge.require_revision(revision_id)
        return self._production_store().list("evidence", revision_id=revision_id)

    def verify_finding(self, review_id: str, index: int, payload: dict) -> dict:
        """Record a human judgment; triage acceptance never changes verification."""
        payload = _object(payload, {"verification_status", "method", "note", "evidence_ids", "fix_commit", "expected_event_id"})
        with self.lock:
            item = self.get_review(review_id)
            revision = self.knowledge.get_revision(item["revision_id"])
            if type(index) is not int or not 0 <= index < len(item["report"]["findings"]):
                raise ValueError("问题序号无效。")
            status, method = payload.get("verification_status"), payload.get("method")
            if status not in {"unverified", "supported", "refuted", "inconclusive"}:
                raise ValueError("核查状态无效。")
            if method not in {"human_review", "user_test", "user_benchmark"}:
                raise ValueError("核查方法无效。")
            note = _text(payload.get("note", ""), "核查说明", 4000, required=status != "unverified")
            evidence_ids = payload.get("evidence_ids", [])
            if (not isinstance(evidence_ids, list) or len(evidence_ids) > 20
                    or any(not isinstance(value, str) for value in evidence_ids)
                    or len(set(evidence_ids)) != len(evidence_ids)):
                raise ValueError("核查证据需要最多 20 个不重复的记录 ID。")
            evidence = [self._production_store().get("evidence", eid, project_id=revision["project_id"])
                        for eid in evidence_ids]
            fix_commit = _commit(payload.get("fix_commit"))
            if not fix_commit and any(e["revision_id"] != item["revision_id"] for e in evidence):
                raise ValueError("核查证据不属于原报告版本；如核实修复，请提供修复提交。")
            if method != "human_review":
                needed = "test" if method == "user_test" else "benchmark"
                if not evidence or any(e["kind"] != needed for e in evidence):
                    raise ValueError("核查方法需要对应类型的外部证据。")
            if status in {"supported", "refuted"} and any(e["match_status"] != "matched" or e["status"] == "not_run" for e in evidence):
                raise ValueError("版本不匹配或未执行的证据只能用于待核查/不确定判断。")
            if fix_commit:
                if (status != "supported" or method == "human_review" or not evidence
                        or any(e["commit"] != fix_commit or e["status"] != "passed" or e["match_status"] != "matched"
                               for e in evidence)):
                    raise ValueError("验证修复需要 supported、测试/基准方法，以及匹配修复提交的通过证据。")
                scopes = self._production_store().list("git_scope", project_id=revision["project_id"])
                source_scopes = [scope for scope in scopes if scope["target_revision_id"] == item["revision_id"]]
                if any(scope["head_commit"] == fix_commit for scope in source_scopes):
                    raise ValueError("修复提交不能与原报告所审提交相同。")
            snapshot_hash = hashlib.sha256(bounded_json(item["report"].get("source_hashes", {})).encode("utf-8")).hexdigest()
            record = {"verification_status": status, "method": method, "note": note,
                      "evidence_ids": evidence_ids, "fix_commit": fix_commit,
                      "snapshot_hash": snapshot_hash, "revision_id": item["revision_id"],
                      "fix_verified": bool(fix_commit), "externally_reported": bool(evidence)}
            return self._review_store().update_verification(review_id, index, record,
                                                             expected_event_id=payload.get("expected_event_id"))

    def list_verification_events(self, review_id: str) -> list[dict]:
        """Return append-only human judgments for one report."""
        return self._review_store().list_verification_events(review_id)

    def compare_reviews(self, base_review_id: str, target_review_id: str) -> dict:
        """Group report findings into added, retained, absent, and recorded fixes."""
        before, after = self.get_review(base_review_id), self.get_review(target_review_id)
        base_revision = self.knowledge.get_revision(before["revision_id"])
        target_revision = self.knowledge.get_revision(after["revision_id"])
        if base_revision["project_id"] != target_revision["project_id"]:
            raise ValueError("只能比较同一项目的审查报告。")

        def key(finding: dict) -> tuple:
            return (finding.get("path"), finding.get("rule_id"), finding.get("category"),
                    finding.get("title"), finding.get("evidence"))

        available: dict[tuple, list[int]] = {}
        for index, finding in enumerate(after["report"]["findings"]):
            available.setdefault(key(finding), []).append(index)
        still, absent, fixes, matched = [], [], [], set()
        scopes = self._production_store().list("git_scope", revision_id=after["revision_id"])
        selected_scope = after["report"].get("git_scope") or {}
        if selected_scope.get("id"):
            scopes = [scope for scope in scopes if scope["id"] == selected_scope["id"]]
        target_commits = {scope["head_commit"] for scope in scopes}
        if len(target_commits) > 1:
            # Same Python snapshot can belong to several Git commits. Without a
            # report-bound scope, selecting one would fabricate a fix linkage.
            target_commits = set()
        for index, finding in enumerate(before["report"]["findings"]):
            candidates = available.get(key(finding), [])
            if candidates:
                target_index = candidates.pop(0)
                matched.add(target_index)
                still.append({"base_index": index, "target_index": target_index,
                              "finding": after["report"]["findings"][target_index]})
                continue
            event = finding.get("verification_record") or {}
            entry = {"index": index, "finding": finding}
            if event.get("fix_verified") and event.get("fix_commit") in target_commits:
                fixes.append({**entry, "verification_event": event})
            else:
                absent.append(entry)
        return {"project_id": base_revision["project_id"], "base_review_id": base_review_id,
                "target_review_id": target_review_id,
                "new": [{"index": index, "finding": finding} for index, finding in enumerate(after["report"]["findings"])
                        if index not in matched], "still_present": still, "not_rechecked": absent, "verified_fixes": fixes,
                "limitations": []}

    def delete_production_project(self, project_id: str) -> None:
        """Called under Workbench deletion lock; source directories remain untouched."""
        self._production_store().delete_project(project_id)
