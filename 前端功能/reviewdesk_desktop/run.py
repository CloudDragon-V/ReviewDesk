"""Native compile diagnostics and a supervised, docked Python console."""

import os
import re
from functools import partial

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from reviewdesk.analysis import PYTHON_SUFFIXES

from .console_output import update_output
from .generation_widgets import reader
from .run_config import RunConfig, tool
from .runtime_widgets import confirm_run

_HINTS = {
    'TypeError': '检查实参的类型、数量和顺序，以及是否对空值执行了操作。',
    'ValueError': '检查输入格式、取值范围和类型转换，补上无效输入的处理。',
    'NameError': '检查名称拼写、导入和作用域，确保使用前已完成定义。',
    'KeyError': '确认字典中存在这个键，并考虑缺失时的默认行为。',
    'IndexError': '检查序列长度、空列表和下标边界。',
    'ZeroDivisionError': '处理除数为零的情况，包括空数据求平均值。',
    'FileNotFoundError': '检查工作目录和资源文件，确认文件名和相对路径正确。',
    'ModuleNotFoundError': '核对模块名和导入路径。第三方库需要选择已安装依赖的解释器。',
    'ImportError': '核对导入成员、模块版本和循环导入。',
    'AttributeError': '确认对象是否为空，并检查它是否具有所访问的属性。',
    'EOFError': '检查 input() 的调用次数，在标准输入中按行补齐所需数据。',
    'RecursionError': '检查递归的结束条件，必要时改为循环。',
    'AssertionError': '核对断言前的数据和边界条件。',
    'RuntimeError': '检查出错前的状态与调用顺序，补充异常处理。',
}


def failure_hint(record):
    """Only carry a known error category into the editable repair draft."""
    if record['status'] == 'timed_out':
        return '程序运行超时。请检查循环是否能结束、输入是否充分，以及高耗时操作。'
    if record['status'] != 'failed':
        return ''
    last = record['stderr'].rstrip().split('\n')[-1].split(':', 1)[0]
    if last in _HINTS:
        return f'运行失败（{last}）。{_HINTS[last]}'
    return '程序异常退出。请检查入口文件、相关调用和错误输出，修复后保留原有功能。'


def traceback_position(record, paths):
    """Use lexical comparison only. A child cannot direct the editor to an external file."""
    allowed = {os.path.normcase(os.path.normpath(os.path.join(record['cwd'], path))): path for path in paths}
    position = None
    for match in re.finditer(r'^[ \t]*File "([^"\r\n]+)", line ([0-9]{1,8})', record['stderr'], re.MULTILINE):
        path = allowed.get(os.path.normcase(os.path.normpath(match[1])))
        if path and int(match[2]) > 0:
            position = path, int(match[2])
    return position


