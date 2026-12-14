"""Project transitions, explicitly saved snapshots and read-only history."""

import tokenize
from datetime import datetime
from functools import partial
from pathlib import Path
from sqlite3 import Error as DatabaseError

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QListWidgetItem, QMessageBox
from reviewdesk import module_manager, project_files
from reviewdesk.analysis import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TOTAL_BYTES,
    PYTHON_SUFFIXES,
)
from reviewdesk.context import redact_secrets
from reviewdesk.intent_precompile import DEMO_FILES
from reviewdesk.service import scrub

from .editor import normalized_lines, requirement_block
from .resources import FILE_FILTER, ProjectFiles
from .workspace import update_permissions


def read_files(paths):
    """Bound disk reads and respect Python encoding declarations."""
    if len(paths) > MAX_FILES:
        raise ValueError(f"一次最多导入 {MAX_FILES} 个文件。")
    files, total = [], 0
    for name in paths:
        path = Path(name)
        size = path.stat().st_size
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("导入超出单文件 256 KiB 或项目 8 MiB 的限制。")
        try:
            with tokenize.open(path) as stream:
                files.append({"path": path.name, "content": stream.read()})
        except (UnicodeError, SyntaxError) as exc:
            raise ValueError(f"无法解码文件 {path.name}，请检查编码声明。") from exc
    return files


