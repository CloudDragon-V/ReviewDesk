"""Native module browser, local Python files and per-project environments."""

import sys
from functools import partial
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from reviewdesk import module_manager as modules

from .generation_widgets import OperationDialog, button, label
from .package_browser import PackageBrowser, normalized


def _line(name, hint, length=500):
    field = QLineEdit()
    field.setObjectName(name)
    field.setPlaceholderText(hint)
    field.setMaxLength(length)
    return field


class ModuleDialog(OperationDialog):
    """Never launch a selected Python or alter a project before the user confirms."""

    def __init__(self, host, suggested=''):
        super().__init__(host, 'moduleDialog', '导入 Python 模块')
        area = self.screen().availableGeometry()
        self.resize(min(880, int(area.width() * .93)), min(680, int(area.height() * .93)))
        self.project = host.revision['project_id']
        self.active = host.active_path() if host.active_path() in host.sources else ''
        self.python = host.run_settings.get('python_executable') or ''
        self.packages = []
        self.body.addWidget(label('Python 包', 'heading'))
        self.target = _line('modulePython', '内置 Python · 安装时自动创建项目环境')
        self.target.setReadOnly(True)
        self.target.setText(self.python)
        self.target.setToolTip(self.python)
        self._row((label('当前解释器'), 0), (self.target, 1),
                  (button('选择解释器', 'moduleChoose', self._choose), 0),
                  (button('项目环境', 'moduleCreate', lambda: self._environment()), 0))
        self.details = label('', 'muted')
        self.details.setObjectName('moduleDetails')
        self.details.setText('运行与安装共用此环境。切换解释器只影响当前项目。')
        self.body.addWidget(self.details)
        self.pages = QTabWidget()
        self.pages.setObjectName('modulePages')
        self.body.addWidget(self.pages, 1)
        self.browser = PackageBrowser(host)
        self.browser.environment(self.python, [])
        self.browser.requested.connect(self._install)
        self.package = self.browser.query
        self.pages.addTab(self.browser, '搜索 PyPI')
        local = QWidget()
        self.pages.addTab(local, '已安装与导入')
        self.local = QVBoxLayout(local)
        self.kind = QComboBox()
        self.kind.setObjectName('moduleKind')
        self.kind.addItems(['项目模块', '已安装的包', '标准库'])
        self.search = _line('moduleSearch', '筛选模块或包名')
        self.search.setClearButtonEnabled(True)
        self._row((self.kind, 0), (self.search, 1),
                  (button('查询已安装', 'moduleRefresh', self._refresh), 0), layout=self.local)
        self.files = QListWidget()
        self.files.setObjectName('moduleList')
        self.files.setUniformItemSizes(True)
        self.local.addWidget(self.files, 1)
        self.files.currentItemChanged.connect(self._select)
        self.kind.currentIndexChanged.connect(self._list)
        self.search.textChanged.connect(self._list)
        self.name = _line('moduleName', '模块名，如 math 或 my_tools')
        self.alias = _line('moduleAlias', '别名（可选）', 128)
        self._row((label('import'), 0), (self.name, 2), (label('as'), 0), (self.alias, 1),
                  (button('插入导入语句', 'moduleInsert', self._insert, 'primary'), 0), layout=self.local)
        self._row((button('添加 .py 文件', 'moduleAddFiles', self._add), 0),
                  (button('本地 .whl', 'moduleWheel', self._wheel), 0), (QWidget(), 1),
                  (button('关闭', 'moduleClose', self.reject), 0))
        self._list()
        self.name.setText(suggested)
        if suggested:
            self.pages.setCurrentIndex(1)
        else:
            self.package.setFocus()
        self.status.setText(f'插入目标  {self.active}' if self.active else '请先打开可编辑文件。')

    def _row(self, *items, layout=None):
        line = QHBoxLayout()
        for widget, stretch in items:
            line.addWidget(widget, stretch)
        (self.body if layout is None else layout).addLayout(line)

    def _same_project(self):
        runner = getattr(getattr(self.host, 'bottom', None), 'runner', None)
        if runner and runner.busy:
            self.status.setText('请先等待程序运行结束，或先停止程序。')
            return False
        if self.host.revision.get('project_id') != self.project or not self.host.editable:
            self.status.setText('当前项目或版本已切换，请重新打开模块管理。')
            return False
        return True

    def _list(self, *_):
        self.files.clear()
        mode = self.kind.currentIndex()
        if mode == 0:
            rows = [(name, '', path) for path in self.host.sources if path != self.active
                    and (name := modules.module_name(path))]
        elif mode == 1:
            rows = [(name, f'{package}   {version}', '') for package, version, name in self.packages]
        else:
            rows = [(name, '', '') for name in sorted(sys.stdlib_module_names) if not name.startswith('_')]
        query = self.search.text().strip().casefold()
        for name, package, path in rows:
            text = f'{name}      {package or path}'.rstrip()
            if query in text.casefold():
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, name)
                self.files.addItem(item)
        if not self.files.count():
            empty = ['点击「添加 .py 文件」导入本地模块。', '点击「查询已安装」读取当前解释器的包。', '未找到标准库模块。']
            item = QListWidgetItem('没有匹配项' if query else empty[mode])
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.files.addItem(item)

    def _select(self, current, _previous):
        if current and (name := current.data(Qt.ItemDataRole.UserRole)):
            self.name.setText(name)

    def _insert(self):
        if not self._same_project():
            return
        editor = self.host.tabs.currentWidget()
        if not editor or editor.isReadOnly() or self.host.active_path() != self.active:
            self.status.setText('请先打开一个可编辑的 Python 文件。')
            return
        name = self.name.text().strip()
        if name and name == modules.module_name(self.active):
            self.status.setText('不能将当前文件导入自身。')
            return
        try:
            line, text = modules.insertion(editor.source_text(), name, self.alias.text().strip())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        cursor = QTextCursor(editor.document())
        if line < editor.blockCount():
            cursor.setPosition(editor.document().findBlockByNumber(line).position())
        else:
            cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        editor.setTextCursor(cursor)
        self.accept()
        editor.setFocus()

    def _add(self):
        if not self._same_project():
            return
        paths, _ = QFileDialog.getOpenFileNames(self, '添加 Python 模块', '', 'Python 源文件 (*.py *.pyw)')
        if not paths:
            return
        location = self.host.revision.get('source_path') or '工作台副本'
        text = f'将 {len(paths)} 个文件复制到项目根目录？\n{location}\n不会覆盖同名文件。'
        self.confirm('添加本地模块', text, '确认添加', 'moduleAddConfirm',
                     lambda: self._append(paths))

    def _append(self, paths):
        if not self._same_project():
            return
        host, project, active = self.host, self.project, self.active
        first = Path(paths[0]).name

        def append():
            if host.revision.get('project_id') != project or not host.require_latest() or host.drafts():
                return
            work, revision = host.work, host.revision['revision_id']

            def done():
                if active and host.revision.get('project_id') == project:
                    host.show_dialog(ModuleDialog(host, modules.module_name(first)))

            host.import_job(lambda: work.append_files(revision, modules.read_modules(paths)), active or first, done)

        self.accept()
        QTimer.singleShot(0, host, lambda: host.ensure_saved(append))

    def _choose(self):
        self.host.open_interpreters(on_change=self._changed)

    def _changed(self, info):
        if not self._same_project():
            return
        self.python = info['python']
        self.target.setText(self.python)
        self.target.setToolTip(self.python)
        self.packages = []
        self.browser.environment(self.python, [])
        self._list()
        self.details.setText('已切换项目解释器。点击「查询已安装」可查看新环境的包。')
        self.status.clear()

    def _refresh(self):
        if not self.python:
            self.kind.setCurrentIndex(2)
            self.status.setText('内置解释器仅提供标准库。可点击「项目环境」创建虚拟环境。')
            return
        self._inspect(self.python, show_installed=True)

    def _inspect(self, python, *, show_installed=False):
        if not self._same_project():
            return
        text = f'将启动以下解释器查询包，并将它设为当前项目的运行解释器。请只选择信任的程序。\n{python}'
        task = partial(modules.inspect_python, python)
        self.confirm('使用 Python 解释器', text, '确认使用', 'moduleChooseConfirm',
                     lambda: self.invoke(task, partial(self._use, show_installed=show_installed), '正在读取解释器信息…'))

    def _environment(self, package='', wheel=''):
        if not self._same_project():
            return
        from reviewdesk import bundled_environment

        directory, project = self.host.work.directory, self.project
        try:
            target = modules.project_python(directory, project)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        apply = bool(package or wheel)
        base = self.python
        if target.is_file():
            if not apply:
                self._inspect(str(target))
                return
            prepare = partial(modules.inspect_python, str(target))
            title = '使用已有项目环境'
        elif not base and bundled_environment.available():
            prepare = partial(bundled_environment.create_bundled, directory, project, confirmed=True)
            title = '用内置 Python 创建项目环境'
        else:
            if not base:
                base = modules.suggest_python()
            if not base:
                base, _ = QFileDialog.getOpenFileName(self, '选择本机 CPython 3.9 或更高版本', '', 'Python (python*.exe)')
            if not base:
                return
            title = f'创建项目环境\n基础解释器   {base}'
            prepare = partial(modules.create_environment, directory, project, base, confirmed=True)
        text = f'{title}\n{target}\n\n此环境将用于运行当前项目。'
        if apply:
            text += '\n\n' + self._install_info(package, wheel)

        def task():
            info = prepare()
            if not apply:
                return info
            if not info['virtual'] or Path(info['python']) != target:
                raise ValueError('目标解释器不属于此项目，已停止安装。')
            return modules.install_package(str(target), package, wheel=wheel, confirmed=True)

        def complete(info):
            if apply:
                self._installed(info, package, wheel)
            else:
                self._use(info)

        self.confirm('项目环境', text, '确认安装' if apply else '创建并使用',
                     'moduleInstallConfirm' if apply else 'moduleCreateConfirm',
                     lambda: self.invoke(task, complete, '正在准备项目环境并安装…' if apply else '正在准备项目环境…'))

    def _use(self, info, *, show_installed=False):
        if not self._same_project():
            return
        self.python = info['python']
        self.host.set_project_python(self.python)
        self.target.setText(self.python)
        self.target.setToolTip(self.python)
        self.packages = info['packages']
        self.browser.environment(self.python, self.packages)
        kind = '虚拟环境' if info['virtual'] else '共享环境'
        support = '' if info['pip'] else '   ·   未找到 pip'
        self.details.setText(f"Python {info['version']}   ·   {kind}   ·   已安装 {len(self.packages)} 个包{support}")
        self.search.clear()
        self.kind.setCurrentIndex(1)
        self._list()
        if show_installed:
            self.pages.setCurrentIndex(1)
        self.status.setText('当前环境已更新。')

    def _wheel(self):
        path, _ = QFileDialog.getOpenFileName(self, '安装本地 wheel', '', 'Python Wheel (*.whl)')
        if path:
            self._prepare_install('', path)

    def _install(self, package):
        self._prepare_install(package, '')

    @staticmethod
    def _install_info(package, wheel):
        source = '仅安装此文件，不自动安装依赖。' if wheel else '从 PyPI 下载兼容的二进制包及依赖。'
        return f'安装   {package or wheel}\n{source}只安装可信的包。'

    def _prepare_install(self, package, wheel):
        if not self._same_project():
            return
        try:
            modules.package_args(package, wheel)
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return
        if not self.python:
            self._environment(package, wheel)
            return
        target = Path(self.python)
        private = target.parent.name.lower() == 'scripts' and (target.parent.parent / 'pyvenv.cfg').is_file()
        text = self._install_info(package, wheel) + f'\n\n当前解释器\n{target}'
        if not private:
            text += '\n\n这个环境可能由多个项目共用，所做更改也会影响其他项目。'
        task = partial(modules.install_package, self.python, package, wheel=wheel,
                       confirmed=True, allow_shared=not private)
        done = partial(self._installed, package=package, wheel=wheel)
        self.confirm('安装 Python 包', text, '确认安装' if private else '确认修改共享环境', 'moduleInstallConfirm',
                     lambda: self.invoke(task, done, '正在安装，完成后将刷新包列表…'))

    def _installed(self, info, package, wheel):
        self.host.bottom.runner.revoke()
        self._use(info, show_installed=True)
        wanted = normalized(package.partition('==')[0] if package else Path(wheel).name.partition('-')[0])
        for index, (name, version, module) in enumerate(self.packages):
            if normalized(name) == wanted:
                self.files.setCurrentRow(index)
                self.name.setText(module)
                self.status.setText(f'{name} {version} 已安装到当前环境。核对导入名后可插入代码。')
                return
        self.status.setText('安装命令已结束，列表中未找到对应包。请核对当前环境。')
