"""Optional, read-only Ruff checks on disposable copies of sanitized snapshots."""

import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

from .context import redact_secrets, source_lines
from .models import Finding, SourceFile
from .quality_dimensions import annotate_static_finding

RUFF_VERSION = "0.17.2"
_RULES = {
    "F821": ("correctness", "high", "使用了未定义的名称", "核对名称拼写、导入和声明，确认该名称在使用前可访问。"),
    "F822": ("correctness", "medium", "导出列表包含未定义名称", "核对 __all__ 中的导出名称及相应定义。"),
    "F823": ("correctness", "high", "局部变量可能在赋值前使用", "核对局部绑定与控制流，保证读取前已赋值。"),
    "F841": ("redundancy", "low", "局部变量赋值后未使用", "确认是否遗漏了使用逻辑；删除赋值前保留表达式的必要副作用。"),
    "B007": ("redundancy", "low", "循环变量在循环体内未使用", "确认循环变量是否遗漏使用；仅用于重复次数时可使用下划线名称表达意图。"),
    "B018": ("redundancy", "low", "表达式结果未被使用", "检查是否遗漏赋值、返回或函数调用，并考虑表达式的副作用。"),
}


def ruff_executable() -> Path | None:
    """Use only the bundled or installed package binary, never a project PATH entry."""
    if getattr(sys, "frozen", False):
        executable = Path(sys._MEIPASS) / "tools" / ("ruff.exe" if os.name == "nt" else "ruff")
        return executable if executable.is_file() else None
    try:
        from ruff import find_ruff_bin
        executable = Path(find_ruff_bin())
        return executable if executable.is_file() else None
    except (ImportError, FileNotFoundError):
        return None


def check_sources(sources: list[SourceFile]) -> tuple[list[Finding], list[str]]:
    """Run selected correctness/redundancy rules without importing code or loading config."""
    executable = ruff_executable()
    if executable is None:
        return [], ["Ruff 检查器未安装或未随软件打包；本次仅使用内置静态规则。"]
    findings = []
    with tempfile.TemporaryDirectory(prefix="reviewdesk-ruff-") as directory:
        root = Path(directory)
        by_path = {}
        for source in sources:
            relative = PurePosixPath(source.path)
            if (relative.is_absolute() or ".." in relative.parts or ":" in source.path
                    or str(relative) != source.path or relative.suffix.lower() != ".py"):
                raise ValueError("Ruff 检查需要项目内的 Python 相对路径。")
            target = root.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            content = redact_secrets(source.content)
            target.write_text(content, encoding="utf-8")
            by_path[target.resolve()] = (source.path, source_lines(content))
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                completed = subprocess.run(
                    [str(executable), "check", "--isolated", "--no-cache", "--no-fix",
                     "--target-version", "py314", "--output-format", "json", "--select", ",".join(_RULES), "."],
                    cwd=root, stdin=subprocess.DEVNULL, stdout=output, stderr=errors, timeout=20,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0, check=False)
            except (OSError, subprocess.TimeoutExpired):
                return [], ["Ruff 检查未完成（不可用或超时），已保留内置静态规则结果。"]
            if completed.returncode not in (0, 1):
                return [], ["Ruff 未能完成检查，已保留内置静态规则结果。"]
            output.seek(0)
            raw = output.read(2_000_001)
        if len(raw) > 2_000_000:
            return [], ["Ruff 输出超过本地容量，未采用不完整结果；请缩小审查范围。"]
        try:
            items = json.loads(raw)
            if not isinstance(items, list):
                raise ValueError()
        except (ValueError, UnicodeError):
            return [], ["Ruff 输出格式无效，已保留内置静态规则结果。"]
        rejected = 0
        for item in items[:2000]:
            try:
                code = item["code"]
                if code not in _RULES:
                    continue
                path, lines = by_path[Path(item["filename"]).resolve()]
                start, end = item["location"]["row"], item["end_location"]["row"]
                if item["end_location"].get("column") == 1 and end > start:
                    end -= 1
                if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines):
                    raise ValueError()
                category, severity, title, recommendation = _RULES[code]
                findings.append(annotate_static_finding(Finding(path, start, end, category, severity, title,
                                        "\n".join(lines[start-1:min(end, start+2)])[:600], recommendation,
                                        source="ruff", rule_id=code, confidence=0.9)))
            except (KeyError, TypeError, ValueError, OSError):
                rejected += 1
        notes = []
        if rejected or len(items) > 2000:
            notes.append("部分 Ruff 结果因位置无效或超过 2000 条容量未采用。")
        return findings, notes
