"""One bounded import policy for uploaded files and local folder snapshots."""

from collections import Counter
import hashlib
from pathlib import PurePosixPath

from .analysis import (
    MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, PYTHON_SUFFIXES, _SENSITIVE_FILES,
    _build_package_dirs, _excluded_source_directory,
)
from .context import redact_secrets
from .models import SourceFile

MAX_UPLOAD_ENTRIES = 20000


def prepare_uploaded_sources(files: list[dict], language: str = "python", *,
                             root_prefix: str | None = None,
                             _known_build_packages: set[str] | None = None) -> tuple[list[SourceFile], list[str]]:
    """Validate every path; strip a folder prefix only when explicitly supplied.

    Ordinary file uploads retain package directories. Exclusions and capacity
    skips are reported instead of silently pretending the whole project loaded.
    Git may supply package markers verified in its tree even if their contents
    were skipped by size/encoding limits; this context is not an upload API field.
    """
    from .languages import get_adapter
    language = get_adapter(language).language
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_UPLOAD_ENTRIES:
        raise ValueError("请提供源码文件；单次最多接收 20000 个目录项。")
    if root_prefix is not None:
        if (not isinstance(root_prefix, str) or not root_prefix or root_prefix in (".", "..")
                or any(c in root_prefix for c in '/\\:*?"<>|')
                or any(ord(c) < 32 for c in root_prefix)):
            raise ValueError("所选根目录前缀必须是一个有效的目录名称。")
    result: list[SourceFile] = []
    paths: set[str] = set()
    counts: Counter[str] = Counter()
    total = 0
    normalized_files = []
    for file in files:
        if not isinstance(file, dict):
            raise ValueError("每个文件必须包含文本路径和源码。")
        path, content = file.get("path"), file.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            raise ValueError("每个文件必须包含文本路径和源码。")
        path = path.replace("\\", "/")
        parts = path.split("/")
        if (not path or len(path) > 500 or any(p in ("", ".", "..") for p in parts)
                or any(ord(c) < 32 for c in path) or any(c in path for c in ':*?"<>|')
                or any(p.endswith((" ", ".")) for p in parts)):
            raise ValueError("文件路径必须是项目内的相对路径，不能包含上级目录或控制字符。")
        if root_prefix is not None:
            if len(parts) < 2 or parts[0] != root_prefix:
                raise ValueError("所有目录上传文件必须位于明确选择的同一根目录中。")
            path = "/".join(parts[1:])
            parts = parts[1:]
        key = path.casefold()
        if key in paths:
            raise ValueError("同一版本中不能有重复文件路径（含大小写冲突）。")
        paths.add(key)
        normalized_files.append((path, parts, content))
    # Inspect all validated paths before filtering, so upload order is irrelevant.
    build_packages = _build_package_dirs(path for path, _, _ in normalized_files)
    if _known_build_packages is not None:
        build_packages.update(_known_build_packages)
    for path, parts, content in normalized_files:
        lower = [p.casefold() for p in parts]
        reason = ""
        if any(p.startswith(".") for p in lower):
            reason = "隐藏文件或目录"
        elif _excluded_source_directory(lower[:-1], build_packages):
            reason = "生成文件或依赖目录"
        elif lower[-1] in _SENSITIVE_FILES or lower[-1].startswith(("secret_", "credentials_")):
            reason = "敏感配置文件"
        elif language == "python" and PurePosixPath(path).suffix.lower() not in PYTHON_SUFFIXES:
            reason = "非 Python 文件"
        elif "\x00" in content:
            reason = "含二进制空字节的文件"
        else:
            try:
                size = len(content.encode("utf-8"))
            except UnicodeError:
                raise ValueError("源码文本包含无效 Unicode 字符，请检查文件编码。") from None
            if size > MAX_FILE_BYTES:
                reason = "超过单文件 256 KiB 限制"
            elif len(result) >= MAX_FILES:
                reason = f"超过 {MAX_FILES} 个 Python 文件上限"
            elif total + size > MAX_TOTAL_BYTES:
                reason = "超过项目 8 MiB 限制"
        if reason:
            counts[reason] += 1
            continue
        total += size
        content = redact_secrets(content)
        result.append(SourceFile(path, content, hashlib.sha256(content.encode("utf-8")).hexdigest()))
    limitations = [f"已跳过{reason}：{count} 项。" for reason, count in sorted(counts.items())]
    if not result:
        detail = " ".join(limitations)
        raise ValueError("没有可导入的 Python 源码。" + detail)
    return result, limitations
