"""Build and verify an isolated Windows Python runtime from the local installation."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


OTHER = Path(__file__).resolve().parents[1]
EXCLUDED_PARTS = {"site-packages", "test", "tests", "__pycache__", "ensurepip", "idlelib", "turtledemo"}
RUNTIME_FILES = ("python.exe", "python314.dll", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt")
PTH_TEXT = "# Isolated standard-library runtime; project paths are added by the trusted runner.\npython314.zip\nDLLs\n.\n"
BOOTSTRAP = (
    "import os,runpy,sys; root=os.path.abspath(sys.argv[1]); entry=os.path.join(root,'main.py'); "
    "sys.path[:0]=[os.path.dirname(entry),root]; sys.argv=[entry]; runpy.run_path(entry,run_name='__main__')"
)


def _no_links(path: Path) -> None:
    for candidate in (path, *path.parents):
        if candidate.is_symlink() or candidate.is_junction():
            raise ValueError(f"Filesystem links are not valid runtime inputs or outputs: {candidate}")


def _output_path(path: Path) -> Path:
    """Only write new runtime/evidence artifacts inside this project's other directory."""
    absolute = path.absolute()
    _no_links(absolute)
    if not absolute.resolve().is_relative_to(OTHER.resolve()) or absolute.resolve() == OTHER.resolve():
        raise ValueError("Runtime output must be a child of the project's 其它 directory.")
    return absolute


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stock_files(root: Path):
    for directory, children, names in os.walk(root, followlinks=False):
        children[:] = sorted(name for name in children if name.lower() not in EXCLUDED_PARTS)
        for name in [*children, *names]:
            _no_links(Path(directory) / name)
        for name in sorted(names):
            if Path(name).suffix.lower() not in {".pyc", ".pyo"}:
                yield Path(directory) / name


