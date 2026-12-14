"""AST审计及隔离子进程业务断言；这是执行防护，不是操作系统沙箱。"""

import argparse
import ast
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback


ALLOWED_STDLIB = {
    "__future__", "math", "decimal", "datetime", "collections", "itertools", "functools",
    "statistics", "re", "json", "csv", "typing", "dataclasses", "enum", "fractions", "heapq",
    "bisect", "string", "copy", "unicodedata", "asyncio", "calendar", "zoneinfo", "io",
}
FORBIDDEN_NAMES = {
    "eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals",
    "vars", "dir", "breakpoint", "help", "input", "exit", "quit", "os", "sys", "socket",
    "subprocess", "ctypes", "importlib", "pickle", "marshal", "builtins", "shutil",
}
FORBIDDEN_ATTRIBUTES = FORBIDDEN_NAMES | {
    "system", "popen", "fork", "spawn", "create_subprocess_exec", "create_subprocess_shell",
    "open_connection", "start_server", "create_connection", "create_server", "run_in_executor",
    "to_thread", "write_code", "load_module", "exec_module",
}


def audit_sources(files, checks):
    """所有模块先审计再导入；只接受规范项目路径和允许的导入来源。"""
    if not isinstance(files, dict) or not files:
        raise ValueError("源码集合为空")
    paths = {}
    for name, content in files.items():
        path = Path(name)
        if (not isinstance(content, str) or path.is_absolute() or ".." in path.parts
                or "\\" in name or ":" in name or path.suffix != ".py"
                or name != path.as_posix()):
            raise ValueError(f"非法源码路径或内容：{name}")
        folded = name.casefold()
        if folded in paths:
            raise ValueError("源码路径大小写冲突")
        paths[folded] = name
    project_roots = {name.split("/")[0].removesuffix(".py") for name in files}
    if project_roots & ALLOWED_STDLIB or project_roots & FORBIDDEN_NAMES:
        raise ValueError("项目模块不得遮蔽标准库或危险模块")
    for name, source in [*files.items(), *((f"<check:{k}>", v) for k, v in checks.items())]:
        tree = ast.parse(source, filename=name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [item.name.split(".")[0] for item in node.names]
                if any(module not in ALLOWED_STDLIB | project_roots for module in modules):
                    raise ValueError(f"{name}:{node.lineno} 导入不在白名单")
            elif isinstance(node, ast.ImportFrom):
                root = (node.module or "").split(".")[0]
                if not node.level and root not in ALLOWED_STDLIB | project_roots:
                    raise ValueError(f"{name}:{node.lineno} 导入不在白名单")
                if any(item.name.startswith("__") or
                       (item.name.startswith("_") and root not in project_roots and item.name != "annotations")
                       for item in node.names):
                    raise ValueError(f"{name}:{node.lineno} 禁止导入私有/反射入口")
            elif isinstance(node, ast.Name):
                if node.id in FORBIDDEN_NAMES or (node.id.startswith("__") and node.id not in {"__name__", "__doc__"}):
                    raise ValueError(f"{name}:{node.lineno} 危险名称 {node.id}")
            elif isinstance(node, ast.Attribute):
                dict_setitem = (node.attr == "__setitem__" and isinstance(node.value, ast.Name)
                                and node.value.id == "dict")
                private_external = node.attr.startswith("_") and not (
                    isinstance(node.value, ast.Name) and node.value.id in {"self", "cls"}
                    and not node.attr.startswith("__")) and not dict_setitem
                regex_compile = node.attr == "compile" and isinstance(node.value, ast.Name) and node.value.id == "re"
                if (node.attr in FORBIDDEN_ATTRIBUTES and not regex_compile) or private_external:
                    raise ValueError(f"{name}:{node.lineno} 危险属性 {node.attr}")
        compile(tree, name, "exec", dont_inherit=True)
    return {"passed": True, "files": len(files), "checks": len(checks), "compiled": True}


class CappedOutput(io.StringIO):
    def write(self, value):
        available = max(0, 16000 - self.tell())
        super().write(value[:available])
        return len(value)


def _install_audit(root):
    """限制读取到运行目录和解释器依赖目录；禁止外部写入、网络及子进程。"""
    root = root.resolve()
    readable = [root, Path(sys.base_prefix).resolve() / "Lib", Path(sys.base_prefix).resolve() / "DLLs",
                Path(sys.prefix).resolve() / "Lib", Path(sys.executable).resolve(), Path(__file__).resolve()]
    stdlib = Path(os.__file__).resolve().parent

    def allowed_path(value, write=False):
        if isinstance(value, int):
            return value in {0, 1, 2}
        try:
            path = Path(os.fsdecode(value)).resolve()
        except (ValueError, TypeError, OSError):
            return False
        return path.is_relative_to(root) if write else any(path.is_relative_to(base) for base in readable)

    def internal_socketpair(address):
        # Windows asyncio 的自唤醒管道可能使用 loopback socketpair。
        # 仅 socket.py 的 socketpair 初始化栈可例外；业务 open_connection 仍被拒绝。
        if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1", "localhost"}:
            return False
        frame = sys._getframe(1)
        while frame:
            if frame.f_code.co_name in {"socketpair", "_fallback_socketpair"} and Path(frame.f_code.co_filename).resolve() == stdlib / "socket.py":
                return True
            frame = frame.f_back
        return False

    def hook(event, args):
        if event == "open":
            path, mode, flags = args
            writing = bool(isinstance(mode, str) and any(c in mode for c in "wax+")) or bool(
                isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            if not allowed_path(path, writing):
                raise PermissionError("执行防护：拒绝运行目录外写入或非依赖目录读取")
        elif event in {"socket.connect", "socket.bind"}:
            if not internal_socketpair(args[1]):
                raise PermissionError("执行防护：禁止网络连接与监听")
        elif event.startswith("socket.") and event not in {"socket.__new__"}:
            raise PermissionError("执行防护：禁止网络解析与访问")
        elif event.startswith(("subprocess.", "ctypes.", "winreg.")) or event in {
                "os.system", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn", "os.exec", "os.startfile"}:
            raise PermissionError("执行防护：禁止外部进程或系统配置访问")
        elif event in {"os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.truncate", "os.utime"}:
            if not allowed_path(args[0], True):
                raise PermissionError("执行防护：禁止修改运行目录外文件")
        elif event in {"os.rename", "os.link", "os.symlink"}:
            raise PermissionError("执行防护：禁止链接和重命名")
        elif event in {"os.listdir", "os.scandir"}:
            if not allowed_path(args[0] if args else "."):
                raise PermissionError("执行防护：禁止枚举敏感目录")

    sys.addaudithook(hook)


def _child(request_path, result_path):
    request = json.loads(request_path.read_text(encoding="utf-8"))
    root = request_path.parent.resolve()
    files, name, code = request["files"], request["name"], request["code"]
    audit_sources(files, {name: code})
    # 预加载受信任标准库及运行库；模型源码此时仍未导入。
    import asyncio
    import calendar
    import collections
    import copy
    import csv
    import dataclasses
    import datetime
    import decimal
    import enum
    import fractions
    import functools
    import heapq
    import itertools
    import math
    import re
    import statistics
    import string
    import typing
    import unicodedata
    import zoneinfo
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root))
    os.chdir(root)
    result = {"name": name, "passed": False, "details": ""}
    stdout, stderr = CappedOutput(), CappedOutput()
    _install_audit(root)
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            namespace = {"__name__": "__business_check__"}
            exec(compile(code, f"<check:{name}>", "exec"), namespace, namespace)
        result["passed"] = True
    except BaseException as exc:
        result.update(error_type=type(exc).__name__, details=str(exc)[:2000],
                      traceback="".join(traceback.format_exception(exc))[-6000:])
    result.update(stdout=stdout.getvalue(), stderr=stderr.getvalue())
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def run_checks(files, checks, timeout=20):
    """每条断言独立子进程和命名空间，默认20秒；不执行未通过AST审计的源码。"""
    if not checks or not all(isinstance(k, str) and isinstance(v, str) for k, v in checks.items()):
        return {"passed": False, "audit": {"passed": False, "error": "业务断言必须非空"}, "checks": []}
    try:
        audit = audit_sources(files, checks)
    except (ValueError, SyntaxError, TypeError) as exc:
        return {"passed": False, "audit": {"passed": False, "error": str(exc)}, "checks": []}
    results = []
    for name, code in checks.items():
        with tempfile.TemporaryDirectory(prefix="generation-business-check-") as directory:
            root = Path(directory)
            for path, content in files.items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="")
            request, output = root / "request.json", root / "result.json"
            request.write_text(json.dumps({"files": files, "name": name, "code": code}, ensure_ascii=False), encoding="utf-8")
            environment = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"}}
            environment.update(TEMP=str(root), TMP=str(root))
            try:
                process = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                    "--child", str(request), str(output)], cwd=root, env=environment,
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
                if output.exists():
                    item = json.loads(output.read_text(encoding="utf-8"))
                    if process.returncode:
                        item.update(passed=False, process_exit=process.returncode)
                else:
                    item = {"name": name, "passed": False, "error_type": "ChildProcessError",
                            "details": process.stderr[-4000:], "process_exit": process.returncode}
            except subprocess.TimeoutExpired:
                item = {"name": name, "passed": False, "error_type": "TimeoutExpired", "details": f"超过{timeout}秒，子进程已终止"}
            results.append(item)
    protection_failed = any(item.get("error_type") == "PermissionError" and "执行防护" in item.get("details", "") for item in results)
    return {"passed": all(item["passed"] for item in results), "audit": audit, "checks": results,
            "failure_kind": "execution_protection" if protection_failed else "business_assertion_or_execution" if any(not item["passed"] for item in results) else "",
            "protection": "AST白名单、独立子进程、审计hook和超时；不是操作系统沙箱"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", nargs=2, metavar=("REQUEST", "RESULT"), required=True)
    arguments = parser.parse_args()
    _child(*map(Path, arguments.child))
