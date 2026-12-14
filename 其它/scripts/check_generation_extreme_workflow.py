"""生成事务极端组合：独立临时工作台，模拟模型/资源故障，零真实API；不修产品。"""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import patch
from generation_extreme_limits import bounded_run

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "后端功能"))
from reviewdesk import generation_workflow as generation
from reviewdesk import editor_workflow as editor
from reviewdesk import knowledge
from reviewdesk import source_write_guard
from reviewdesk.models import Usage
from reviewdesk.storage import CredentialStore
from reviewdesk.workbench import Workbench


PROBES = {}


def probe(identifier, title, operation, expected):
    """每个编号是一个独立组合场景，保留明确操作和期待，不把内部循环充作案例。"""
    def register(function):
        PROBES[identifier] = {"id": identifier, "title": title, "operation": operation,
                             "expected": expected, "function": function}
        return function
    return register


def json_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")


class Harness:
    """真实数据库/文件/异步任务；只在模型响应和选定资源故障点替换调用。"""
    def __init__(self, root, evidence, files=None):
        self.root, self.evidence = root, evidence
        self.folder = root / "project"
        self.folder.mkdir()
        files = files or {"a.py": "## 将A改为2 ##\nA = 1\n", "b.py": "B = 1\n",
                          "c.py": "C = 1\n", "pkg/keep.py": "FLAG = 1\n"}
        for name, content in files.items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        self.workspace = Workbench(root / "data")
        self.workspace.openai_session_key = "offline-fixture-not-a-real-credential"
        self.extra_workspaces = []
        self.jobs, self.observations, self.assertions = [], [], []
        imported = self.wait(self.workspace.import_folder("极端事务合成项目", str(self.folder)))
        self.revision = imported["result"]
        self.before = self.workspace.get_revision(self.revision["revision_id"])
        self.files = {source["path"]: source["content"] for source in self.before["sources"]}
        self.baseline = self.disk()
        json_write(evidence / "before_sources.json", self.baseline)
        json_write(evidence / "before_revision.json", self.before)
        self.mock_calls = 0

    def check(self, condition, expected, actual=None):
        self.assertions.append({"expected": expected, "passed": bool(condition), "actual": actual})
        if not condition:
            raise AssertionError(expected + (": " + repr(actual) if actual is not None else ""))

    def wait(self, job_id, workspace=None, expected="succeeded"):
        workspace = workspace or self.workspace
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = workspace.store.get_job(job_id)
            if job["status"] not in {"queued", "running"}:
                self.jobs.append(job)
                if expected is not None:
                    self.check(job["status"] == expected, "任务应" + expected, {"status": job["status"], "error": job.get("error")})
                return job
            time.sleep(.005)
        raise TimeoutError("产品异步任务5秒内未终结")

    def disk(self):
        return {path.relative_to(self.folder).as_posix(): {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes_base64": base64.b64encode(path.read_bytes()).decode("ascii")}
            for path in sorted(self.folder.rglob("*")) if path.is_file()}

    def latest(self):
        return self.workspace.knowledge.get_project(self.revision["project_id"])["latest_revision_id"]

    def revisions(self):
        return self.workspace.knowledge.list_revisions(self.revision["project_id"])

    def unchanged(self):
        self.check(self.disk() == self.baseline, "磁盘字节应完整回到原状态")
        self.check(self.latest() == self.revision["revision_id"], "数据库不得发布部分版本")
        self.check(self.workspace.get_revision(self.revision["revision_id"]) == self.before, "旧版本应保持不可变")

    def preview(self, workspace=None, drafts=None, budget=24000):
        return generation.preview_generation(workspace or self.workspace, revision_id=self.revision["revision_id"],
            active_path=next(iter(self.files)), drafts=drafts or [], mode="ai", model="gpt-6.2-sol", budget=budget)

    def response(self, final=None, additions=None):
        if final is None:
            final = dict(self.files)
            for name in ("a.py", "b.py", "c.py"):
                if name in final:
                    final[name] = final[name].replace("## 将A改为2 ##\n", "").replace("= 1", "= 2")
        final = {**final, **(additions or {})}
        return {"summary": "离线可控模型响应，非真实API", "edits": [
            {"path": name, "old": self.files.get(name, ""), "new": content,
             "action": "replace" if name in self.files else "create", "reason": "极端事务场景夹具"}
            for name, content in final.items() if name not in self.files or content != self.files[name]]}

    def complete(self, response, action=None):
        def complete(*args, **kwargs):
            self.mock_calls += 1
            if action:
                action()
            return response, Usage(model="gpt-6.2-sol", provider="openai", actual=False,
                                   note="离线模拟，无真实token或费用", estimated_cost_cny="0")
        return complete

    def generate(self, response=None, workspace=None, drafts=None):
        workspace = workspace or self.workspace
        preview = self.preview(workspace, drafts)
        response = response or self.response()
        json_write(self.evidence / "mock_model_response.json", response)
        with patch.object(generation.OpenAIClient, "complete", self.complete(response)):
            job = self.wait(generation.start_generation(workspace, preview["preview_id"]), workspace)
        json_write(self.evidence / "proposal.json", job["result"])
        return job["result"]

    def apply(self, proposal, expected="succeeded", workspace=None):
        workspace = workspace or self.workspace
        return self.wait(generation.apply_generation(workspace, proposal["proposal_id"], self.revision["revision_id"]), workspace, expected)

    def blocked_apply(self, proposal):
        try:
            result = self.apply(proposal, expected=None)
        except ValueError as exc:
            self.observations.append({"synchronous_rejection": str(exc)})
            return
        self.check(result["status"] == "failed", "外部变更后应用必须失败", result)

    def close(self):
        for workspace in self.extra_workspaces:
            workspace.close()
        self.workspace.close()

    def export(self):
        json_write(self.evidence / "after_sources.json", self.disk())
        json_write(self.evidence / "jobs.json", self.jobs)
        json_write(self.evidence / "revisions.json", self.revisions())
        json_write(self.evidence / "latest_revision.json", self.workspace.get_revision(self.latest()))


def concurrent_apply(h, proposals, workspaces=None):
    barrier = threading.Barrier(len(proposals))
    workspaces = workspaces or [h.workspace] * len(proposals)
    def attempt(pair):
        workspace, proposal = pair
        barrier.wait(timeout=2)
        try:
            return {"job": generation.apply_generation(workspace, proposal["proposal_id"], h.revision["revision_id"]), "workspace": workspace}
        except ValueError as exc:
            return {"rejected": str(exc)}
    with ThreadPoolExecutor(max_workers=len(proposals)) as executor:
        return list(executor.map(attempt, zip(workspaces, proposals)))


@probe("EWF001", "十二线程重复应用同一提案", "同一缓存提案同时从12个调用线程应用。", "只能提交/成功一次，产生一个新版本。")
def p001(h):
    proposal = h.generate()
    results = concurrent_apply(h, [proposal] * 12)
    h.observations.extend([{k: v for k, v in item.items() if k != "workspace"} for item in results])
    submitted = [item for item in results if "job" in item]
    h.check(len(submitted) == 1, "相同提案应只被消耗一次", len(submitted))
    h.wait(submitted[0]["job"])
    h.check(len(h.revisions()) == 2, "只应产生一个新版本", len(h.revisions()))


@probe("EWF002", "两份不同提案同基线排队竞争", "生成两个提案，阻塞工作线程后同时提交，再释放队列。", "第一份提交后第二份过期，不重复发布版本。")
def p002(h):
    proposals = [h.generate(), h.generate()]
    gate = threading.Event()
    blocker = h.workspace.executor.submit(lambda: gate.wait(2))
    try:
        calls = concurrent_apply(h, proposals)
    finally:
        gate.set()
    statuses = [h.wait(item["job"], expected=None)["status"] for item in calls if "job" in item]
    h.observations.append({"statuses": statuses})
    h.check(statuses.count("succeeded") == 1, "竞争提案最多一个成功", statuses)
    h.check(len(h.revisions()) == 2, "双提案不可重复发布", len(h.revisions()))


@probe("EWF003", "两个独立Workbench写同一临时项目", "两个工作台实例各生成一份提案后同时应用。", "SQLite版本比较和文件校验阻止第二个覆盖。")
def p003(h):
    other = Workbench(h.root / "data")
    other.openai_session_key = "offline-fixture-not-a-real-credential"
    h.extra_workspaces.append(other)
    calls = concurrent_apply(h, [h.generate(), h.generate(workspace=other)], [h.workspace, other])
    statuses = [h.wait(item["job"], item["workspace"], expected=None)["status"] for item in calls if "job" in item]
    h.observations.append({"statuses": statuses})
    h.check(statuses.count("succeeded") == 1, "跨工作台同一旧版本只能成功一次", statuses)
    h.check(len(h.revisions()) == 2, "数据库无重复写入版本", len(h.revisions()))


@probe("EWF004", "模型返回期间原文件被原子替换", "受控模型返回前用新文件原子替换a.py。", "拒绝过时提案，外部字节保留，数据库不变。")
def p004(h):
    external = b"EXTERNAL = 41\n"
    def change():
        stage = h.root / "external.py"
        stage.write_bytes(external)
        os.replace(stage, h.folder / "a.py")
    preview = h.preview()
    with patch.object(generation.OpenAIClient, "complete", h.complete(h.response(), change)):
        h.wait(generation.start_generation(h.workspace, preview["preview_id"]), expected="failed")
    h.check((h.folder / "a.py").read_bytes() == external, "保留外部原子替换结果")
    h.check(h.latest() == h.revision["revision_id"], "生成失败不新增版本")


@probe("EWF005", "模型返回期间整个项目目录换位", "移动临时项目为备份并在原位置创建不同源码的新目录。", "不将旧提案用于替换后的目录。")
def p005(h):
    def change():
        h.folder.rename(h.root / "old-project")
        h.folder.mkdir()
        (h.folder / "a.py").write_text("EXTERNAL = 5\n", encoding="utf-8")
    preview = h.preview()
    with patch.object(generation.OpenAIClient, "complete", h.complete(h.response(), change)):
        h.wait(generation.start_generation(h.workspace, preview["preview_id"]), expected="failed")
    h.check((h.folder / "a.py").read_text(encoding="utf-8") == "EXTERNAL = 5\n", "新目录源码保持原样")
    h.check(h.latest() == h.revision["revision_id"], "目录替换不发布旧提案")


@probe("EWF006", "携带旧草稿的请求与编辑保存竞争", "模型请求挂起时另一Workbench保存同版本文件，随后返回旧草稿提案。", "旧请求失败，手工保存的新版本与外部文件保留。")
def p006(h):
    other = Workbench(h.root / "data")
    h.extra_workspaces.append(other)
    opened = h.workspace.open_editor(h.revision["revision_id"], "b.py")
    draft = {key: opened[key] for key in ("path", "content", "expected_sha256", "disk_sha256")}
    draft["content"] += "DRAFT = 99\n"
    preview = h.preview(drafts=[draft])
    saved = []
    def save():
        item = other.open_editor(h.revision["revision_id"], "c.py")
        request = {key: item[key] for key in ("revision_id", "path", "expected_sha256", "disk_sha256")}
        request["content"] = "C = 77\n"
        saved.append(h.wait(other.save_editor(request), other)["result"])
    with patch.object(generation.OpenAIClient, "complete", h.complete(h.response(), save)):
        h.wait(generation.start_generation(h.workspace, preview["preview_id"]), expected="failed")
    h.check(h.latest() == saved[0]["revision_id"], "旧草稿不得覆盖保存后的版本")
    h.check((h.folder / "c.py").read_text() == "C = 77\n", "手工文件应保留")


def queued_mutation(h, mutate):
    proposal = h.generate()
    gate = threading.Event()
    h.workspace.executor.submit(lambda: gate.wait(2))
    try:
        identifier = generation.apply_generation(h.workspace, proposal["proposal_id"], h.revision["revision_id"])
        mutate()
    finally:
        gate.set()
    h.wait(identifier, expected="failed")
    h.check(h.latest() == h.revision["revision_id"], "队列内过期操作不得发布版本")


@probe("EWF007", "排队应用前未修改文件被截断", "应用已入队但未开始时，将未被补丁涉及的文件置空。", "运行前整项目冻结校验拒绝应用。")
def p007(h):
    queued_mutation(h, lambda: (h.folder / "pkg/keep.py").write_bytes(b""))
    h.check((h.folder / "pkg/keep.py").read_bytes() == b"", "保留外部截断内容")


@probe("EWF008", "排队应用时原源码路径改为目录", "将a.py移到临时备份，在原文件名创建目录及标记。", "路径类型校验拒绝，目录内容不删除。")
def p008(h):
    def mutate():
        (h.folder / "a.py").rename(h.root / "saved-a.py")
        (h.folder / "a.py").mkdir()
        (h.folder / "a.py/marker.txt").write_text("external", encoding="utf-8")
    queued_mutation(h, mutate)
    h.check((h.folder / "a.py/marker.txt").read_text() == "external", "同名目录内容必须保留")


def sqlite_fault(h, point):
    original = sqlite3.connect
    hit = []
    class FailingConnection(sqlite3.Connection):
        changed = False
        def execute(self, sql, *args, **kwargs):
            if sql.startswith("INSERT INTO revisions"):
                self.changed = True
            return super().execute(sql, *args, **kwargs)
        def executemany(self, sql, *args, **kwargs):
            if point == "insert" and sql.startswith("INSERT INTO source_files") and not hit:
                hit.append("insert")
                raise sqlite3.OperationalError("offline SQLITE_FULL injection before disk writes")
            return super().executemany(sql, *args, **kwargs)
        def commit(self):
            if point == "commit" and self.changed and not hit:
                hit.append("commit")
                raise sqlite3.OperationalError("offline SQLite commit I/O failure")
            return super().commit()
    def connect(database, *args, **kwargs):
        if Path(database).resolve() == h.workspace.knowledge.path.resolve():
            kwargs["factory"] = FailingConnection
        return original(database, *args, **kwargs)
    return connect, hit


@probe("EWF009", "六文件完成写入后SQLite提交失败", "三个旧文件和三个新增嵌套文件写完后，注入数据库commit失败。", "数据库回滚且全部文件/新增目录撤销。")
def p009(h):
    proposal = h.generate(addition_response(h))
    connect, hits = sqlite_fault(h, "commit")
    with patch.object(sqlite3, "connect", connect):
        h.apply(proposal, "failed")
    h.check(hits == ["commit"], "必须实际命中提交故障", hits)
    h.unchanged()
    h.check(not (h.folder / "created").exists(), "新增空目录应回滚")


def addition_response(h):
    return h.response(additions={"created/deep/x.py": "X = 7\n", "created/deep/y.py": "Y = 8\n", "created/z.py": "Z = 9\n"})


@probe("EWF010", "SQL源码批量插入发生模拟容量失败", "数据库事务已有revision行但source_files插入抛SQLITE_FULL。", "不触及磁盘，revision和索引不得部分残留。")
def p010(h):
    proposal = h.generate(addition_response(h))
    connect, hits = sqlite_fault(h, "insert")
    with patch.object(sqlite3, "connect", connect):
        h.apply(proposal, "failed")
    h.check(hits == ["insert"], "必须实际命中批量插入故障")
    h.unchanged()
    h.check(len(h.revisions()) == 1, "事务插入行应消失")


@probe("EWF011", "第三旧文件fsync失败且已创建新模块", "多个文件正常写入后第三次文件fsync抛I/O异常。", "所有旧文件字节回滚，新增模块及暂存文件清理。")
def p011(h):
    proposal = h.generate(addition_response(h))
    original, calls = os.fsync, []
    def fail(fd):
        calls.append(fd)
        if len(calls) == 3:
            raise OSError("offline fsync failure")
        return original(fd)
    with patch.object(os, "fsync", fail):
        h.apply(proposal, "failed")
    h.check(len(calls) >= 3, "命中第三次fsync", len(calls))
    h.unchanged()


@probe("EWF012", "最后文件替换被系统拒绝", "a/b已换入且新模块存在时，c.py的原生句柄rename发布抛PermissionError。", "此前完成的全部写入回滚，旧版本不变。")
def p012(h):
    proposal = h.generate(addition_response(h))
    original, hits = source_write_guard._OwnedFile.rename, []
    def replace(owned, target):
        if Path(target) == h.folder / "c.py" and not hits:
            hits.append({"target": str(target), "stage_name": owned.path.name,
                         "operation": "_OwnedFile.rename before native publication"})
            raise PermissionError("offline final rename denied")
        return original(owned, target)
    with patch.object(source_write_guard._OwnedFile, "rename", replace):
        h.apply(proposal, "failed")
    h.check(len(hits) == 1, "命中最后文件原子替换故障")
    h.observations.extend(hits)
    h.unchanged()


@probe("EWF013", "回滚途中保护外部再次修改的已写文件", "前两文件写好后尝试外部修改a.py，记录内核拒绝，仍让第三文件写入失败。", "外部写被真实拒绝后全部原字节回滚，数据库旧版本且明确失败。")
def p013(h):
    proposal = h.generate()
    original = generation._replace_file
    external = b"EXTERNAL_AFTER_WRITE = 13\n"
    attempts, failures = [], []
    def replace(target, raw, mode):
        if target.name == "c.py":
            try:
                (h.folder / "a.py").write_bytes(external)
            except PermissionError as exc:
                attempts.append({"blocked": True, "errno": exc.errno, "winerror": exc.winerror})
            else:
                attempts.append({"blocked": False})
            failures.append("third-file-write")
            raise OSError("offline later file failure")
        return original(target, raw, mode)
    with patch.object(generation, "_replace_file", replace):
        failed = h.apply(proposal, "failed")
    h.observations.append({"external_write_attempts": attempts, "injected_failures": failures})
    h.check(len(attempts) == 1 and attempts[0]["blocked"], "外部后写入必须被内核实际拒绝", attempts)
    h.check(failures == ["third-file-write"], "拒绝外部写之后仍应命中第三文件故障", failures)
    h.unchanged()
    h.check(bool(failed.get("error")), "注入写入失败必须明确报告失败", failed.get("error"))


@probe("EWF014", "新增文件回滚时外部尝试替换inode", "首个新模块写好后尝试外部原子替换，记录内核拒绝，仍注入第二模块发布失败。", "外部替换真实被拒后完整撤销事务文件，旧版本和原字节不变。")
def p014(h):
    proposal = h.generate(h.response(additions={"new/x.py": "X=1\n", "new/y.py": "Y=1\n"}))
    original = generation._publish_new_file
    attempts, failures = [], []
    def publish(target, raw):
        if target.name == "y.py":
            stage = h.root / "external-new.py"
            stage.write_bytes(b"EXTERNAL = 14\n")
            try:
                os.replace(stage, h.folder / "new/x.py")
            except PermissionError as exc:
                attempts.append({"blocked": True, "errno": exc.errno, "winerror": exc.winerror})
            else:
                attempts.append({"blocked": False})
            failures.append("second-new-file-publication")
            raise OSError("offline second creation fails")
        return original(target, raw)
    with patch.object(generation, "_publish_new_file", publish):
        h.apply(proposal, "failed")
    h.observations.append({"external_replace_attempts": attempts, "injected_failures": failures})
    h.check(len(attempts) == 1 and attempts[0]["blocked"], "已发布新文件必须阻止外部原子替换", attempts)
    h.check(failures == ["second-new-file-publication"], "拒绝外部替换后仍命中第二模块发布故障", failures)
    h.check((h.root / "external-new.py").read_bytes() == b"EXTERNAL = 14\n", "外部未发布的原件不得删除")
    h.check(not (h.folder / "new/x.py").exists(), "事务首个新增模块应回滚删除")
    h.check(not (h.folder / "new/y.py").exists(), "失败目标不应留下文件")
    h.unchanged()


@probe("EWF015", "事务新目录被外部添加文件后回滚", "创建新目录模块后外部加入txt，随后的旧文件写入失败。", "删除事务模块但保留目录及外部txt。")
def p015(h):
    proposal = h.generate(h.response(additions={"new/deep/module.py": "N=1\n"}))
    def fail(*args):
        (h.folder / "new/deep/external.txt").write_text("outside", encoding="utf-8")
        raise OSError("offline existing file failure")
    with patch.object(generation, "_replace_file", fail):
        h.apply(proposal, "failed")
    h.check(not (h.folder / "new/deep/module.py").exists(), "事务新增模块应删除")
    h.check((h.folder / "new/deep/external.txt").read_text() == "outside", "外部目录内容应保留")
    h.check(h.latest() == h.revision["revision_id"], "数据库仍是旧版本")


@probe("EWF016", "最终写入期间未修改源码目录被替换", "最终冻结校验后第一次旧文件写入前，将pkg换成含不同keep.py的目录。", "应拒绝或保证成功版本与磁盘全部源码一致，不可静默发布不同快照。")
def p016(h):
    proposal = h.generate()
    original, hits, attempts = generation._replace_file, [], []
    def replace(target, raw, mode):
        if not hits:
            hits.append(True)
            def external_writer():
                try:
                    (h.folder / "pkg").rename(h.root / "original-pkg")
                    (h.folder / "pkg").mkdir()
                    (h.folder / "pkg/keep.py").write_text("FLAG = 1600\n", encoding="utf-8")
                except PermissionError as exc:
                    attempts.append({"completed": False, "blocked": True, "errno": exc.errno, "winerror": exc.winerror})
                except Exception as exc:
                    attempts.append({"completed": False, "unexpected_error": type(exc).__name__, "message": str(exc)})
                else:
                    attempts.append({"completed": True, "blocked": False})
            thread = threading.Thread(target=external_writer, name="independent-external-writer")
            thread.start()
            thread.join(2)
            h.check(not thread.is_alive(), "独立外部写者必须完成目录替换尝试")
            h.check(len(attempts) == 1 and "unexpected_error" not in attempts[0], "线程结果必须显式捕获，不以线程异常冒充通过", attempts)
            h.observations.append({"hook": "generation._replace_file entry, after final frozen/digest checks",
                                   "external_writer_thread": thread.ident, "apply_worker_thread": threading.get_ident(),
                                    "external_attempt": attempts[0],
                                   "database_mutation_injected": False})
        return original(target, raw, mode)
    with patch.object(generation, "_replace_file", replace):
        job = h.apply(proposal, expected=None)
    h.check(len(hits) == 1 and len(attempts) == 1, "必须实际执行一次外部目录竞争")
    if job["status"] == "succeeded":
        after = h.workspace.get_revision(job["result"]["revision_id"])
        stored = {source["path"]: source["content"] for source in after["sources"]}
        disk = {path.relative_to(h.folder).as_posix(): path.read_text(encoding="utf-8") for path in h.folder.rglob("*.py")}
        h.observations.append({"stored_keep": stored["pkg/keep.py"], "disk_keep": disk["pkg/keep.py"], "apply_status": job["status"]})
        h.check(stored == disk, "成功发布版本必须与全部源码的实际磁盘内容一致")
    else:
        h.check(h.latest() == h.revision["revision_id"], "拒绝时不发布新版本")
        if attempts[0]["completed"]:
            h.check((h.folder / "pkg/keep.py").read_text(encoding="utf-8") == "FLAG = 1600\n", "已成功的外部目录编辑不能丢失")
        else:
            h.unchanged()


@probe("EWF017", "最终摘要校验与原子替换之间外部写入", "在a.py最后摘要检查后进入_replace_file时，外部线程尝试写入新的a.py并记录是否被拒。", "已成功外部编辑不能丢失；被内核拒绝时正常应用仍须保持快照与磁盘一致。")
def p017(h):
    proposal = h.generate()
    original, hits, attempts = generation._replace_file, [], []
    external = b"EXTERNAL_LAST_WINDOW = 17\n"
    def replace(target, raw, mode):
        if target.name == "a.py" and not hits:
            hits.append(True)
            def external_writer():
                try:
                    target.write_bytes(external)
                except PermissionError as exc:
                    attempts.append({"completed": False, "blocked": True, "errno": exc.errno, "winerror": exc.winerror})
                except Exception as exc:
                    attempts.append({"completed": False, "unexpected_error": type(exc).__name__, "message": str(exc)})
                else:
                    attempts.append({"completed": True, "blocked": False})
            thread = threading.Thread(target=external_writer, name="independent-external-writer")
            thread.start()
            thread.join(2)
            h.check(not thread.is_alive(), "独立外部写者必须完成真实写入尝试")
            h.check(len(attempts) == 1 and "unexpected_error" not in attempts[0], "线程结果必须显式捕获，不以线程异常冒充通过", attempts)
            h.observations.append({"hook": "generation._replace_file entry, after target digest check",
                                   "external_writer_thread": thread.ident, "apply_worker_thread": threading.get_ident(),
                                    "external_attempt": attempts[0],
                                   "database_mutation_injected": False})
        return original(target, raw, mode)
    with patch.object(generation, "_replace_file", replace):
        job = h.apply(proposal, expected=None)
    h.check(len(hits) == 1 and len(attempts) == 1, "必须实际执行一次外部写入竞争")
    h.observations.append({"apply_status": job["status"], "external_content_retained": (h.folder / "a.py").read_bytes() == external})
    if attempts[0]["completed"]:
        h.check((h.folder / "a.py").read_bytes() == external, "最终写入窗口中已成功的外部编辑不得丢失")
    if job["status"] == "succeeded":
        after = h.workspace.get_revision(job["result"]["revision_id"])
        stored = {source["path"]: source["content"] for source in after["sources"]}
        disk = {path.relative_to(h.folder).as_posix(): path.read_text(encoding="utf-8") for path in h.folder.rglob("*.py")}
        h.check(stored == disk, "成功发布版本必须与全部磁盘源码一致")
    else:
        h.check(h.latest() == h.revision["revision_id"], "失败时不发布新版本")
        if not attempts[0]["completed"]:
            h.unchanged()


@probe("EWF018", "拉丁编码无法表示新字符且附带新增模块", "latin-1原文件提案包含emoji，同时修改其他文件并新增模块。", "应用前编码校验失败，所有字节和版本不变。")
def p018(h):
    a = h.folder / "a.py"
    a.write_bytes(b"# coding: latin-1\n## update A ##\nA = 'caf\xe9'\n")
    h.reload()
    final = dict(h.files)
    final["a.py"] = "# coding: latin-1\nA = '🙂'\n"
    final["b.py"] = "B = 99\n"
    proposal = h.generate(h.response(final, {"new/code.py": "X=1\n"}))
    h.apply(proposal, "failed")
    h.unchanged()


@probe("EWF019", "BOM与GBK以及CRLF混合编码事务", "UTF-8 BOM+CRLF和GBK+CRLF文件同时应用并新增Unicode模块。", "正确保留各自编码及换行，成功源码快照与磁盘一致。")
def p019(h):
    (h.folder / "a.py").write_bytes(b"\xef\xbb\xbf## update A ##\r\nA = 1\r\n")
    (h.folder / "b.py").write_bytes("# coding: gbk\r\nB = '茶'\r\n".encode("gbk"))
    h.reload()
    final = dict(h.files)
    final["a.py"] = "A = 2\n"
    final["b.py"] = "# coding: gbk\nB = '咖啡'\n"
    proposal = h.generate(h.response(final, {"new/unicode.py": "TEXT = '茶'\n"}))
    job = h.apply(proposal)
    h.check((h.folder / "a.py").read_bytes() == b"\xef\xbb\xbfA = 2\r\n", "BOM及CRLF应保留")
    h.check((h.folder / "b.py").read_bytes() == "# coding: gbk\r\nB = '咖啡'\r\n".encode("gbk"), "GBK及CRLF应保留")
    after = h.workspace.get_revision(job["result"]["revision_id"])
    for source in after["sources"]:
        h.check(editor._read_local(h.folder / source["path"])[1] == source["content"], "保存快照应等于实际解码源码", source["path"])


@probe("EWF020", "新增模块父目录大小写与外部非源码冲突", "已有Pkg目录仅含txt，提案尝试创建pkg/sub.py。", "大小写别名不可绕过磁盘冲突检查，txt及原版本保留。")
def p020(h):
    (h.folder / "Pkg_New").mkdir()
    (h.folder / "Pkg_New/external.txt").write_text("keep", encoding="utf-8")
    proposal = h.generate(h.response(additions={"pkg_new/sub.py": "X=1\n"}))
    # 使用未跟踪且不同于既有源码pkg的目录，避免仅在模型路径预校验就结束。
    baseline = h.disk()
    h.blocked_apply(proposal)
    h.check(h.disk() == baseline, "大小写目录冲突时全部磁盘内容不变")
    h.check(h.latest() == h.revision["revision_id"], "冲突不可发布版本")


@probe("EWF021", "深层新增文件父路径被无扩展名文件占用", "需求提案新增data/items.py，但data是扫描不包含的外部文件。", "拒绝父路径占位，不将外部文件替换成目录。")
def p021(h):
    (h.folder / "data").write_bytes(b"external non-source data")
    baseline = h.disk()
    proposal = h.generate(h.response(additions={"data/items.py": "N=1\n"}))
    h.blocked_apply(proposal)
    h.check(h.disk() == baseline, "父文件冲突时不得写入其他旧文件")
    h.check(h.latest() == h.revision["revision_id"], "不得发布冲突版本")


@probe("EWF022", "编码cookie改变与旧非ASCII字节不兼容", "latin-1提案声明UTF-8但仍含é，另新增模块并修改b。", "声明和实际编码矛盾应拒绝整个事务。")
def p022(h):
    (h.folder / "a.py").write_bytes(b"# coding: latin-1\n## update A ##\nA = 'caf\xe9'\n")
    h.reload()
    final = dict(h.files)
    final["a.py"] = "# coding: utf-8\nA = 'café'\n"
    final["b.py"] = "B = 22\n"
    proposal = h.generate(h.response(final, {"added/m.py": "V=1\n"}))
    h.apply(proposal, "failed")
    h.unchanged()


@probe("EWF023", "深AST压力与无效嵌套拒绝后恢复", "先返回5000项有效表达式，再返回300层括号超限表达式，最后生成正常提案并应用。", "有效深表达式可接受或安全拒绝；无效括号应拒绝；生成不自动写入且后续正常任务可用。")
def p023(h):
    response = h.response({**h.files, "a.py": "A = " + "+".join("1" for _ in range(5000)) + "\n"})
    preview = h.preview()
    with patch.object(generation.OpenAIClient, "complete", h.complete(response)):
        deep = h.wait(generation.start_generation(h.workspace, preview["preview_id"]), expected=None)
    h.observations.append({"valid_5000_term_expression_status": deep["status"],
                           "note": "当前Python能够处理有效深表达式是受支持行为，不算失败"})
    h.check(deep["status"] in {"succeeded", "failed"}, "深表达式任务应得到明确终态")
    h.unchanged()
    malformed = h.response({**h.files, "a.py": "A = " + "(" * 300 + "1" + ")" * 300 + "\n"})
    json_write(h.evidence / "deep_model_responses.json", {"valid": response, "invalid_nesting": malformed})
    preview = h.preview()
    with patch.object(generation.OpenAIClient, "complete", h.complete(malformed)):
        h.wait(generation.start_generation(h.workspace, preview["preview_id"]), expected="failed")
    h.unchanged()
    h.apply(h.generate())
    h.check(len(h.revisions()) == 2, "深AST失败后正常任务仍可成功")


@probe("EWF024", "32需求文件与序列化预算的精确临界", "32中文需求文件计算所需最小预算，边界下1字符拒绝，边界值生成并应用32修改。", "预算判断准确，最大需求批次整体提交，无未完成需求。")
def p024(h):
    files = {f"m{i:02}.py": f"## 实现第{i}个中文需求，将值调整为{i+1} ##\nVALUE = 0\n" for i in range(32)}
    for path in h.folder.rglob("*.py"):
        path.unlink()
    for name, text in files.items():
        (h.folder / name).write_text(text, encoding="utf-8")
    h.reload()
    high = h.preview(budget=100000)
    prepared = h.workspace.previews[high["preview_id"]]["prepared"]
    needed = max(len(prepared["request_json"]), len(high["memory"]) + sum(len(b["text"]) for b in high["requirements"]) + sum(map(len, h.files.values())))
    try:
        h.preview(budget=needed-1)
    except ValueError as exc:
        h.observations.append({"budget_below_rejected": str(exc)})
    else:
        raise AssertionError("最低预算前1字符应拒绝")
    exact = h.preview(budget=needed)
    h.check(exact["context_stats"]["context_chars"] <= needed, "实际序列化不得超过预算")
    response = h.response({name: f"VALUE = {i+1}\n" for i, name in enumerate(h.files)})
    with patch.object(generation.OpenAIClient, "complete", h.complete(response)):
        proposal = h.wait(generation.start_generation(h.workspace, exact["preview_id"]))["result"]
    h.apply(proposal)
    h.check(len(proposal["edits"]) == 32, "最大需求组应生成32文件编辑", len(proposal["edits"]))
    after = h.workspace.get_revision(h.latest())
    h.check(not generation.compiler.scan_requirements({s["path"]: s["content"] for s in after["sources"]}), "应用后不得遗留需求")


def reload_fixture(self):
    self.revision = self.wait(self.workspace.refresh_project(self.revision["project_id"]))["result"]
    self.before = self.workspace.get_revision(self.revision["revision_id"])
    self.files = {source["path"]: source["content"] for source in self.before["sources"]}
    self.baseline = self.disk()
    json_write(self.evidence / "before_sources.json", self.baseline)
    json_write(self.evidence / "before_revision.json", self.before)


Harness.reload = reload_fixture


def child(identifier, destination):
    metadata = {key: value for key, value in PROBES[identifier].items() if key != "function"}
    result = {**metadata, "passed": False, "status": "running", "model_real_requests": 0,
              "network_calls": 0, "credential_reads": 0, "started_at": datetime.now(timezone.utc).isoformat()}
    started, harness = time.monotonic(), None
    denied = []
    def blocked(*args, **kwargs):
        denied.append("external-call-blocked")
        raise AssertionError("本测试禁止真实网络或凭据访问")
    with tempfile.TemporaryDirectory(prefix="reviewdesk-extreme-") as root_name, ExitStack() as stack:
        stack.enter_context(patch.object(CredentialStore, "get_key", blocked))
        stack.enter_context(patch.object(CredentialStore, "set_key", blocked))
        stack.enter_context(patch.object(CredentialStore, "delete_key", blocked))
        stack.enter_context(patch("urllib.request.OpenerDirector.open", blocked))
        stack.enter_context(patch.object(socket.socket, "connect", blocked))
        stack.enter_context(patch.object(socket, "create_connection", blocked))
        stack.enter_context(patch.object(generation.OpenAIClient, "complete", blocked))
        stack.enter_context(patch.object(generation.DeepSeekClient, "complete", blocked))
        try:
            harness = Harness(Path(root_name), destination)
            PROBES[identifier]["function"](harness)
            if denied:
                raise AssertionError("测试试图访问被禁止的入口")
            result.update(passed=True, status="passed")
        except Exception as exc:
            result.update(status="failed", exception_type=type(exc).__name__, details=str(exc),
                          traceback=traceback.format_exc().replace(root_name, "<probe-temp>"))
        finally:
            if harness:
                try:
                    harness.export()
                except Exception:
                    result["export_error"] = traceback.format_exc().replace(root_name, "<probe-temp>")
                result.update(mock_model_calls=harness.mock_calls, observations=harness.observations, assertions=harness.assertions)
                harness.close()
            result.update(blocked_attempts=denied, duration_seconds=round(time.monotonic()-started, 4),
                          finished_at=datetime.now(timezone.utc).isoformat())
            json_write(destination / "result.json", result)
    return 0 if result["passed"] else 1


def run(output, identifiers, timeout, workers):
    output.mkdir(parents=True, exist_ok=True)
    def one(identifier):
        destination = output / "workflow" / identifier
        destination.mkdir(parents=True, exist_ok=True)
        env = {key: value for key, value in os.environ.items() if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP"}}
        env["PYTHONIOENCODING"] = "utf-8"
        command = [sys.executable, str(Path(__file__).resolve()), "--child", identifier, "--output", str(destination)]
        try:
            completed = bounded_run(command, timeout=timeout, env=env, memory_mb=512)
            path = destination / "result.json"
            if path.exists():
                result = json.loads(path.read_text(encoding="utf-8"))
            else:
                result = {"id": identifier, "passed": False, "status": "child_failed", "stderr": completed.stderr[-6000:]}
            result["subprocess_exit_code"] = completed.returncode
            result["resource_limits"] = completed.resource_limits
            json_write(destination / "result.json", result)
        except subprocess.TimeoutExpired:
            result = {"id": identifier, "passed": False, "status": "timeout", "timeout_seconds": timeout,
                      "details": "独立子进程超时终止；不把未完成视作通过"}
            json_write(destination / "result.json", result)
        print(f"[{identifier}] {result['status']} {result.get('details', '')[:120]}", flush=True)
        return result
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, identifiers))
    rerun_results = {result["id"]: result for result in results}
    for path in sorted((output / "workflow").glob("*/result.json")):
        identifier = path.parent.name
        if identifier in PROBES and identifier not in rerun_results:
            rerun_results[identifier] = json.loads(path.read_text(encoding="utf-8"))
    results = [rerun_results[key] for key in sorted(rerun_results)]
    summary = {"mode": "offline_extreme_generation_workflow", "cases": len(results),
               "passed": all(item["passed"] for item in results), "passed_count": sum(item["passed"] for item in results),
               "failed_count": sum(not item["passed"] for item in results), "real_model_requests": 0,
               "real_cost_cny": "0", "timeout_per_probe_seconds": timeout, "results": results,
               "probes_run_this_invocation": identifiers,
               "finished_at": datetime.now(timezone.utc).isoformat(),
               "scope": "独立临时文件和真实Workbench数据库；模型响应与故障点模拟，不修改产品代码。"}
    json_write(output / "workflow_summary.json", summary)
    lines = ["生成软件事务/并发/故障注入极端测试", f"通过 {summary['passed_count']}/{len(results)}，真实模型请求0。",
             "每项为单独子进程及临时工作台，最长8秒；未完成不计通过。失败保留真实断言与trace。", ""]
    for item in results:
        meta = PROBES[item["id"]]
        lines += [f"{item['id']} {meta['title']}：{item['status']}", "操作：" + meta['operation'], "期待：" + meta['expected']]
        if not item["passed"]:
            lines.append("实际：" + item.get("details", item.get("stderr", "见result.json")))
        lines.append("")
    lines += ["重放指定单项（仅临时数据/离线）：",
              "& '其它/.venv/Scripts/python.exe' '其它/scripts/check_generation_extreme_workflow.py' --run --probe EWF017 --output '其它/测试报告/生成极端压力实测_20261206_复现'",
              "各目录before_sources/after_sources保存精确字节base64及SHA256；mock_model_response、proposal、jobs、result提供最小复现输入与异常。"]
    (output / "软件极端事务测试说明.txt").write_text("\n".join(lines), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--probe", action="append", choices=sorted(PROBES))
    parser.add_argument("--child", choices=sorted(PROBES))
    parser.add_argument("--timeout", type=float, default=8)
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    if args.child:
        return child(args.child, args.output.resolve())
    if not args.run or not 0 < args.timeout <= 8:
        parser.error("需要--run；每probe超时必须在0至8秒之间")
    summary = run(args.output.resolve(), args.probe or list(PROBES), args.timeout, args.workers)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