def prepare_runtime(source: Path, output: Path) -> dict:
    """Copy CPython binaries and package its standard library without site packages."""
    if os.name != "nt" or sys.version_info[:2] != (3, 14):
        raise ValueError("Build this runtime with the project's Windows Python 3.14 interpreter.")
    source = source.absolute()
    _no_links(source)
    output = _output_path(output)
    if output.exists() and any(output.iterdir()):
        raise ValueError("Runtime output is not empty; choose a fresh staging directory.")
    if source.resolve().is_relative_to(output.resolve()) or output.resolve().is_relative_to(source.resolve()):
        raise ValueError("Runtime source and output directories must be independent.")
    for name in RUNTIME_FILES:
        if not (source / name).is_file():
            raise ValueError(f"Required installed Python file is missing: {name}")
        _no_links(source / name)
    output.mkdir(parents=True, exist_ok=True)
    for name in RUNTIME_FILES:
        shutil.copy2(source / name, output / name)
    dlls = output / "DLLs"
    dlls.mkdir()
    for path in sorted((source / "DLLs").iterdir()):
        _no_links(path)
        if path.is_file() and path.suffix.lower() in {".pyd", ".dll"} and not path.stem.lower().startswith(("_test", "_ctypes_test")):
            shutil.copy2(path, dlls / path.name)
    standard_library = source / "Lib"
    with zipfile.ZipFile(output / "python314.zip", "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in _stock_files(standard_library):
            info = zipfile.ZipInfo(path.relative_to(standard_library).as_posix(), (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
    # _tkinter is part of the installed stdlib; preserve its matching Tcl/Tk data.
    if (dlls / "_tkinter.pyd").is_file():
        if not (source / "tcl").is_dir():
            raise ValueError("Installed _tkinter requires its matching Tcl/Tk data directory.")
        for path in _stock_files(source / "tcl"):
            target = output / "tcl" / path.relative_to(source / "tcl")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    (output / "python314._pth").write_text(PTH_TEXT, encoding="utf-8", newline="\n")
    files = sorted(path for path in output.rglob("*") if path.is_file())
    manifest = {
        "format": 1, "python": "3.14", "built_from_local_installation": str(source),
        "stdlib_only": True, "site_imported": False,
        "excluded": sorted(EXCLUDED_PARTS),
        "files": {path.relative_to(output).as_posix(): _sha(path) for path in files},
        "bytes": sum(path.stat().st_size for path in files),
    }
    (output / "runtime-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


FIXTURE_MAIN = '''import csv
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import sqlite3
import ssl
import subprocess
import sys
import urllib.parse
import urllib.request
from helper import answer
from nested.values import increment

rows = list(csv.DictReader(io.StringIO("name,value\\nfixture,41\\n")))
with sqlite3.connect(":memory:") as connection:
    connection.execute("CREATE TABLE value(n INTEGER)")
    connection.execute("INSERT INTO value VALUES (?)", (int(rows[0]["value"]),))
    number = connection.execute("SELECT n FROM value").fetchone()[0]
child = subprocess.run([sys.executable, "-I", "-B", "-u", "-X", "utf8", "-c",
                        "import json,sqlite3,sys; print(json.dumps({'ok': True, 'exe': sys.executable}))"],
                       check=True, capture_output=True, text=True, timeout=15)
with urllib.request.urlopen("data:text/plain,local-fixture-only") as response:
    local_url = response.read().decode("ascii")
checks = {
    "json": json.loads(json.dumps({"value": number}))["value"] == 41,
    "csv": rows[0]["name"] == "fixture", "sqlite3": number == 41,
    "urllib": local_url == "local-fixture-only" and urllib.parse.urlparse("https://example.invalid/a").path == "/a",
    "math": math.isclose(math.sqrt(81), 9), "ssl": isinstance(ssl.create_default_context(), ssl.SSLContext),
    "subprocess": json.loads(child.stdout)["ok"], "multi_file_import": increment(answer()) == 43,
    "isolated": sys.flags.isolated == 1, "no_site": "site" not in sys.modules,
    "no_third_party": all(importlib.util.find_spec(name) is None for name in ("fastapi", "httpx", "pip")),
    "ignored_environment": all("contaminated" not in value for value in sys.path),
}
tcl_library = None
if Path(sys.prefix, "DLLs", "_tkinter.pyd").is_file():
    import tkinter
    tcl = tkinter.Tcl()
    checks["tcl"] = bool(tcl.eval("info patchlevel"))
    tcl_library = str(Path(tcl.eval("info library")).resolve())
    checks["tcl_from_runtime"] = Path(tcl_library).is_relative_to(Path(sys.prefix).resolve())
assert all(checks.values()), checks
print(json.dumps({"checks": checks, "executable": sys.executable, "prefix": sys.prefix,
                  "sys_path": sys.path, "cwd": os.getcwd(), "python_version": sys.version,
                  "child_executable": json.loads(child.stdout)["exe"], "tcl_library": tcl_library}, ensure_ascii=False))
'''


def verify_runtime(runtime: Path, report: Path) -> dict:
    """Run only our fixed fixture under Windows PATH with hostile Python environment values."""
    runtime = runtime.absolute()
    _no_links(runtime)
    report = _output_path(report)
    manifest = json.loads((runtime / "runtime-manifest.json").read_text(encoding="utf-8"))
    for relative, digest in manifest["files"].items():
        target = runtime / relative
        _no_links(target)
        if not target.resolve().is_relative_to(runtime.resolve()) or _sha(target) != digest:
            raise ValueError(f"Standalone runtime integrity mismatch: {relative}")
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    environment = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith(("PYTHON", "_PYI", "VIRTUAL_ENV", "CONDA"))}
    for key in ("TCL_LIBRARY", "TK_LIBRARY"):
        environment.pop(key, None)
    environment.update(PATH=str(system_root / "System32") + os.pathsep + str(system_root),
                       PYTHONHOME=r"C:\ReviewDesk-contaminated-home", PYTHONPATH=r"C:\ReviewDesk-contaminated-path")
    report.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stdlib-fixture-", dir=report.parent) as temporary:
        project = Path(temporary)
        (project / "main.py").write_text(FIXTURE_MAIN, encoding="utf-8")
        (project / "helper.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        (project / "nested").mkdir()
        (project / "nested" / "__init__.py").write_text("", encoding="utf-8")
        (project / "nested" / "values.py").write_text("def increment(value):\n    return value + 1\n", encoding="utf-8")
        command = [str(runtime / "python.exe"), "-I", "-B", "-u", "-X", "utf8", "-c", BOOTSTRAP, str(project)]
        completed = subprocess.run(command, cwd=project, env=environment, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, encoding="utf-8", timeout=45,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if completed.returncode:
            raise RuntimeError("Standalone runtime fixture failed:\n" + completed.stderr[-12000:])
        result = json.loads(completed.stdout)
        if not all(result["checks"].values()):
            raise RuntimeError("Standalone runtime fixture returned an unsuccessful check.")
        for value in (result["executable"], result["prefix"], result["child_executable"]):
            if not Path(value).resolve().is_relative_to(runtime.resolve()):
                raise RuntimeError("Fixture escaped to the host interpreter.")
        for value in result["sys_path"]:
            resolved = Path(value).resolve()
            if not resolved.is_relative_to(runtime.resolve()) and not resolved.is_relative_to(project.resolve()):
                raise RuntimeError("Fixture inherited a non-project, non-runtime module path.")
        if any(project.rglob("__pycache__")):
            raise RuntimeError("The -B fixture unexpectedly wrote a bytecode cache.")
    result.update(verified_at=datetime.now(timezone.utc).isoformat(), runtime=str(runtime),
                  exe_sha256=_sha(runtime / "python.exe"), path=environment["PATH"],
                  no_system_python_path=True, external_network_used=False, other_physical_computer_tested=False)
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(sys.base_prefix))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify-report", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not args.verify_only:
        manifest = prepare_runtime(args.source, args.output)
        print(json.dumps({"runtime": str(args.output), "files": len(manifest["files"]), "bytes": manifest["bytes"]}))
    if args.verify_report:
        result = verify_runtime(args.output, args.verify_report)
        print(json.dumps({"runtime_checks": result["checks"], "report": str(args.verify_report)}, ensure_ascii=False))
    elif args.verify_only:
        parser.error("--verify-only requires --verify-report")


if __name__ == "__main__":
    main()
