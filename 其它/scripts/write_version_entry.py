"""Publish a new version's launch entry and verifiable notes beside retained older versions."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from prepare_standalone_python import _no_links
from release_metadata import metadata


OTHER = Path(__file__).resolve().parents[1]
VERSIONS = OTHER / "运行文件"
RELEASE_INFO = metadata()
ENTRY = VERSIONS / RELEASE_INFO["directory"]


def _record(path: Path, base: Path) -> dict:
    _no_links(path)
    if not path.is_file() or not path.resolve().is_relative_to(OTHER.resolve()):
        raise ValueError("Version entries may only reference completed artifacts in this workspace.")
    import os
    return {"path": Path(os.path.relpath(path, base)).as_posix(), "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def write_entry(version: str, build_id: str, archive: Path, installer: Path, source: Path) -> dict:
    """Write only the new version entry and the explicitly requested latest launcher."""
    if version != RELEASE_INFO["version"] or build_id != RELEASE_INFO["build_id"]:
        raise ValueError("Version entry metadata must match the current release.")
    for artifact, suffix in ((archive, "Portable-win-x64.zip"), (installer, "Setup-win-x64.exe"),
                             (source, "Source.zip")):
        _no_links(artifact)
        expected = OTHER / "安装包" / f"{RELEASE_INFO['prefix']}-{suffix}"
        if artifact.absolute().resolve() != expected.resolve():
            raise ValueError("Version entries must reference this release's canonical artifacts.")
    _no_links(ENTRY)
    if ENTRY.resolve() != (OTHER.resolve() / "运行文件" / RELEASE_INFO["directory"]):
        raise ValueError("The version entry resolved outside its expected release directory.")
    executable = ENTRY / "ReviewDeskReading.exe"
    runtime = executable.parent / "_internal" / "python-runtime"
    manifest = json.loads((runtime / "runtime-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("python") != "3.14" or not manifest.get("stdlib_only"):
        raise ValueError("The independent standard-library runtime is missing or invalid.")
    result = {
        "version": version, "build_id": build_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "directory": RELEASE_INFO["directory"], "launch_entry": "启动ReviewDesk.cmd",
        "executable": _record(executable, ENTRY),
        "python_runtime": _record(runtime / "python.exe", ENTRY),
        "python_stdlib": _record(runtime / "python314.zip", ENTRY),
        "portable_zip": _record(archive.absolute(), ENTRY),
        "installer": _record(installer.absolute(), ENTRY),
        "source_zip": _record(source.absolute(), ENTRY),
        "layout": "flat-runtime-root",
        "legacy_nested_directory": {"path": "ReviewDeskReading", "is_current_entry": False,
                                    "preserved_if_present": (ENTRY / "ReviewDeskReading").exists(),
                                    "reason": "Earlier running copy retained; no process was stopped or directory moved."},
        "other_physical_computer_tested": False,
    }
    launch = ('@echo off\r\nsetlocal\r\n'
              'if not exist "%~dp0ReviewDeskReading.exe" (\r\n'
              '  echo ReviewDeskReading.exe is missing. Keep the complete version folder.\r\n'
              '  exit /b 1\r\n)\r\n'
              'start "" "%~dp0ReviewDeskReading.exe" %*\r\n')
    latest = ('@echo off\r\nsetlocal\r\n'
              f'if not exist "%~dp0{RELEASE_INFO["directory"]}\\ReviewDeskReading.exe" (\r\n'
              '  echo The latest build is missing. Open its version folder after building.\r\n'
              '  exit /b 1\r\n)\r\n'
              f'start "" "%~dp0{RELEASE_INFO["directory"]}\\ReviewDeskReading.exe" %*\r\n')
    notes = f'''# ReviewDesk {RELEASE_INFO["directory"]}

内部版本：{version}；构建：{build_id}。

双击本目录的 **启动ReviewDesk.cmd**，或直接打开本目录的 `ReviewDeskReading.exe`。
请把 exe、`_internal`、`需求规则目录` 与许可证说明保留在一起。上一级 `启动最新版.cmd` 指向这一版。
每次更新使用新的版本目录和交付文件名。旧版本及其安装包、便携包、源码包和校验清单保留。

## 这一版的入口

- 左侧“代码”统一编辑与审查；审查功能位于“审查与建议”面板。
- 调用图显示谁调用当前函数、当前函数调用谁；点击节点聚焦，定位定义或调用点时再打开源码。
- 欢迎页和工具栏可直接新建空白项目，初始不创建示例文件；随后可添加自己的 Python 文件。
- 右下角第一人称鱼塘使用生成的池塘、手竿与渔获图片，保留已有图鉴和钓鱼进度。
- 打开鱼塘播放本地循环配乐，可静音和调节音量；收起或页面隐藏时暂停，重开继续原位置。
- 在代码里写整行 `## 需求 ##`，或用独占行 `##` 包围多行注释，然后点击“生成需求块”。
- 生成方案支持新建 Python 文件（如存放商品数据的 `items.py`）及新增函数，预览明确区分新建与修改。
- 先检查文件、函数、参数、调用关系及最小记事本的修改预览，再应用到新版本。
- 生成预算默认 10 美元，可以调低；估算超出上限会停止发送，已识别需求仍显示。
- 草稿可进行 Python 编译检查；保存后可以运行。默认解释器随程序提供，无需依赖系统 Python PATH。
- 使用第三方库时，选择自己虚拟环境中的 `python.exe`；不会自动替你安装项目依赖。
- 运行使用当前用户权限，可读写文件和访问网络。进程停止和超时管理不是安全沙箱。

## 运行时与版本核对

内置 Python 3.14 来自本机既有安装，包含标准库、匹配的 DLL 与 Tcl/Tk 数据，排除了
site-packages、测试、pip 引导安装和 IDLE 等开发工具。项目目录由运行入口显式加入模块路径。

`version.json` 记录本目录 exe、标准库解释器、标准库 ZIP、便携包、源码包和安装包的 SHA-256。
核对文件时可在 PowerShell 使用 `Get-FileHash -Algorithm SHA256 <文件路径>`。
标准交付物保存在 `../../安装包/`，名称统一为 `{RELEASE_INFO["prefix"]}-Setup-win-x64.exe`、
`{RELEASE_INFO["prefix"]}-Portable-win-x64.zip`、`{RELEASE_INFO["prefix"]}-Source.zip` 和
`{RELEASE_INFO["prefix"]}-SHA256SUMS.txt`。便携 ZIP 保留历史 `ReviewDeskReading/` 顶层目录。
稳定版沿用 `%LOCALAPPDATA%/ReviewDesk` 数据目录；预览版数据不会自动迁移。

已在当前 Windows 电脑验证；没有把本机验证称为另一台实体电脑的验收。
'''
    outputs = {ENTRY / "启动ReviewDesk.cmd": launch, VERSIONS / "启动最新版.cmd": latest,
               ENTRY / "版本说明.md": notes,
               ENTRY / "version.json": json.dumps(result, ensure_ascii=False, indent=2) + "\n"}
    for path, text in outputs.items():
        _no_links(path)
        path.write_text(text, encoding="utf-8", newline="")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=RELEASE_INFO["version"])
    parser.add_argument("--build-id", default=RELEASE_INFO["build_id"])
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--installer", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    result = write_entry(args.version, args.build_id, args.archive, args.installer, args.source)
    print(json.dumps({"version_directory": str(ENTRY), "version": result["version"],
                      "entry": result["launch_entry"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
