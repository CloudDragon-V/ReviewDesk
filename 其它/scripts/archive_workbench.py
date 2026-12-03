"""Archive v0.6 with the established Reading artifacts and explicit source allowlists."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import marshal
import re
import sys
import zipfile

from release_metadata import metadata

ROOT = Path(__file__).resolve().parents[2]
OTHER = ROOT / "其它"
RELEASE = OTHER / "安装包"
RELEASE_INFO = metadata()
VERSION, TAG = RELEASE_INFO["version"], RELEASE_INFO["tag"]
RUNTIME = OTHER / "运行文件" / RELEASE_INFO["directory"]
PREFIX = RELEASE_INFO["prefix"]
BUNDLE_ITEMS = {"ReviewDeskReading.exe", "_internal", "需求规则目录", "LICENSE", "README.md", "WORKBENCH_THIRD_PARTY_NOTICES.md"}
FISHING_ART_SOURCE = "前端功能/web/src/assets/fishing"
FISHING_ART_NAMES = ("pond-dawn.png", "held-rod.png", "catch-atlas.png", "relic-atlas.png")
FISHING_AUDIO_NAMES = ("creek-reverie.wav",)
FISHING_MEDIA_NAMES = (*FISHING_ART_NAMES, *FISHING_AUDIO_NAMES)
EXCLUDED_DIRECTORIES = {
    "node_modules", ".venv", ".tools", ".idea", ".git", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".vite-temp", ".cache", "安装包", "运行文件", "构建缓存", "manuals", "userdata",
}
EXCLUDED_NAMES = {".env", "key.json", "keys.json", "credentials.json", "secrets.json", "settings.json",
                  "workbench-instance.json", "workbench.lock"}
CERTIFI_CA_PATH = "ReviewDeskReading/_internal/certifi/cacert.pem"
SOURCE_METADATA = ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "WORKBENCH_THIRD_PARTY_NOTICES.md",
                   "pyproject.toml", "requirements.txt", "requirements-build.txt", ".gitignore",
                   "requirements-v02-lock.txt", "requirements-v03-lock.txt", "requirements-v04-lock.txt", "requirements-v041-lock.txt", "requirements-v05-lock.txt", "requirements-v051-lock.txt", "requirements-v052-lock.txt", "requirements-v053-lock.txt", "requirements-v054-lock.txt", "requirements-v055-lock.txt", "requirements-v056-lock.txt", "requirements-v057-lock.txt",
                   "requirements-v058-lock.txt", "requirements-v059-lock.txt", "requirements-v0510-lock.txt", "requirements-v0511-lock.txt",
                   "requirements-v0512-lock.txt", "requirements-v0513-lock.txt", "requirements-v06-lock.txt", "requirements-classic.txt", "requirements-dev.txt",
                   "AGENTS.md", "IMPLEMENTATION_CONTRACT.md", "目录说明.md", RELEASE_INFO["lock_file"])
SOURCE_FOLDERS = {
    "前端功能": {".py", ".pyi", ".md", ".txt", ".json", ".vue", ".js", ".mjs", ".cjs", ".css",
                 ".html", ".qss", ".svg", ".png", ".webp", ".jpg", ".jpeg", ".wav", ".ico", ".cmd", ".bat"},
    "后端功能": {".py", ".pyi", ".md", ".txt", ".json"},
    "其它/scripts": {".py", ".ps1", ".cmd", ".bat", ".md"},
    "其它/tests": {".py", ".json", ".txt", ".md"},
    "其它/packaging": {".iss", ".md"},
    "其它/licenses-workbench": None,
    "其它/需求规则目录": {".md", ".txt", ".json"},
    "其它/示例说明书": {".md", ".txt"},
}


def plain_path(path: Path, root: Path) -> bool:
    """Reject links and Windows junctions on every path component inside the source root."""
    return all(not candidate.is_symlink() and not candidate.is_junction()
               for candidate in (path, *path.parents) if candidate.is_relative_to(root))


def allowed(path: Path, root: Path, suffixes: set[str] | None = None) -> bool:
    """Only package in-workspace plain files, never environments or user state."""
    relative = path.relative_to(root)
    return (path.is_file() and plain_path(path, root) and path.resolve().is_relative_to(root)
            and not EXCLUDED_DIRECTORIES.intersection(relative.parts)
            and path.name.casefold() not in EXCLUDED_NAMES and not path.name.casefold().startswith(".env.")
            and path.suffix.casefold() not in {".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".log", ".pyc", ".key", ".spec"}
            and (path.suffix.casefold() != ".pem" or relative.as_posix() in {CERTIFI_CA_PATH, CERTIFI_CA_PATH.removeprefix('ReviewDeskReading/')})
            and (suffixes is None or path.suffix.casefold() in suffixes))


def source_paths(root: Path = ROOT) -> list[Path]:
    """Walk a narrow allowlist, pruning node_modules before recursion."""
    root = root.resolve()
    candidates = {root / "其它" / name for name in SOURCE_METADATA}
    candidates.update(path for path in (root / "其它").glob("requirements-v*-lock.txt")
                      if re.fullmatch(r"requirements-v\d+(?:\.\d+)*-lock\.txt", path.name))
    candidates.update((root / "README.md", root / ".gitignore"))
    for folder, suffixes in SOURCE_FOLDERS.items():
        if not plain_path(root / folder, root):
            continue
        for directory, children, filenames in os.walk(root / folder, followlinks=False):
            children[:] = [name for name in children if name not in EXCLUDED_DIRECTORIES
                           and not (Path(directory) / name).is_symlink()
                           and not (Path(directory) / name).is_junction()]
            for filename in filenames:
                path = Path(directory) / filename
                if allowed(path, root, suffixes):
                    candidates.add(path)
    # Distribute reproducible tasks, scripts and licensed source, separate from live runs or student responses.
    evaluation = root / "其它/evaluation/v04"
    candidates.update(evaluation / name for name in ("README.md", "sources.json", "sources.zip",
                      "PROTOCOL.json", "COMMITMENT.json", "development.json",
                      "sealed/holdout.json", "sealed/human_cases.json", "trial_template.html"))
    candidates.update(evaluation.glob("*.py"))
    # Only these frozen experiment inputs/results belong to the source release.
    # Never recursively traverse evaluation: new paid-run ledgers and local UI data are private evidence.
    evaluation_v05 = root / "其它/evaluation/v05"
    candidates.update(evaluation_v05 / name for name in (
        "README.md", "cases.json", "freeze_manifest.json", "results.json", "results.txt",
        "human_candidate_packet.json", "human_candidate_template.json", "human_review_mapping.json",
        "human_review_packet.json", "human_review_protocol.txt", "human_review_template.json"))
    evidence = root / "其它/verification"
    candidates.update(evidence / name for name in ("0.4验收与实验说明.md", "v04-final-test-summary.txt",
                      "v4-ui/v4-results.json", "v04-bundle-inspection.json", "v04-installer-verification.json",
                      "v04-packaged-rag.json"))
    candidates.update(evidence / name for name in ("0.5验收与实验说明.md", "v05-release-python-tests.txt",
                      "v05-release-frontend-tests.txt", "v05-bundle-inspection.json", "v05-installer-verification.json",
                      "v05-upgrade-verification.json", "v05-ui/v5-results.json",
                      "v05-frozen-ui/frozen-browser-validation.json", "v05-supplemental-python-tests-r2.txt",
                      "v05-final-summary.json"))
    candidates.update(evidence / name for name in ("v051-release-python-tests.txt", "v051-release-frontend-tests.txt",
                      "v051-bundle-inspection.json", "v051-installer-verification.json",
                      "v051-import-verification.json", "v051-import-boundary-tests.txt",
                      "v051-application-changes.diff"))
    candidates.update(evidence / name for name in ("v052-release-python-tests.txt", "v052-release-frontend-tests.txt",
                      "v052-bundle-inspection.json", "v052-installer-verification.json",
                      "v052-inventree-import.json", "v052-build-import-verification.json",
                      "v052-application-changes.diff"))
    candidates.update(evidence / name for name in (
        "v053-release-python-tests.txt", "v053-release-frontend-tests.txt",
        "v053-bundle-inspection.json", "v053-installer-verification.json",
        "v053-live-validation.json", "v053-application-changes.diff",
        "v053-backend-final-copy-tests.txt", "v053-performance-ui.png"))
    candidates.update(evidence / name for name in (
        "v054-release-python-tests.txt", "v054-release-frontend-tests.txt",
        "v054-bundle-inspection.json", "v054-installer-verification.json",
        "v054-layout-validation.json", "v054-layout-workspace.jpg"))
    candidates.update(evidence / name for name in (
        "v055-release-python-tests.txt", "v055-release-frontend-tests.txt",
        "v055-bundle-inspection.json", "v055-installer-verification.json",
        "v055-layout-validation.json", "v055-layout-workspace.jpg"))
    candidates.update(evidence / name for name in (
        "v056-release-python-tests.txt", "v056-release-frontend-tests.txt",
        "v056-bundle-inspection.json", "v056-installer-verification.json",
        "v056-layout-validation.json", "v056-layout-workspace.jpg", "v056-focus-workspace.jpg"))
    candidates.update(evidence / name for name in (
        "v057-release-python-tests.txt", "v057-release-frontend-tests.txt",
        "v057-bundle-inspection.json", "v057-installer-verification.json",
        "v057-gpt-validation.json", "v057-gpt-settings.jpg", "v057-gpt-preview.jpg",
        "v057-gpt-regression-tests.txt"))
    candidates.update(evidence / name for name in (
        "v058-release-python-tests.txt", "v058-release-frontend-tests.txt",
        "v058-bundle-inspection.json", "v058-installer-verification.json",
        "v058-editor-validation.json", "v058-editor-workspace.jpg", "v058-editor-blank.jpg",
        "v058-job-completion-regression.txt", "v058-ui-server.py", "v058-seed-ui.py",
        "v058-validate-editor-state.py"))
    candidates.update(evidence / name for name in (
        "v059-release-python-tests.txt", "v059-release-frontend-tests.txt",
        "v059-bundle-inspection.json", "v059-installer-verification.json"))
    candidates.update(evidence / name for name in (
        "v0510-release-python-tests.txt", "v0510-release-frontend-tests.txt",
        "v0510-bundle-inspection.json", "v0510-installer-verification.json",
        "v0510-real-lab-journal.json", "v0510-journal-workspace.jpg",
        "v0511-release-python-tests.txt", "v0511-release-frontend-tests.txt",
        "v0511-bundle-inspection.json", "v0511-installer-verification.json", "v0511-tab-add.jpg"))
    candidates.update(evidence / name for name in (
        "v0512-release-python-tests.txt", "v0512-release-frontend-tests.txt",
        "v0512-bundle-inspection.json", "v0512-installer-verification.json",
        "v0512-code-chat.jpg", "v0512-chat-browser.json"))
    candidates.update(evidence / name for name in (
        "v0513-release-python-tests.txt", "v0513-release-frontend-tests.txt",
        "v0513-bundle-inspection.json", "v0513-installer-verification.json",
        "v0513-chat-browser.json", "v0513-stream-chat.jpg"))
    candidates.update(evidence / name for name in (
        "v06-release-python-tests.txt", "v06-release-frontend-tests.txt", "v06-bundle-inspection.json",
        "v06-runtime-verification.json", "v06-installer-verification.json", "v06-ui-validation.json"))
    candidates.update(evidence / f"{TAG}-{name}" for name in (
        "release-python-tests.txt", "release-frontend-tests.txt", "bundle-inspection.json",
        "runtime-verification.json", "installer-verification.json", "ui-validation.json", "build-inputs.json"))
    return sorted(path for path in candidates if allowed(path, root) and path.stat().st_size <= 12 * 1024 * 1024)


def write_archive(target: Path, paths: list[Path], base: Path, prefix: str = "") -> int:
    """Write selected files without following filesystem links."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in paths:
            archive.write(path, prefix + path.relative_to(base).as_posix())
    return len(paths)


