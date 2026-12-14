"""Open a local project in a Windows PyCharm installation on explicit request."""

import os
from pathlib import Path

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QFileDialog

_EXECUTABLES = ('pycharm64.exe', 'pycharm.exe')


def find_pycharm() -> Path | None:
    """Search installed app directories, never the current project or a shell."""
    locations = []
    if base := os.environ.get('ProgramFiles'):
        locations.append((Path(base) / 'JetBrains', 'PyCharm*/bin'))
    if base := os.environ.get('LOCALAPPDATA'):
        locations.extend((
            (Path(base) / 'Programs', 'PyCharm*/bin'),
            (Path(base) / 'JetBrains/Toolbox/apps', 'PyCharm*/ch-*/*/bin'),
        ))
    for root, pattern in locations:
        if root.is_absolute():
            for folder in sorted(root.glob(pattern), reverse=True):
                for name in _EXECUTABLES:
                    candidate = folder / name
                    if candidate.is_file():
                        return candidate
    return None


def open_project(host) -> None:
    """Hand off the directory only, without parameters or start/run instructions."""
    revision = host.revision['revision_id']
    folder = Path(host.revision['source_path'])

    def launch(executable):
        if host.revision.get('revision_id') != revision or host.busy:
            return
        if not executable:
            selected, _ = QFileDialog.getOpenFileName(
                host, '选择本机 PyCharm 启动程序', '', 'PyCharm (pycharm64.exe pycharm.exe)')
            if not selected:
                return
            executable = Path(selected)
        if executable.name.casefold() not in _EXECUTABLES or not executable.is_absolute() or not executable.is_file():
            return host.error('请选择 PyCharm 安装目录下 bin 中的 pycharm64.exe 或 pycharm.exe。')
        if not folder.is_absolute() or not folder.is_dir():
            return host.error('找不到本机项目目录，请检查项目位置。')
        started, _ = QProcess.startDetached(str(executable), [str(folder)], str(executable.parent))
        if not started:
            host.error('未能启动 PyCharm，请检查安装位置和访问权限。')
        else:
            host.statusBar().showMessage('已请求 PyCharm 打开本机项目。外部修改后可按 Ctrl+R 重新扫描。', 6000)

    host.async_call(find_pycharm, launch)
