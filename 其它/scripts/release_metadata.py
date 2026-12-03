"""Derive release names from application metadata without importing the application."""

import ast
import json
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[2]
OTHER = ROOT / "其它"


def _constants(path: Path) -> dict:
    values = {}
    for node in ast.parse(path.read_text(encoding="utf-8-sig")).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values[target.id] = node.value.value
    return values


def metadata() -> dict:
    """Reject inconsistent release versions before constructing any output paths."""
    app = _constants(ROOT / "后端功能/reviewdesk/workbench.py")
    version, build_id = app["APP_VERSION"], app["BUILD_ID"]
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version)
    if not match or not isinstance(build_id, str) or not re.fullmatch(r"\d{8}\.\d+", build_id):
        raise ValueError("Release packaging requires a stable x.y.z version and dated build identifier.")
    package = json.loads((ROOT / "前端功能/web/package.json").read_text(encoding="utf-8-sig"))
    lock = json.loads((ROOT / "前端功能/web/package-lock.json").read_text(encoding="utf-8-sig"))
    versions = [package["version"], lock["version"], lock["packages"][""]["version"],
                _constants(ROOT / "后端功能/reviewdesk/__init__.py")["__version__"],
                tomllib.loads((OTHER / "pyproject.toml").read_text(encoding="utf-8-sig"))["project"]["version"]]
    if any(value != version for value in versions):
        raise ValueError("Backend, Python package and frontend release versions disagree.")
    major, minor, patch = match.groups()
    # Preserve historical v06/v061 names without making 0.61.0 collide with 0.6.1.
    directory = ("v" + version if len(major) > 1 or len(minor) > 1
                 else "v" + major + minor + (patch if patch != "0" else ""))
    return {"version": version, "build_id": build_id, "directory": directory, "tag": directory,
            "prefix": f"ReviewDeskReading-{version}", "lock_file": f"requirements-{directory}-lock.txt"}


if __name__ == "__main__":
    print(json.dumps(metadata(), ensure_ascii=False))
