"""Start the Qt Widgets desktop directly, sharing only the locked project store."""

import argparse
import os
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "后端功能"))


def acquire_lock(directory: Path):
    """Respect the same exclusive byte lock as earlier Windows releases."""
    lock = (directory / "workbench.lock").open("a+b")
    try:
        if not lock.tell():
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def choose_store(directory: Path, separate: Path):
    """Never unlock or terminate the owner. Allow a separate, persistent library."""
    from PySide6.QtWidgets import QMessageBox

    while True:
        lock = acquire_lock(directory)
        if lock is not None and not separate.exists():
            return directory, lock
        box = QMessageBox()
        box.setWindowTitle("ReviewDesk · 选择项目库")
        box.setText("原项目库正在使用" if lock is None else "选择要打开的项目库")
        note = ("如需原有项目，请先在旧版设置中点击“退出本地后台”，再重试。"
                if lock is None else "原项目库保留了旧工作台的项目和历史版本。")
        box.setInformativeText(note + "\n\n独立项目库单独保存项目和版本，不会复制原库内容。请勿同时编辑同一目录。")
        regular = box.addButton("重试" if lock is None else "原项目库", QMessageBox.ButtonRole.AcceptRole)
        regular.setObjectName("originalStore")
        other = box.addButton("打开独立项目库", QMessageBox.ButtonRole.ActionRole)
        other.setObjectName("separateStore")
        cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(regular)
        box.setEscapeButton(cancel)
        box.exec()
        if box.clickedButton() is regular:
            if lock is not None:
                return directory, lock
            continue
        if lock is not None:
            lock.close()
        if box.clickedButton() is not other:
            return directory, None
        if separate.is_symlink() or separate.is_junction() or separate.resolve() == directory.resolve():
            QMessageBox.warning(None, "ReviewDesk", "独立项目库路径不可用，请使用原项目库。")
            return directory, None
        separate.mkdir(parents=True, exist_ok=True)
        alternate = acquire_lock(separate)
        if alternate is None:
            QMessageBox.information(None, "ReviewDesk", "独立项目库已在使用，请切换到已打开的桌面窗口。")
        return separate, alternate


def main() -> int:
    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox
    from reviewdesk.storage import app_data_dir
    from reviewdesk.workbench import Workbench
    from reviewdesk_desktop.appearance import style
    from reviewdesk_desktop.window import DesktopWindow

    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--smoke-test", type=Path)
    args = parser.parse_args()
    if args.smoke_test and (not args.data_dir or args.smoke_test.exists() or
                            (args.data_dir.exists() and any(args.data_dir.iterdir()))):
        return 2
    directory = args.data_dir or app_data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    app = QApplication([sys.argv[0]])
    app.setApplicationName("ReviewDesk")
    style(app)
    translator = QTranslator()
    if translator.load(QLocale("zh_CN"), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    app.setWindowIcon(QIcon(str(root / "resources" / "reviewdesk.ico")))
    separate = directory.with_name("ReviewDeskDesktopData") if directory.name else directory
    if args.data_dir or os.environ.get("REVIEWDESK_DATA_DIR"):
        lock = acquire_lock(directory)
        if lock is None and not args.smoke_test:
            QMessageBox.information(None, "ReviewDesk", "指定项目库正在使用，请先关闭对应的工作台。")
    else:
        directory, lock = choose_store(directory, separate)
    if lock is None:
        return 3
    with lock:
        work = Workbench(directory)
        try:
            window = DesktopWindow(work)
            if args.smoke_test:
                from reviewdesk_desktop.smoke import exercise
                return exercise(app, window, args.smoke_test)
            if directory == separate:
                from PySide6.QtWidgets import QLabel
                window.statusBar().insertPermanentWidget(0, QLabel("独立项目库    "))
            window.show()
            return app.exec()
        finally:
            work.close()


if __name__ == "__main__":
    raise SystemExit(main())
