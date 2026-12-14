"""Choose a project entry and preview its relative path without touching the filesystem."""

import keyword
from pathlib import PurePosixPath
from typing import NamedTuple

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from reviewdesk import project_files, source_operations
from reviewdesk.analysis import PYTHON_SUFFIXES

from .appearance import row
from .generation_widgets import button, label, reader
from .navigation import icon
from .tree_icons import folder_icon


class _Type(NamedTuple):
    title: str
    suffix: str = ""
    content: str = ""
    default: str = ""


_TYPES = {
    "python": _Type("Python 文件", ".py"),
    "directory": _Type("目录"),
    "package": _Type("Python 包"),
    "file": _Type("自定义文件"),
    "script": _Type("Python 脚本", ".py", 'def main():\n    pass\n\n\nif __name__ == "__main__":\n    main()\n'),
    "test": _Type("单元测试", ".py", 'import unittest\n\n\nclass TestExample(unittest.TestCase):\n'
                  '    def test_example(self):\n        self.assertEqual(1 + 1, 2)\n', "test_example.py"),
    "pyw": _Type("窗口脚本", ".pyw"),
    "pyi": _Type("类型存根", ".pyi"),
    "ipynb": _Type("Jupyter Notebook", ".ipynb", '{"cells":[],"metadata":{},"nbformat":4,"nbformat_minor":5}\n'),
    "requirements": _Type("Python 依赖清单", ".txt", default="requirements.txt"),
    "json": _Type("JSON", ".json", "{}\n"),
    "csv": _Type("CSV 表格", ".csv"),
    "md": _Type("Markdown", ".md"),
    "txt": _Type("纯文本", ".txt"),
    "yaml": _Type("YAML", ".yaml"),
    "toml": _Type("TOML", ".toml"),
    "ini": _Type("INI 配置", ".ini"),
    "sql": _Type("SQL 脚本", ".sql"),
    "html": _Type("HTML 页面", ".html", '<!doctype html>\n<html lang="zh-CN">\n<head>\n'
                  '  <meta charset="utf-8">\n  <title>新页面</title>\n</head>\n<body>\n</body>\n</html>\n'),
    "js": _Type("JavaScript", ".js"),
    "css": _Type("CSS 样式", ".css"),
    "xml": _Type("XML 文档", ".xml", '<?xml version="1.0" encoding="UTF-8"?>\n<root />\n'),
    "gitignore": _Type("Git 忽略规则", content="__pycache__/\n*.py[cod]\n.venv/\n", default=".gitignore"),
}
_BY_SUFFIX = {v.suffix: v for v in reversed(_TYPES.values()) if v.suffix and not v.default}
_ROLE = Qt.ItemDataRole.UserRole


def _entry(parent: str, name: str, kind: str) -> tuple[str, str, str]:
    """Honor an explicit extension and pick its matching template, even in the default view."""
    if not name.strip():
        raise ValueError("请输入名称。")
    path = (parent + "/" if parent else "") + name.replace("\\", "/")
    if any(not part or part != part.strip() or part.endswith(".") for part in path.split("/")):
        raise ValueError("请填写相对路径，名称不能以空格或句点结尾。")
    if kind in ("directory", "package"):
        project_files._relative(path, directory=True)
        if kind == "directory":
            return "mkdir", path, ""
        if any(not p.isidentifier() or keyword.iskeyword(p) for p in name.replace("\\", "/").split("/")):
            raise ValueError("Python 包名应为有效标识符，例如 tools 或 tools/data。")
        return "source", source_operations._name(path + "/__init__.py"), ""

    selected = _TYPES[kind]
    leaf = PurePosixPath(path).name
    if not PurePosixPath(leaf).suffix and not leaf.startswith("."):
        path += selected.suffix
    target = PurePosixPath(path)
    suffix = target.suffix.casefold()
    if suffix in PYTHON_SUFFIXES:
        path = source_operations._name(path)
        action = "source"
    else:
        project_files._relative(path)
        if project_files._kind(target.name) != "text":
            raise ValueError("请选择支持的文本扩展名，例如 .txt、.json 或 .ts。二进制文件请直接导入。")
        action = "resource"
    if suffix != selected.suffix or (not suffix and target.name != selected.default):
        selected = _BY_SUFFIX.get(suffix, _TYPES["file"])
    return action, path, selected.content


