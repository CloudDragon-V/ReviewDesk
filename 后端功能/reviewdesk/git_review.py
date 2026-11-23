"""Read fixed local Git objects without checkout, project execution, or network."""

import difflib
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from .analysis import (
    MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, _SENSITIVE_FILES,
    _build_package_dirs, _excluded_source_directory,
)
from .models import SourceFile, utc_now
from .project_sources import prepare_uploaded_sources

MAX_GIT_OUTPUT = 8 * 1024 * 1024
MAX_DIFF_LINES = 12000


def _ref(value: object) -> str:
    if (not isinstance(value, str) or not value or len(value) > 200 or value.startswith("-")
            or any(ord(c) < 32 for c in value)):
        raise ValueError("Git 引用必须是长度不超过 200 的本地提交或分支名。")
    return value


class LocalGit:
    """Run a small allowlist of Git read operations with finite time and output."""

    def __init__(self, directory: str):
        if not isinstance(directory, str) or not directory or len(directory) > 1000:
            raise ValueError("请填写有效的本机 Git 仓库目录。")
        self.path = Path(directory).expanduser().resolve()
        if not self.path.is_dir():
            raise ValueError("Git 仓库目录不存在。")
        self.executable = shutil.which("git")
        if not self.executable:
            raise ValueError("未找到 Git，请安装 Git 并重新启动 ReviewDesk。")
        self.run("rev-parse", "--git-dir")

    def run(self, *args: str, maximum: int = MAX_GIT_OUTPUT) -> bytes:
        """No shell, filters, hooks, textconv, external diff, or user Git aliases."""
        if not args or args[0] not in {"rev-parse", "merge-base", "ls-tree", "cat-file", "status"}:
            raise ValueError("不支持该 Git 操作。")
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_PAGER="cat")
        command = [self.executable, "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
                   "-c", "core.hooksPath=" + os.devnull, "-c", "protocol.allow=never", "-C", str(self.path), *args]
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                process = subprocess.Popen(command, stdout=output, stderr=errors, stdin=subprocess.DEVNULL,
                                           env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError:
                raise ValueError("无法启动 Git，请检查安装和仓库访问权限。") from None
            started = time.monotonic()
            try:
                while process.poll() is None:
                    if time.monotonic() - started > 20:
                        raise ValueError("Git 只读操作超时，请缩小仓库后重试。")
                    if os.fstat(output.fileno()).st_size > maximum or os.fstat(errors.fileno()).st_size > 65536:
                        raise ValueError("Git 输出超过大小限制，请缩小导入范围。")
                    time.sleep(.01)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            output.seek(0)
            result = output.read(maximum + 1)
            if len(result) > maximum:
                raise ValueError("Git 输出超过大小限制。")
            if process.returncode:
                # Raw stderr can contain local paths or credential-bearing remote URLs.
                raise ValueError(f"Git {args[0]} 读取失败；请确认本地仓库和引用存在且可访问。")
            return result

    def commit(self, reference: str) -> str:
        """Resolve exactly once, before the asynchronous indexing job is queued."""
        value = self.run("rev-parse", "--verify", "--end-of-options", _ref(reference) + "^{commit}")
        commit = value.decode("ascii").strip()
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
            raise ValueError("Git 没有返回有效的完整提交标识。")
        return commit

    def workspace(self) -> dict:
        """Capture staged, unstaged and untracked names without including their content."""
        if self.run("rev-parse", "--is-bare-repository").strip() == b"true":
            return {"dirty": False, "entries": [], "bare": True, "captured_at": utc_now()}
        tokens = self.run("status", "--porcelain=v1", "-z", "--untracked-files=normal",
                          "--ignore-submodules=all", maximum=1024 * 1024).split(b"\0")
        entries, cursor = [], 0
        while cursor < len(tokens) and tokens[cursor]:
            token = tokens[cursor].decode("utf-8", errors="replace")
            cursor += 1
            item = {"status": token[:2], "path": token[3:]}
            if "R" in token[:2] or "C" in token[:2]:
                if cursor >= len(tokens):
                    raise ValueError("Git 工作区状态格式不完整。")
                item["old_path"] = tokens[cursor].decode("utf-8", errors="replace")
                cursor += 1
            entries.append(item)
            if len(entries) > 2000:
                raise ValueError("工作区变化超过 2000 项，请先缩小范围。")
        return {"dirty": bool(entries), "entries": entries, "bare": False, "captured_at": utc_now()}

    def sources(self, commit: str) -> tuple[list[SourceFile], list[str], dict]:
        """Read regular Python blobs directly; apply the normal snapshot import policy."""
        tree = self.run("ls-tree", "-r", "-l", "-z", commit)
        entries = [item for item in tree.split(b"\0") if item]
        if len(entries) > 20000:
            raise ValueError("Git 提交超过 20000 个文件条目，当前不能完整处理。")
        regular_paths = []
        for entry in entries:
            metadata, path_bytes = entry.split(b"\t", 1)
            mode, kind, _, _ = metadata.split()
            if kind == b"blob" and mode in {b"100644", b"100755"}:
                try:
                    regular_paths.append(path_bytes.decode("utf-8"))
                except UnicodeError:
                    continue
        build_packages = _build_package_dirs(regular_paths)
        files, limits, raw_hashes = [], [], {}
        total, skipped = 0, 0
        for entry in entries:
            metadata, path_bytes = entry.split(b"\t", 1)
            mode, kind, oid, size_bytes = metadata.split()
            try:
                path = path_bytes.decode("utf-8")
            except UnicodeError:
                skipped += 1
                continue
            parts = path.replace("\\", "/").casefold().split("/")
            if (kind != b"blob" or mode not in {b"100644", b"100755"} or not path.lower().endswith(".py")
                    or any(p.startswith(".") for p in parts)
                    or _excluded_source_directory(parts[:-1], build_packages)
                    or parts[-1] in _SENSITIVE_FILES or parts[-1].startswith(("secret_", "credentials_"))):
                skipped += 1
                continue
            size = int(size_bytes)
            if size > MAX_FILE_BYTES or total + size > MAX_TOTAL_BYTES or len(files) >= MAX_FILES:
                skipped += 1
                continue
            content = self.run("cat-file", "blob", oid.decode("ascii"), maximum=MAX_FILE_BYTES)
            try:
                decoded = content.decode("utf-8-sig")
            except UnicodeError:
                skipped += 1
                continue
            files.append({"path": path, "content": decoded})
            raw_hashes[path] = hashlib.sha256(content).hexdigest()
            total += size
        sources, import_limits = prepare_uploaded_sources(files, _known_build_packages=build_packages)
        if skipped:
            limits.append(f"提交中有 {skipped} 项不在支持范围或超过大小上限；Git 审查仅覆盖已导入的 Python 文件。")
        limits.extend(import_limits)
        limits.append("Git 文件由提交对象读取；工作区未提交内容不进入源码版本。快照可能经过敏感信息脱敏，SHA-256 以快照内容为准。")
        return sources, limits, {source.path: raw_hashes[source.path] for source in sources}


def changed_lines(before: list[SourceFile], after: list[SourceFile]) -> tuple[list[dict], list[str]]:
    """Return bounded two-sided line positions, including deletion-only hunks."""
    old, new = {s.path: s.content for s in before}, {s.path: s.content for s in after}
    result, limits, consumed, text_count, hunk_count = [], [], 0, 0, 0
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) == new.get(path):
            continue
        status = "added" if path not in old else "deleted" if path not in new else "modified"
        def physical_lines(content: str) -> list[str]:
            return [line for line in re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", content) if line]
        a, b = physical_lines(old.get(path, "")), physical_lines(new.get(path, ""))
        hunks, truncated = [], False
        for tag, i, j, k, l in difflib.SequenceMatcher(None, a, b, autojunk=True).get_opcodes():
            if tag == "equal":
                continue
            hunk_count += 1
            if hunk_count > 5000:
                truncated = True
                continue
            rows = []
            for index in range(i, j):
                if consumed < MAX_DIFF_LINES and text_count < 200000:
                    value = a[index].rstrip("\r\n")[:min(2000, 200000 - text_count)]
                    rows.append({"old_line": index + 1, "new_line": None, "kind": "deleted", "text": value,
                                 "text_truncated": value != a[index].rstrip("\r\n")})
                    text_count += len(value)
                consumed += 1
            for index in range(k, l):
                if consumed < MAX_DIFF_LINES and text_count < 200000:
                    value = b[index].rstrip("\r\n")[:min(2000, 200000 - text_count)]
                    rows.append({"old_line": None, "new_line": index + 1, "kind": "added", "text": value,
                                 "text_truncated": value != b[index].rstrip("\r\n")})
                    text_count += len(value)
                consumed += 1
            hunks.append({"old_start": i + 1 if j > i else i, "old_count": j - i,
                          "new_start": k + 1 if l > k else k, "new_count": l - k, "lines": rows})
        result.append({"path": path, "old_path": path if path in old else None, "status": status,
                       "hunks": hunks, "hunks_truncated": truncated})
    if consumed > MAX_DIFF_LINES or text_count >= 200000 or any(row["text_truncated"] for f in result for h in f["hunks"] for row in h["lines"]):
        limits.append(f"变更行文本展示上限为 {MAX_DIFF_LINES} 行、20 万字符、每行 2000 字符；变更范围仍以区间为准。")
    if hunk_count > 5000:
        limits.append("变更区间超过 5000 个，仅保留前 5000 个区间；文件级影响范围仍保留全部变更文件。")
    if any(item["status"] == "deleted" for item in result) and any(item["status"] == "added" for item in result):
        limits.append("Git 变更范围按固定路径对比；文件移动在这里显示为删除与新增，不推断重命名。")
    return result, limits


def impact_scope(base: dict, target: dict, changes: list[dict]) -> dict:
    """Expand one statically resolved call hop on both fixed snapshots."""
    changed = {item["path"] for item in changes}
    available = {source["path"] for source in target["sources"]}
    paths, related = changed & available, []
    for revision in (base, target):
        program = revision["program"]
        symbols = {s["id"]: s for s in program.get("symbols", [])}
        seeds = {sid for sid, symbol in symbols.items() if symbol["path"] in changed}
        neighbors = set()
        for call in program.get("calls", []):
            if call.get("resolved") and (call.get("source") in seeds or call.get("target") in seeds):
                neighbors.update([call.get("source"), call.get("target")])
        for sid in sorted(neighbors - seeds):
            symbol = symbols.get(sid)
            if symbol and symbol["path"] in available:
                paths.add(symbol["path"])
                if len(related) < 200:
                    related.append({"path": symbol["path"], "name": symbol.get("qualified_name", symbol.get("name", "")),
                                    "line": symbol.get("start_line"), "snapshot": "base" if revision is base else "target"})
    return {"changed_paths": sorted(changed), "analysis_paths": sorted(paths), "related_symbols": related,
            "limitations": []}


def classify_findings(findings: list, scope: dict) -> list[dict]:
    """Classify target-side findings by hunk overlap, not merely a changed filename."""
    from dataclasses import asdict, is_dataclass
    hunks = {item["path"]: item.get("hunks", []) for item in scope.get("changes", [])}
    truncated = {item["path"] for item in scope.get("changes", []) if item.get("hunks_truncated")}
    analysis = set(scope.get("impact", {}).get("analysis_paths", []))
    result = []
    for index, raw in enumerate(findings):
        finding = asdict(raw) if is_dataclass(raw) else raw
        path, start, end = finding.get("path"), finding.get("start_line", 0), finding.get("end_line", 0)
        changed = any(h["new_count"] > 0 and start <= h["new_start"] + h["new_count"] - 1 and end >= h["new_start"]
                      for h in hunks.get(path, []))
        result.append({"index": index, "path": path, "new_line": start,
                       "origin": "changed" if changed else "impact" if path in analysis else "outside",
                       "classification_complete": changed or path not in truncated})
    return result
