"""Verify the final frozen bundle against current source without calling an API."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import marshal
from pathlib import Path
import types

import certifi
from PyInstaller.archive.readers import CArchiveReader

from archive_workbench import (
    ROOT, OTHER, RUNTIME, TAG, FISHING_ART_SOURCE, FISHING_ART_NAMES, FISHING_MEDIA_NAMES,
    credential_bytes, credential_hits, embedded_credential_scan, portable_paths,
)
from collect_workbench_licenses import PYTHON_RUNTIME
from prepare_standalone_python import PTH_TEXT


def normalize(code: types.CodeType) -> types.CodeType:
    """Ignore absolute compilation paths while comparing every nested code object."""
    return code.replace(co_filename="", co_consts=tuple(
        normalize(value) if isinstance(value, types.CodeType) else value for value in code.co_consts))


def main() -> None:
    """Inspect modules, licenses, bundled resources and exact credential absence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, default=RUNTIME)
    parser.add_argument('--report', type=Path, default=OTHER / 'verification' / f'{TAG}-bundle-inspection.json')
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    executable = bundle / "ReviewDeskReading.exe"
    archive = CArchiveReader(str(executable))
    pyz = archive.open_embedded_archive(next(name for name in archive.toc if name.endswith(".pyz")))
    checks = {}
    for module in sorted(name for name in pyz.toc if name == "reviewdesk" or name.startswith("reviewdesk.")):
        source = ROOT / "后端功能" / ("reviewdesk/__init__.py" if module == "reviewdesk" else module.replace(".", "/") + ".py")
        checks[module] = normalize(pyz.extract(module)) == normalize(compile(source.read_bytes(), str(source), "exec", dont_inherit=True))
    entry = ROOT / "前端功能" / "workbench.py"
    checks["entry:workbench.py"] = normalize(marshal.loads(archive.extract("workbench"))) == normalize(
        compile(entry.read_bytes(), str(entry), "exec", dont_inherit=True))
    files = portable_paths(bundle)
    key = credential_bytes()
    inventory = json.loads((bundle / "_internal" / "licenses" / "inventory.json").read_text(encoding="utf-8"))
    source_web = ROOT / "前端功能" / "web" / "dist"
    bundled_web = bundle / "_internal" / "web"
    web_hashes = {path.relative_to(source_web).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in source_web.rglob("*") if path.is_file()}
    bundled_web_hashes = {path.relative_to(bundled_web).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                          for path in bundled_web.rglob("*") if path.is_file()}
    fishing_art_hashes = {name: hashlib.sha256((ROOT / FISHING_ART_SOURCE / name).read_bytes()).hexdigest()
                         for name in FISHING_ART_NAMES}
    fishing_media_hashes = {name: hashlib.sha256((ROOT / FISHING_ART_SOURCE / name).read_bytes()).hexdigest()
                           for name in FISHING_MEDIA_NAMES}
    runtime_licenses = {item["name"] for item in inventory if item["ecosystem"] == "python"}
    npm_licenses = {item["name"] for item in inventory if item["ecosystem"] == "npm"}
    required_modules = {"reviewdesk.review_workflow", "reviewdesk.review_store", "reviewdesk.ruff_adapter",
                        "reviewdesk.ty_adapter", "reviewdesk.generation_checks",
                        "reviewdesk.project_sources", "reviewdesk.knowledge", "reviewdesk.query_rewrite", "reviewdesk.web_api",
                        "reviewdesk.quality_dimensions", "reviewdesk.production_store", "reviewdesk.production_workflow", "reviewdesk.git_review",
                        "reviewdesk.benchmark_comparison", "reviewdesk.providers", "reviewdesk.openai_api", "reviewdesk.editor_workflow",
                        "reviewdesk.review_journal", "reviewdesk.lab_evidence", "reviewdesk.windows_trash",
                        "reviewdesk.editor_chat", "reviewdesk.chat_stream"}
    required_modules.update({"httpx", "httpcore", "certifi", "httpcore._backends.anyio"})
    required_modules.update({"reviewdesk.intent_precompile", "reviewdesk.generation_workflow", "reviewdesk.source_write_guard",
                             "reviewdesk.execution_workflow", "reviewdesk.runtime_process"})
    ruff = bundle / "_internal" / "tools" / "ruff.exe"
    ty = ruff.with_name("ty.exe")
    installed_ty = OTHER / ".venv" / "Scripts" / "ty.exe"
    installed_ruff = OTHER / ".venv" / "Scripts" / "ruff.exe"
    runtime = bundle / '_internal' / 'python-runtime'
    runtime_manifest = json.loads((runtime / 'runtime-manifest.json').read_text(encoding='utf-8'))
    runtime_hashes = {path.relative_to(runtime).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                      for path in runtime.rglob('*') if path.is_file() and path.name != 'runtime-manifest.json'}
    guides = OTHER / '需求规则目录'
    guide_names = sorted(path.name for path in guides.glob('*.md'))
    result = {
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "source_modules_match_current_files": checks,
        "all_current_modules_match": all(checks.values()),
        "required_modules_bundled": required_modules.issubset(pyz.toc),
        "bundled_public_ca_matches": (bundle / '_internal' / 'certifi' / 'cacert.pem').read_bytes() == Path(certifi.where()).read_bytes(),
        "standalone_runtime_matches": runtime_hashes == runtime_manifest['files'],
        "standalone_runtime_isolated": (runtime / 'python314._pth').read_text(encoding='utf-8') == PTH_TEXT,
        "runtime_guides_match_source": bool(guide_names) and all((bundle / '需求规则目录' / name).read_bytes() == (guides / name).read_bytes() for name in guide_names),
        "frontend_hashes": web_hashes,
        "frontend_matches_current_dist": bool(web_hashes) and web_hashes == bundled_web_hashes,
        "generated_fishing_art_hashes": fishing_art_hashes,
        "generated_fishing_art_bundled_original": all(digest in bundled_web_hashes.values()
                                                     for digest in fishing_art_hashes.values()),
        "fishing_media_hashes": fishing_media_hashes,
        "fishing_media_bundled_original": all(digest in bundled_web_hashes.values()
                                              for digest in fishing_media_hashes.values()),
        "ty_binary_matches_installed": ty.is_file() and installed_ty.is_file()
            and hashlib.sha256(ty.read_bytes()).digest() == hashlib.sha256(installed_ty.read_bytes()).digest(),
        "ruff_binary_matches_installed": ruff.is_file() and installed_ruff.is_file()
            and hashlib.sha256(ruff.read_bytes()).digest() == hashlib.sha256(installed_ruff.read_bytes()).digest(),
        "runtime_licenses_complete": set(PYTHON_RUNTIME).issubset(runtime_licenses)
            and {"vue", "markdown-it", "@codemirror/view", "@codemirror/lang-python", "@codemirror/merge", "@codemirror/lint"}.issubset(npm_licenses)
            and all(item["files"] and all((bundle / "_internal" / "licenses" / name).is_file()
                                         for name in item["files"]) for item in inventory),
        "semantic_notes_bundled": "reviewdesk.semantic_notes" in pyz.toc,
        "manual_output_token_cap_16000": 16000 in pyz.extract("reviewdesk.manual_ai").co_consts,
        "bundled_python": (bundle / "_internal" / "python314.dll").is_file(),
        "qt_modules_absent": not any(name.startswith(("PySide6", "shiboken6", "reviewdesk_ui")) for name in pyz.toc),
        "foreign_icu_absent": not any(path.name.lower().startswith(("icuuc", "icudt", "icuin")) for path in files),
        "node_executable_absent": not any(path.name.lower() == "node.exe" for path in files),
        "credential_hits": sum(credential_hits(path.read_bytes(), key) for path in files),
        "credential_available": bool(key),
        **embedded_credential_scan(executable, key),
        "license_inventory_count": len(inventory),
        "bundle_files": len(files), "bundle_bytes": sum(path.stat().st_size for path in files),
        "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(), "api_called": False,
    }
    required = ("all_current_modules_match", "semantic_notes_bundled", "manual_output_token_cap_16000",
                "bundled_python", "qt_modules_absent", "foreign_icu_absent", "node_executable_absent",
                "required_modules_bundled", "bundled_public_ca_matches", "frontend_matches_current_dist", "ruff_binary_matches_installed", "ty_binary_matches_installed",
                "runtime_licenses_complete", "standalone_runtime_matches", "standalone_runtime_isolated", "runtime_guides_match_source",
                "generated_fishing_art_bundled_original", "fishing_media_bundled_original")
    if (not all(result[field] for field in required) or result["credential_hits"]
            or result["embedded_credential_hits"]):
        raise RuntimeError("Frozen bundle inspection failed; do not release.")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