class RunPanel(QWidget):
    """Run a saved snapshot on explicit request, without opening a second workspace."""

    def __init__(self, panel):
        super().__init__(panel)
        self.setObjectName('runPanel')
        self.panel = panel
        self.host = panel.host
        self.revision_id = None
        self.run_id = None
        self.busy = False
        self.trusted = set()
        self.last_output = None
        self.last_run = self.repair_info = None
        self.last_entry = ''
        self.poll = QTimer(self)
        self.poll.setInterval(160)
        self.poll.timeout.connect(self._refresh)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(7, 2, 7, 2)
        bar.setSpacing(3)
        layout.addLayout(bar)
        self.repeat = tool('重新运行', 'runAgain', self.rerun, 'history', '#86e9cb')
        self.stop = tool('停止', 'runStop', self.stop_run)
        self.stop.setToolTip('停止程序及其子进程   Ctrl+F2')
        self.check = tool('检查语法', 'runCompile', lambda: self.start(launch=False))
        self.generate = tool('去生成需求', 'runGenerate', self._generate, 'assistant')
        self.repair = tool('写修复需求', 'runRepair', self._repair, 'write')
        self.more = tool('更多运行配置', 'runMore', self.configure, 'settings')
        self.more.setCheckable(True)
        self.modules = tool('模块管理', 'runModules', self._modules, 'python')
        self.revoke_button = tool('取消信任', 'runRevoke', self.revoke)
        for widget in (self.repeat, self.stop, self.check, self.generate, self.repair):
            bar.addWidget(widget)
        bar.addStretch()
        for widget in (self.revoke_button, self.modules, self.more):
            bar.addWidget(widget)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.output = reader('bottomRunOutput', code=True)
        self.output.setPlaceholderText('点击上方「运行」或按 F5。需要参数、标准输入或第三方库时可展开配置。')
        self.diagnostics = QListWidget()
        self.diagnostics.setObjectName('runDiagnostics')
        self.diagnostics.itemActivated.connect(self._locate)
        self.diagnostics.itemClicked.connect(self._locate)
        self.config = RunConfig(self.host)
        self.config.file.currentIndexChanged.connect(self.entry_changed)
        for widget in (self.output, self.diagnostics, self.config):
            self.pages.addWidget(widget)
        self.generate.hide()
        self.repair.hide()
        self.revoke_button.hide()
        self._lock(False)

    def sync(self, project_changed):
        """Drop results on revision changes. Never reuse inputs across projects."""
        revision = self.host.revision
        self.revision_id = revision.get('revision_id')
        self.paths = [s['path'] for s in revision.get('sources', []) if s['path'].lower().endswith(PYTHON_SUFFIXES)]
        self.last_entry = ''
        self.last_run = self.repair_info = None
        self.generate.hide()
        self.repair.hide()
        self.output.clear()
        self.last_output = None
        self.output.setToolTip('')
        self.diagnostics.clear()
        self.config.sync(self.paths, project_changed)
        self._view(self.output)
        self._lock(False)

    def _view(self, page):
        expanded = page is self.config
        self.more.setChecked(expanded)
        self.more.setText('返回控制台' if expanded else '更多运行配置')
        self.pages.setCurrentWidget(page)

    def entry_path(self, active=None):
        """Resolve the configured choice without reading or collecting editor drafts."""
        if not self.revision_id or not self.paths:
            return ''
        if path := self.config.file.currentData():
            return path
        if active is None:
            getter = getattr(self.host, 'active_path', None)
            active = getter() if callable(getter) else self.host.context().get('active_path')
        return active if active in self.paths else ''

    def entry_changed(self):
        if not self.busy:
            self._status('')

    def configure(self, visible=True, entry=''):
        if self.busy:
            return
        if entry:
            target = self.entry_path(entry)
            self._status(f'代码已应用    ·    F5 运行 {target}' if target else '代码已应用，请选择 Python 入口')
        self.panel._select(1)
        self._view(self.config if visible else (self.diagnostics if self.diagnostics.count() else self.output))

    def _modules(self):
        self.config.commit()
        self.host.open_modules()

    def revoke(self):
        self.trusted.discard(self._scope())
        self.revoke_button.hide()

    def _scope(self):
        revision = self.host.revision
        return (revision.get('project_id'), revision.get('source_path'), self.host.run_settings['python_executable'])

    def _status(self, text):
        self.panel.run_status = text
        self.panel._status()

    def _lock(self, busy):
        self.busy = busy
        enabled = not busy and bool(self.revision_id) and self.host.editable
        for widget in (self.config, self.check, self.more, self.generate, self.repair, self.modules):
            widget.setEnabled(enabled)
        self.repeat.setEnabled(bool(self.last_entry) and enabled)
        self.stop.setEnabled(bool(self.run_id))
        self.revoke_button.setVisible(not busy and self._scope() in self.trusted)

    def _error(self, message):
        self._view(self.output)
        self.output.setPlainText(str(message)[:800])
        self._status('未运行')
        self._lock(False)

    def rerun(self):
        if self.last_entry:
            self.start(entry=self.last_entry)

    def start(self, *, launch=True, entry=''):
        if not self.revision_id or self.host.busy or not self.host.editable:
            return
        self.panel._select(1)
        if self.busy:
            return
        self.config.commit()
        context = self.host.context()
        path = entry or self.entry_path(context['active_path'])
        if launch and path not in self.paths:
            return self._error('请先打开一个 Python 文件，或在更多运行配置中指定入口。')
        self._lock(True)
        self._status('正在检查项目语法…')
        self.last_run = self.repair_info = None
        self.generate.hide()
        self.repair.hide()
        self.panel.position = None
        self.panel.locate.hide()
        self.diagnostics.clear()
        self.output.setPlainText(f'正在检查项目语法…    入口 {path}' if launch else '正在检查项目语法…')
        self.output.setToolTip('')
        self._view(self.output)
        task = partial(self.host.work.execution().compile, self.revision_id, context['drafts'])
        self.host.async_call(task, partial(self._checked, context, path if launch else ''), self._error)

    def _matches(self, context):
        return (not self.host.busy and self.host.editable
                and self.host.revision.get('revision_id') == self.revision_id == context['revision_id']
                and self.host.context() == context)

    def _has_drafts(self, context):
        # Compilation only sees Python buffers. Resource files also need saving.
        drafts = getattr(self.host, 'drafts', None)
        return bool(context['drafts'] or (callable(drafts) and drafts()))

    def _checked(self, context, path, result):
        if not self._matches(context):
            return self._error('检查期间代码已变化，请重新运行。')
        for issue in [*result['requirements'], *result['diagnostics']]:
            line = issue.get('start_line') or issue.get('line') or 1
            target = issue.get('path', '')
            text = issue.get('text') or issue.get('message', '')
            item = QListWidgetItem(f'{target}  第 {line} 行    {text[:600]}')
            if target in self.paths:
                item.setData(Qt.ItemDataRole.UserRole, (target, line))
            self.diagnostics.addItem(item)
        if result['requirements'] or not result['ok']:
            count = len(result['requirements'])
            self._status(f'还有 {count} 条需求待实现' if count else '编译未通过，点击问题定位')
            self.generate.setVisible(bool(count))
            self.diagnostics.setCurrentRow(0)
            self._view(self.diagnostics)
            self._lock(False)
            return
        if not path:
            text = f"编译检查通过，共 {result['files_checked']} 个文件。"
            self._status('检查通过')
            self.output.setPlainText(text + ('已检查未保存草稿。' if context['drafts'] else ''))
            self._lock(False)
            return
        scope = self._scope()
        pending = self._has_drafts(context)
        if scope in self.trusted and not pending:
            return self._authorized(context, path, scope, False)
        where = '项目原目录' if scope[1] else '项目工作目录'
        text = f'在{where}运行 {path}？\n解释器    {scope[2] or "内置 Python（标准库）"}'
        if pending:
            text += '\n将先保存全部草稿' + ('并写回本机源文件。' if scope[1] else '。')
        self._status('等待确认')
        self.output.setPlainText(f'语法检查通过，等待确认运行 {path}。')
        confirm_run(self, 'runConsent', text, partial(self._authorized, context, path, scope),
                    lambda: self._error('已取消，未运行程序。'), allow_trust=scope not in self.trusted,
                    caption='保存并运行' if pending else '确认运行')

    def _authorized(self, context, path, scope, trust):
        if not self._matches(context) or self._scope() != scope:
            return self._error('代码或解释器已变化，请重新运行。')
        params = self.config.parameters()

        def launch():
            if (self._scope() != scope or self._has_drafts(self.host.context()) or not self.host.editable
                    or self.host.revision.get('revision_id') != self.revision_id):
                return self._error('保存状态已变化，请重新检查。')
            if trust:
                self.trusted.add(scope)
            self.last_entry = path
            self.repeat.setToolTip(f'重新运行 {path}    Ctrl+Shift+F10')
            self.panel._select(1)
            self._view(self.output)
            self._lock(True)
            self._status('正在启动 Python…')
            self.output.setPlainText(f'正在启动 {path}…')
            task = partial(self.host.work.execution().start, self.revision_id, path, *params, desktop=True)
            self.host.async_call(task, self._started, self._error)

        if self._has_drafts(context):
            self._lock(False)
            self._status('保存完成后运行')
            self.host.save_all(launch)
        else:
            launch()

    def _started(self, identifier):
        self.run_id = identifier
        self.last_output = None
        self.stop.setEnabled(True)
        self.last_run = None
        self.poll.start()
        self._refresh()

    def _refresh(self):
        if self.run_id:
            self._render(self.host.work.execution().get(self.run_id))

    def _render(self, result):
        running = result['status'] == 'running'
        previous, self.last_run = self.last_run, result
        changed = not previous or any(previous[key] != result[key] for key in ('stdout', 'stderr', 'status'))
        current = (result['project_id'], result['revision_id']) == self.panel.identity
        if current:
            if changed:
                self._write(result)
            self.panel.show_run(result, traceback_position(result, self.paths) if not running else None)
        if running:
            if not self.poll.isActive():
                self.poll.start()
                self.stop.setEnabled(True)
            return
        self.poll.stop()
        self.run_id = None
        self._lock(False)
        refresh = getattr(self.host, 'refresh_project_files', None)
        if current and callable(refresh):
            refresh()

    def _write(self, result):
        self.output.setToolTip(f"工作目录  {result['cwd']}\n解释器  {result['interpreter']}")
        text = result['stdout']
        if result['stderr']:
            text += ('\n' if text else '') + '错误输出\n' + result['stderr']
        entry = result['entry_path']
        state = result['status']
        if state == 'running' and not text.strip():
            text = f'正在运行 {entry}，等待程序输出…  时限 {self.config.timeout.value()} 秒。'
        elif state == 'succeeded' and not text.strip():
            text = f'{entry} 正常结束，没有控制台输出。'
            suggested = self.config.recommended
            if suggested and suggested != entry:
                text += f'\n若要运行整个项目，请在「更多运行配置」中选择推荐入口 {suggested}。'
            else:
                text += '\n请查看项目生成的文件，或用 print(...) 显示结果。'
        elif state != 'running':
            if message := failure_hint(result):
                where = traceback_position(result, self.paths) or (entry, 1)
                self.repair_info = (where, message)
                self.repair.show()
                text += '\n' + message
            text = (text.rstrip('\r\n') + '\n\n' if text else '') + f"{entry}    ·    {result['message']}"
            if state == 'timed_out':
                text += f'\n当前时限为 {self.config.timeout.value()} 秒。联网或计算耗时较长时，可在「更多运行配置」中调高。'
        self.last_output = update_output(self.output, self.last_output, text)

    def stop_run(self):
        if not self.run_id or not self.stop.isEnabled():
            return
        self.poll.stop()
        self.stop.setEnabled(False)
        self._status('正在停止程序及其子进程…')
        self.host.async_call(partial(self.host.work.execution().stop, self.run_id), self._render, self._stop_failed)

    def _stop_failed(self, error):
        self._status(str(error)[:500])
        self.stop.setEnabled(True)
        self.poll.start()

    def _locate(self, item):
        self.panel._jump(item.data(Qt.ItemDataRole.UserRole))

    def _generate(self):
        self.host.open_generation(guided=True)

    def _repair(self):
        if self.repair_info:
            (path, line), hint = self.repair_info
            self.host.append_requirement(f'请检查第 {line} 行附近及相关调用，修复运行问题并保留原功能。\n{hint}', path)