def portable_paths(bundle: Path = RUNTIME) -> list[Path]:
    """Package only the current flat payload; never include the preserved nested old version."""
    bundle = bundle.resolve()
    paths = []
    for name in sorted(BUNDLE_ITEMS):
        target = bundle / name
        if target.is_symlink() or target.is_junction():
            raise RuntimeError("Portable payload contains a filesystem link.")
        if not target.exists():
            raise RuntimeError(f"Required portable payload is missing: {name}")
        for path in ([target] if target.is_file() else target.rglob("*")):
            if path.is_symlink() or path.is_junction():
                raise RuntimeError("Portable payload contains a filesystem link.")
            if path.is_file():
                if not allowed(path, bundle):
                    raise RuntimeError(f"Portable payload contains forbidden state: {path.name}")
                paths.append(path)
    return sorted(paths)


def credential_bytes() -> tuple[bytes, ...]:
    """Read provider credentials into memory only; never print or persist them."""
    sys.path.insert(0, str(ROOT / "后端功能"))
    from reviewdesk.storage import CredentialStore
    keys = [CredentialStore(target).get_key() for target in ("ReviewDesk/DeepSeek", "ReviewDesk/OpenAI")]
    return tuple(key.encode("utf-8") for key in keys if key)


def generic_secret_hits(data: bytes) -> int:
    """Count high-confidence token/key forms without returning matched values."""
    patterns = (
        rb"(?<![A-Za-z0-9_-])sk-(?:proj-)?[A-Za-z0-9_-]{32,200}",
        rb"(?<![A-Za-z0-9_])(?:ghp_|gho_|ghu_|ghs_|ghr_)[A-Za-z0-9]{36,255}",
        rb"(?<![A-Z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])",
    )
    # Decode UTF-16 representations too; exact known-key scanning additionally
    # checks escaped JSON. Low-diversity dummy fixture keys are not credentials.
    payloads = [data]
    if b"\x00" in data:
        payloads += [data.decode(encoding, errors="ignore").encode("utf-8")
                     for encoding in ("utf-16-le", "utf-16-be")]
    for payload in payloads:
        if any(len(set(match.group())) >= 12 for pattern in patterns
               for match in re.finditer(pattern, payload)):
            return 1
        if re.search(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----\s+[A-Za-z0-9+/=\r\n]{64,}", payload):
            return 1
    return 0


def credential_hits(data: bytes, key: bytes | tuple[bytes, ...]) -> int:
    """Recognize plain UTF-8/UTF-16 and escaped JSON without reporting any value."""
    if not key:
        return generic_secret_hits(data)
    for value in (key,) if isinstance(key, bytes) else key:
        text = value.decode("utf-8")
        alternatives = (value, text.encode("utf-16-le"), text.encode("utf-16-be"),
                        "".join(f"\\u{ord(character):04x}" for character in text).encode("ascii"))
        if any(encoded in data for encoded in alternatives):
            return 1
    return generic_secret_hits(data)


def embedded_credential_scan(executable: Path, key: bytes) -> dict:
    """Inspect decompressed application bytecode as well as raw executable bytes."""
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(executable))
    pyz = archive.open_embedded_archive(next(name for name in archive.toc if name.endswith(".pyz")))
    modules = [name for name in pyz.toc if name == "reviewdesk" or name.startswith("reviewdesk.")]
    hits = sum(credential_hits(marshal.dumps(pyz.extract(name)), key) for name in modules)
    if "workbench" in archive.toc:
        hits += credential_hits(archive.extract("workbench"), key)
    return {"embedded_application_modules_checked": len(modules) + 1, "embedded_credential_hits": hits}