class CreateEntryDialog(QDialog):
    """Resolve a template and its destination. The caller performs the guarded write."""

    requested = Signal(str, str, str)

    def __init__(self, host, parent_path: str = "", kind: str = "python"):
        super().__init__(host)
        self.setWindowTitle("新建文件或目录")
        self.setObjectName("createEntryDialog")
        self.setStyleSheet(_STYLE)
        self.parent_path = parent_path.replace("\\", "/").rstrip("/")
        files = getattr(host, "files", None)
        self._files = {s.casefold() for group in (getattr(host, "sources", {}), getattr(host, "resources", {}),
                                                   getattr(host, "editors", {}), getattr(files, "_extras", {})) for s in group}
        self._folders = {s.rstrip("/").casefold() for s in getattr(files, "folders", {})}
        self._previous = ""
        area = self.screen().availableGeometry()
        self.resize(min(700, int(area.width()*.93)), min(433, int(area.height()*.9)))
        body = QHBoxLayout(self)
        body.setContentsMargins(14, 14, 16, 14)
        body.setSpacing(18)
        left = QWidget()
        left.setFixedWidth(225)
        body.addWidget(left)
        types = QVBoxLayout(left)
        types.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setObjectName("entrySearch")
        self.search.setPlaceholderText("搜索类型或后缀    Ctrl+F")
        self.search.setClearButtonEnabled(True)
        types.addWidget(self.search)
        self.types = QListWidget()
        self.types.setObjectName("entryTypes")
        self.types.setIconSize(QSize(18, 18))
        self.types.setUniformItemSizes(True)
        types.addWidget(self.types, 1)
        for key, choice in _TYPES.items():
            glyph = icon("code", "#e5bd8b")
            if key in ("directory", "package"):
                glyph = folder_icon(key)
            elif key in ("python", "script", "pyw", "pyi", "ipynb"):
                glyph = icon("python", "#73e8c9")
            elif key == "test":
                glyph = icon("test", "#8ee6ac")
            elif key in ("md", "txt", "file"):
                glyph = icon("write", "#b5afff")
            name = choice.title + ("   " + choice.suffix if choice.suffix else "")
            item = QListWidgetItem(glyph, name, self.types)
            item.setData(_ROLE, key)
        right = QVBoxLayout()
        right.setSpacing(10)
        body.addLayout(right, 1)
        self.title = label("", "heading")
        self.title.setObjectName("entryTitle")
        right.addWidget(self.title)
        self.name = QLineEdit()
        self.name.setObjectName("entryName")
        self.name.setAccessibleName("文件或目录名称")
        self.name.setClearButtonEnabled(True)
        right.addWidget(self.name)
        self.preview = QLineEdit()
        self.preview.setObjectName("entryPreview")
        self.preview.setAccessibleName("项目内路径")
        self.preview.setReadOnly(True)
        self.preview.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        row(right, label("位置", "muted"), self.preview).setStretch(1, 1)
        self.sample = reader("entrySample", True)
        self.sample.setAccessibleName("初始内容")
        self.sample.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        right.addWidget(self.sample, 1)
        self.error = label("")
        self.error.setObjectName("entryError")
        right.addWidget(self.error)
        self.create_button = button("创建", "entryCreate", self._submit, "primary")
        self.create_button.setMinimumWidth(92)
        row(right, None, button("取消", "entryCancel", self.reject), self.create_button)
        self.types.currentRowChanged.connect(self._choose)
        self.name.textChanged.connect(self._refresh)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self.name.setFocus)
        self.types.itemActivated.connect(lambda: self.name.setFocus())
        self.name.returnPressed.connect(self._submit)
        QShortcut(QKeySequence.StandardKey.Find, self, self.search.setFocus)
        key = {"mkdir": "directory", "module": "python"}.get(kind, kind)
        self.types.setCurrentRow(list(_TYPES).index(key if key in _TYPES else "python"))
        self.name.setFocus()

    def _choose(self, index: int) -> None:
        if index >= 0:
            key = list(_TYPES)[index]
            choice = _TYPES[key]
            self.title.setText("新建 " + choice.title)
            self.name.setPlaceholderText({
                "directory": "例如 data 或 data/reports",
                "package": "例如 tools 或 tools/data",
                "file": "输入完整文件名，例如 config.ts",
                "gitignore": ".gitignore",
            }.get(key, f"输入名称，自动补全 {choice.suffix}"))
            if self.name.text() in ("", self._previous):
                self.name.setText(choice.default)
                self.name.selectAll()
            self._previous = choice.default
        else:
            self.title.setText("未找到匹配类型")
        self._refresh()

    def _filter(self, query: str) -> None:
        query = query.casefold().strip()
        matches = []
        for index, (key, choice) in enumerate(_TYPES.items()):
            item = self.types.item(index)
            if item:
                match = query in f"{key} {item.text()} {choice.default}".casefold()
                item.setHidden(not match)
                if match:
                    matches.append(index)
        if self.types.currentRow() not in matches:
            self.types.setCurrentRow(matches[0] if matches else -1)

    def _resolve(self) -> tuple[str, str, str]:
        item = self.types.currentItem()
        if item is None or item.isHidden():
            raise ValueError("请选择要创建的类型。")
        entry = _entry(self.parent_path, self.name.text(), item.data(_ROLE))
        path = entry[1].casefold()
        if path in self._files or path in self._folders:
            raise ValueError("已存在同名文件或目录，请换一个名称。")
        if any(p.as_posix() in self._files for p in PurePosixPath(path).parents):
            raise ValueError("上级路径中已有同名文件，不能用作目录。")
        return entry

    def _refresh(self) -> None:
        try:
            action, path, content = self._resolve()
        except ValueError as exc:
            self.error.setText(str(exc))
            self.preview.setText(self.parent_path or "项目根目录")
            self.preview.setToolTip(self.preview.text())
            item = self.types.currentItem()
            key = item.data(_ROLE) if item and not item.isHidden() else ""
            self.sample.setPlainText(_TYPES[key].content if key else "")
            hint = {
                "directory": "用 / 分隔目录层级，可一次创建多级目录。",
                "package": "创建包目录及 __init__.py 文件。",
                "file": "按文件名匹配模板，例如 data/items.json。",
                "": "试试搜索 Python、JSON 或 .md。",
            }.get(key, "空文件。支持输入相对路径，明确指定的扩展名优先。")
            self.sample.setPlaceholderText(hint)
            self.create_button.setEnabled(False)
            return
        self.preview.setText(path)
        self.preview.setToolTip(path)
        self.sample.setPlainText(content)
        self.sample.setPlaceholderText("空目录" if action == "mkdir" else "空文件")
        self.error.clear()
        self.create_button.setEnabled(True)

    def _submit(self) -> None:
        if self.create_button.isEnabled():
            self.requested.emit(*self._resolve())
            self.accept()


_STYLE = """
#entryTypes::item {padding:7px; border-radius:5px;}
#entryTypes::item:hover:!selected {background:#172847;}
#entryTypes::item:selected {background:#21445a; color:#a3faeb;}
#entryPreview {color:#9ddbcc; background:transparent; border:none; padding-left:0;}
#entryError {color:#ebbb86; font-size:12px;}
#entryTitle {padding:6px 0;}
#entrySample {background:#0d172d; padding:8px; font-size:13px;}
"""