class Projects(ProjectFiles):
    def load_recent(self):
        def fill(items):
            self.recent.clear()
            for project in items:
                item = QListWidgetItem(project["name"])
                item.setToolTip(project["source_path"] or f"工作台副本  ·  {project['revision_count']} 个版本")
                item.setData(Qt.ItemDataRole.UserRole, project["latest_revision_id"])
                self.recent.addItem(item)
            if not items:
                empty = QListWidgetItem("暂无项目")
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                self.recent.addItem(empty)
        self.async_call(self.work.knowledge.list_projects, fill)

    def go_home(self):
        if not self.revision:
            self.sky.gallery(False)
            self.prompt.setFocus()
            return
        def switch():
            # Capture the outgoing editor before removing its tabs and output.
            self.drawer.finish()
            self.stack.setCurrentIndex(0)
            self.clear_editors()
            self.revision = {}
            self.editable = False
            self.bottom.sync()
            self.assistant.sync()
            update_permissions(self)
            self.setWindowTitle("ReviewDesk  ·  Python 桌面工作台")
            self.position.clear()
            self.load_recent()
        self.leave(switch)

    def open_project(self, item):
        if not self.busy and item.data(Qt.ItemDataRole.UserRole):
            self.load_revision(item.data(Qt.ItemDataRole.UserRole))

    def create_project(self, preview=False):
        prompt = self.prompt.toPlainText().strip()
        if preview and not prompt:
            self.prompt.setFocus()
            self.statusBar().showMessage("写下需求后可以预览生成，也可以直接打开空白编辑器。", 5000)
            return
        try:
            content = requirement_block(prompt) if prompt else ""
        except ValueError as exc:
            self.error(str(exc))
            return
        if redact_secrets(content) != content:
            self.error("需求中可能含有密钥等敏感信息，请移除后再创建项目。原文仍保留在输入框。")
            return
        name = self.new_name.text().strip() or (prompt.splitlines()[0][:28] if prompt else "新建 Python 项目")
        name = scrub(" ".join(name.split()))
        def ready():
            self.prompt.clear()
            self.new_name.clear()
            if preview:
                self.open_generation()
        self.import_job(lambda: self.work.import_files(name, [{"path": "main.py", "content": content}],
                                                       new_project=True), "main.py", ready)

    def demo(self):
        files = [{"path": k, "content": v} for k, v in DEMO_FILES.items()]
        self.leave(lambda: self.import_job(
            lambda: self.work.import_files("离线示例 · 风险筛选", files, new_project=True),
            "controller.py", lambda: self.open_generation(mode="demo")))

    def open_folder(self):
        path = QFileDialog.getExistingDirectory(self, "打开 Python 项目文件夹 · 保存后会更新本机源文件")
        if path:
            self.leave(lambda: self.import_job(lambda: self.work.import_folder(Path(path).name, path, allow_empty=True)))

    def import_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "导入项目文件副本 · 不修改原件", "", FILE_FILTER)
        if paths:
            self.leave(lambda: self.import_selected(paths))

    def import_selected(self, paths, *, append=False):
        """Keep Python snapshots separate from local data, even for mixed file selections."""
        code = [p for p in paths if Path(p).suffix.lower() in PYTHON_SUFFIXES]
        files = [p for p in paths if Path(p).suffix.lower() not in PYTHON_SUFFIXES]

        def add_data():
            if files:
                self.change_resources(partial(project_files.import_files, self.resource_root, files,
                                              sources=tuple(self.sources)))

        def append_code():
            revision = self.revision["revision_id"]
            self.import_job(lambda: self.work.append_files(revision, module_manager.read_modules(code)),
                            Path(code[0]).name, add_data)

        if append:
            if code:
                self.ensure_saved(append_code)
            else:
                add_data()
        else:
            name = Path(paths[0]).stem
            self.import_job(lambda: self.work.import_files(name, read_files(code), new_project=True)
                            if code else self.work.create_empty_project(name), then=add_data)

    def refresh(self):
        if not self.revision.get("source_path"):
            self.refresh_project_files()
            return
        project = self.revision["project_id"]
        self.leave(lambda: self.import_job(lambda: self.work.refresh_project(project), self.active_path()))

    def add_file(self):
        self.file_actions.command("python")

    def add_directory(self):
        self.file_actions.command("directory")

    def import_job(self, fn, path="", then=None):
        self.lock_ui(True, "正在建立项目版本…")
        def opened(result):
            self.load_revision(result["revision_id"], path, then)
            warnings = [s for s in result.get("limitations", []) if "跳过" in s]
            if warnings:
                self.error("\n".join(warnings[:8]))
        self.job(fn, opened, self.unlock_error)
        self.ensure_workspace()

    def switch_revision(self, index):
        new_id = self.versions.itemData(index)
        cur_id = self.revision["revision_id"]
        if new_id != cur_id:
            self.versions.setCurrentIndex(self.versions.findData(cur_id))
            self.leave(lambda: self.load_revision(new_id, self.active_path()))

    def read_snapshot(self, identifier):
        revision = self.work.get_revision(identifier)
        project = self.work.knowledge.get_project(revision["project_id"])
        revisions = self.work.knowledge.list_revisions(project["id"])
        revision.update(source_path=project["source_path"], project_name=project["name"])
        if identifier == project["latest_revision_id"] and revision["language"] == "python":
            try:
                root = project_files.root_for(self.work.directory, project["id"], project["source_path"])
                project["directories"] = []
                project["resources"] = project_files.scan_files(root, directories=project["directories"])
                project["resource_root"] = root
            except (OSError, ValueError) as exc:
                project["resource_error"] = str(exc)
        return revision, project, revisions

    def load_revision(self, identifier, preferred="", then=None, retain=False):
        """Swap only after a complete read. Keep outstanding drafts if saving failed."""
        self.open_serial += 1
        self.revision_serial = serial = getattr(self, "revision_serial", 0) + 1
        self.lock_ui(True, "正在读取项目…")
        def failed(message):
            if serial == self.revision_serial:
                self.unlock_error(message)

        def loaded(snapshot):
            if serial != self.revision_serial:
                return
            revision, project, revisions = snapshot
            if (revision["revision_id"] != identifier or revision["project_id"] != project["id"]
                    or (retain and identifier != self.revision.get("revision_id"))):
                failed("读取结果与当前版本不匹配，已保留现有编辑器。")
                return
            if not retain:
                self.clear_editors()
            self.revision = revision
            self.editable = revision["language"] == "python" and identifier == project["latest_revision_id"]
            if retain and not self.editable:
                for editor in self.editors.values():
                    editor.setReadOnly(True)
            self.stack.setCurrentIndex(1)
            self.setWindowTitle(project["name"] + "   ·   ReviewDesk")
            self.versions.clear()
            for i, item in enumerate(revisions):
                date = datetime.fromisoformat(item["created_at"]).astimezone().strftime("%m-%d %H:%M")
                prefix = "最新" if not i else "只读"
                self.versions.addItem(f"{prefix} #{len(revisions)-i}  ·  {date}", item["id"])
            self.versions.setCurrentIndex(self.versions.findData(identifier))
            target = "本机目录 · 保存写回源文件" if project["source_path"] else "工作台副本 · 保存为新版本"
            self.target.setText(target if self.editable else "只读快照 · 可切换到最新版本")
            self.target.setToolTip(project["source_path"] or "可用 Ctrl+Shift+S 另存当前文件")
            update_permissions(self)
            self.file_search.clear()
            self.sources = {s["path"]: s for s in revision["sources"]}
            self.resource_serial += 1
            self.resource_root = project.get("resource_root")
            self.project_directories = project.get("directories", [])
            self.resources = {row["path"]: row for row in project.get("resources", [])}
            self.populate_tree()
            if project.get("resource_error"):
                self.statusBar().showMessage("资源读取失败    " + project["resource_error"], 8000)
            self.bottom.sync()
            self.assistant.sync()
            self.schedule_intents()
            target = next((p for p in (preferred, "main.py", "main.pyw", "__main__.py", "controller.py")
                           if p in self.sources or p in self.resources or p in self.editors),
                          next(iter(self.sources), ""))
            if target:
                self.select_file(target, then=then, activating=True)
            else:
                self.lock_ui(False)
                self.statusBar().showMessage("请选择项目文件，或点击左侧「＋」新建。", 4000)
                if then:
                    then()
        self.async_call(lambda: self.read_snapshot(identifier), loaded, failed)
        self.ensure_workspace()

    def require_latest(self):
        if not self.editable:
            self.statusBar().showMessage("请先切换到最新的 Python 版本。", 5000)
        return self.editable

    def ensure_saved(self, then):
        if not self.drafts():
            then()
        elif QMessageBox.question(self, "保存草稿", "此操作需要已保存的版本。现在保存所有草稿后继续吗？",
                                  QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
                                  QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Save:
            self.save_all(then)

    def ask_leave(self):
        buttons = QMessageBox.StandardButton
        return QMessageBox.warning(self, "未保存的草稿", "保存所有已修改文件后继续吗？",
                                   buttons.Save | buttons.Discard | buttons.Cancel, buttons.Cancel)

    def leave(self, then):
        if self.busy:
            return
        if not self.drafts():
            then()
            return
        answer = self.ask_leave()
        if answer == QMessageBox.StandardButton.Save:
            self.save_all(then)
        elif answer == QMessageBox.StandardButton.Discard:
            then()

    def save_all(self, then=None):
        if self.busy or not self.require_latest():
            return
        drafts = self.drafts()
        if not drafts:
            self.statusBar().showMessage("当前文件均已保存。", 3000)
            if callable(then):
                then()
            return
        self.lock_ui(True, "正在逐个保存文件…")
        self.open_serial += 1
        active = self.active_path()

        def failed(message):
            self.load_revision(self.revision["revision_id"], active, retain=True)
            self.error("保存已停止。尚未确认保存的草稿仍在编辑器中。\n" + message)

        def step():
            if not drafts:
                def done():
                    if self.drafts():
                        self.error("保存期间产生了新的修改，已保留草稿。请检查后再次保存。")
                        return
                    self.statusBar().showMessage("已保存所有草稿。", 4000)
                    if callable(then):
                        then()
                self.load_revision(self.revision["revision_id"], active, done, retain=True)
                return
            draft = drafts.pop(0)
            if draft.get("resource"):
                self.write_resource(draft, step, failed)
                return
            request = dict(draft, revision_id=self.revision["revision_id"])
            editor = self.editors[draft["path"]]

            def saved(result):
                if self.revision.get("revision_id") != request["revision_id"]:
                    return
                self.revision["revision_id"] = result["revision_id"]
                opened = result["opened"]
                if (not opened or opened["path"] != draft["path"] or opened["revision_id"] != result["revision_id"]
                        or normalized_lines(opened["content"]) != draft["content"]):
                    failed("新版本已生成，但无法核对保存内容。请先另存草稿副本并重新打开项目。")
                    return
                editor.opened = opened
                if editor.source_text() != draft["content"]:
                    failed("保存期间文件又被修改，请核对草稿后重试。")
                    return
                editor.document().setModified(False)
                step()

            def commit():
                result = self.bridge.job_result(self.work.save_editor(request))
                # The write has already committed. Do not roll the UI back to an
                # earlier revision if the file becomes unreadable immediately.
                try:
                    result["opened"] = self.work.open_editor(result["revision_id"], draft["path"])
                except (OSError, ValueError, RuntimeError, DatabaseError):
                    result["opened"] = None
                return result
            self.async_call(commit, saved, failed)

        if self.revision.get("source_path"):
            step()
        else:
            def check_snapshot():
                for draft in drafts:
                    if not draft.get("resource") and redact_secrets(draft["content"]) != draft["content"]:
                        raise ValueError("工作台副本会对敏感信息脱敏。请先移除密钥等信息，或将原文另存为本机副本。"
                                         "\n未写入任何草稿。涉及文件：" + draft["path"])
            self.async_call(check_snapshot, lambda _: step(), self.unlock_error)
