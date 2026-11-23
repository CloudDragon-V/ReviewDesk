"""Run the v0.5 browser workflow against an isolated frozen Windows executable, without a model."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import urllib.request

from v5_browser_server import ROOT, make_repository


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    executable = args.executable.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    node = shutil.which("node")
    git = shutil.which("git")
    if not node or not git:
        raise RuntimeError("Browser verification requires Node and Git in the test-driver environment.")
    with tempfile.TemporaryDirectory(prefix="reviewdesk-v05-frozen-browser-") as temporary:
        directory = Path(temporary)
        fixture = make_repository(directory)
        fixture_path = directory / "fixture.json"
        fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
        data = directory / "userdata"
        system = Path(os.environ["SystemRoot"])
        child_environment = {**os.environ, "PATH": os.pathsep.join([str(Path(git).parent), str(system / "System32"), str(system)]),
                             "PYTHONPATH": "C:/ReviewDesk-No-Python"}
        child_environment.pop("PYTHONHOME", None)
        with (output / "frozen-process.log").open("wb") as log:
            process = subprocess.Popen([str(executable), "--no-browser", "--data-dir", str(data)], env=child_environment,
                                       stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            url = token = None
            try:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(f"Frozen process exited before startup: {process.returncode}")
                    try:
                        instance = json.loads((data / "workbench-instance.json").read_text("utf-8"))
                        url = f"http://127.0.0.1:{instance['port']}"
                        with urllib.request.urlopen(url + "/api/bootstrap", timeout=2) as response:
                            bootstrap = json.load(response)
                        token = bootstrap["token"]
                        break
                    except (OSError, ValueError, KeyError):
                        time.sleep(.1)
                if not token:
                    raise RuntimeError("Frozen process did not expose its isolated loopback service.")
                if bootstrap["version"] != "0.5.0":
                    raise RuntimeError(f"Unexpected version: {bootstrap['version']}")
                subprocess.run([node, str(ROOT / "前端功能/web/tests/v5-browser-smoke.cjs")], check=True, timeout=240,
                               env={**os.environ, "REVIEWDESK_TEST_URL": url, "REVIEWDESK_TEST_FIXTURE": str(fixture_path),
                                    "REVIEWDESK_TEST_OUTPUT": str(output), "REVIEWDESK_TEST_MODEL_FIXTURE": "0"})
                assert not Path(fixture["sentinel"]).exists()
                result = json.loads((output / "v5-results.json").read_text("utf-8"))
                result.update(frozen_executable=str(executable), executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                              application_version=bootstrap["version"], application_build=bootstrap.get("build_id"),
                              isolated_userdata=True, frozen_child_python_path_unavailable=True, git_on_test_host=True)
                (output / "frozen-browser-validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                print("V5_FROZEN_BROWSER_OK; actual frozen service; isolated Git/SQLite; no model requests")
            finally:
                if url and token and process.poll() is None:
                    try:
                        request = urllib.request.Request(url + "/api/shutdown", b"{}", headers={"Content-Type": "application/json", "X-ReviewDesk-Token": token})
                        urllib.request.urlopen(request, timeout=5).close()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


if __name__ == "__main__":
    main()