def preflight_credential_scan(source: list[Path], portable: list[Path], executable: Path) -> dict:
    """Stop before packaging if the supplied user credential appears in any artifact."""
    key = credential_bytes()
    paths = sorted(set(source + portable))
    raw_hits = sum(credential_hits(path.read_bytes(), key) for path in paths)
    embedded = embedded_credential_scan(executable, key)
    result = {"credential_available": bool(key),
              "scan_mode": "exact-current-key-and-high-confidence-patterns" if key else "high-confidence-patterns-no-stored-key",
              "files_checked": len(paths), "credential_hits": raw_hits,
              **embedded, "api_called": False}
    if raw_hits or embedded["embedded_credential_hits"]:
        raise RuntimeError(f"凭据扫描拒绝打包；文件命中数={raw_hits}，内嵌模块命中数={embedded['embedded_credential_hits']}。")
    return result


def main() -> None:
    """Always package portable files; include source only when explicitly requested."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true", help="Also create source archive after documentation/evaluation freeze.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--check-secrets", action="store_true", help="Only scan source/bundle and embedded modules; create no archives.")
    parser.add_argument("--bundle", type=Path, default=RUNTIME, help="Use a staged flat payload before publishing.")
    arguments = parser.parse_args()
    source = source_paths()
    if arguments.dry_run:
        print(json.dumps({"source_count": len(source), "files": [path.relative_to(ROOT).as_posix() for path in source]},
                         ensure_ascii=False, indent=2))
        return
    bundle = arguments.bundle.resolve()
    if not (bundle / "ReviewDeskReading.exe").is_file():
        raise SystemExit("Build ReviewDeskReading.exe before creating a portable archive.")
    RELEASE.mkdir(parents=True, exist_ok=True)
    portable = portable_paths(bundle)
    scan = preflight_credential_scan(source, portable, bundle / "ReviewDeskReading.exe")
    (OTHER / "verification" / f"{TAG}-prearchive-secret-scan.json").write_text(
        json.dumps(scan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if arguments.check_secrets:
        print(json.dumps(scan, ensure_ascii=False, indent=2))
        return
    previous = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in RELEASE.glob("*") if path.is_file() and path.suffix in {".exe", ".zip"}
                and not path.name.startswith(PREFIX)}
    if any((RELEASE / f"{PREFIX}-{suffix}").exists() for suffix in ("Portable-win-x64.zip", "Source.zip", "SHA256SUMS.txt")):
        raise RuntimeError("This version already has release archives. Increment the version; prior artifacts are retained.")
    portable_count = write_archive(RELEASE / f"{PREFIX}-Portable-win-x64.zip", portable, bundle, "ReviewDeskReading/")
    source_count = write_archive(RELEASE / f"{PREFIX}-Source.zip", source, ROOT) if arguments.source else None
    rows = [hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name
            for path in sorted(RELEASE.glob(PREFIX + "*")) if path.suffix in {".exe", ".zip"}]
    (RELEASE / f"{PREFIX}-SHA256SUMS.txt").write_text("\n".join(rows) + "\n", encoding="ascii")
    all_rows = [hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name
                for path in sorted(RELEASE.glob("*")) if path.is_file() and path.suffix in {".exe", ".zip"}]
    # Keep historical manifests untouched; each release has its own manifest.
    if any(hashlib.sha256((RELEASE / name).read_bytes()).hexdigest() != digest for name, digest in previous.items()):
        raise RuntimeError("An existing legacy artifact changed during packaging; release verification stopped.")
    print(json.dumps({"portable_files": portable_count, "source_files": source_count, "checksums": rows,
                      "release_files_hashed": len(all_rows), "checksum_manifest": f"{PREFIX}-SHA256SUMS.txt",
                      "legacy_artifacts_preserved": len(previous),
                      "credential_scan": scan}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
