"""Native acceptance editor for immutable suites and comparable local runs."""

import json
from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPlainTextEdit,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from reviewdesk import acceptance as api

from .generation_widgets import button, label
from .runtime_widgets import RuntimeDialog


def _table(name, columns, stretch):
    table = QTableWidget(0, len(columns))
    table.setObjectName(name)
    table.setHorizontalHeaderLabels(columns)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    header = table.horizontalHeader()
    header.setMinimumSectionSize(70)
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    for index in stretch:
        header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
    return table


class AcceptanceDialog(RuntimeDialog):
    """Extract examples locally. Saving and executing are independent actions."""

    def __init__(self, host):
        super().__init__(host, 'acceptance', '验收测试')
        self.draft = []
        self.current: dict | None = None
        self.latest = None
        self.runs = []
        self.suggestions = []
        layout = QVBoxLayout(self)
        layout.addWidget(label('验收测试', 'heading'))
        layout.addWidget(label('写下输入和预期结果，逐条核对后保存套件。再次运行同一套件即可比较修改前后的结果。', 'muted'))
        top = QHBoxLayout()
        self.selector = QComboBox()
        self.selector.setObjectName('acceptSuite')
        self.selector.addItem('新建套件')
        self.selector.currentIndexChanged.connect(self._select)
        top.addWidget(self.selector, 1)
        self.copy = button('复制为新套件', 'acceptCopy', self._copy)
        top.addWidget(self.copy)
        layout.addLayout(top)

        self.tools = QWidget()
        tools = QHBoxLayout(self.tools)
        tools.setContentsMargins(0, 0, 0, 0)
        self.prompt = QLineEdit()
        self.prompt.setObjectName('acceptPrompt')
        self.prompt.setMaxLength(4000)
        self.prompt.setPlaceholderText('输入 95 返回 优秀；输入 5 输出 10。留空从已保存的需求提取')
        tools.addWidget(self.prompt, 1)
        tools.addWidget(button('提取用例', 'acceptExtract', self._extract))
        tools.addWidget(button('添加一条', 'acceptAdd', self._add))
        layout.addWidget(self.tools)
        layout.addWidget(label('函数输入可为中文或 JSON。用 [95,1] 传多个参数，用 [] 表示无参数。比较时忽略末尾换行，保留空格。', 'muted'))
        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        self.cases = _table('acceptCases', ['方式', '文件', '函数名', '输入', '预期结果', '操作'], [1, 3, 4])
        self.cases.setColumnWidth(0, 118)
        self.cases.setColumnWidth(2, 120)
        self.cases.setColumnWidth(5, 76)
        self.cases.verticalHeader().setDefaultSectionSize(76)
        split.addWidget(self.cases)
        report = QWidget()
        output = QVBoxLayout(report)
        output.setContentsMargins(0, 6, 0, 0)
        self.comparison = label('', 'muted')
        self.comparison.setObjectName('acceptComparison')
        output.addWidget(self.comparison)
        self.results = _table('acceptResults', ['上次', '本次', '变化', '实际结果', '失败原因'], [3, 4])
        self.results.itemSelectionChanged.connect(self._selection)
        output.addWidget(self.results)
        split.addWidget(report)
        split.setSizes([270, 190])
        layout.addWidget(split, 1)

        self.status.setObjectName('acceptStatus')
        layout.addWidget(self.status)
        footer = QHBoxLayout()
        self.repair = button('为失败项写修复需求', 'acceptRepair', self._repair)
        self.confirm = button('确认保存套件', 'acceptConfirm', self._confirm, 'primary')
        self.run = button('运行验收', 'acceptRun', self._run, 'primary')
        self.dismiss = button('关闭', 'acceptClose', self.reject)
        footer.addWidget(self.repair)
        footer.addStretch()
        for action in (self.confirm, self.run, self.dismiss):
            footer.addWidget(action)
        layout.addLayout(footer)
        self._lock(True, '正在读取验收记录…')
        host.async_call(partial(api.history, host.work, self.revision_id), self._loaded, self._error)

    def _lock(self, busy, message):
        self.busy = busy
        self.status.setText(str(message)[:550])
        for widget in (self.selector, self.tools, self.cases, self.dismiss, self.copy, self.confirm, self.run):
            widget.setEnabled(not busy)
        self.copy.setVisible(bool(self.current))
        self.confirm.setVisible(not self.current)
        self.tools.setVisible(not self.current)
        self.run.setEnabled(not busy and bool(self.current))
        self._selection()

    def _error(self, message):
        self._lock(False, message)

    @staticmethod
    def _title(suite):
        return f"{suite['created_at'][:19].replace('T', ' ')}  ·  {len(suite['cases'])} 条  ·  {suite['id'][:8]}"

    def _loaded(self, data):
        self.suggestions = data['suggestions']
        self.runs = data['runs']
        self.draft = self.suggestions or [self._blank()]
        for suite in data['suites']:
            self.selector.addItem(self._title(suite), suite)
        if data['suites']:
            self.current = data['suites'][0]
            self.selector.setCurrentIndex(1)
        else:
            self._select()

    def _blank(self):
        return {'path': self.entry, 'mode': 'stdio', 'function': '', 'input': '', 'expected': ''}

    def _select(self):
        if self.current is None and self.cases.rowCount():
            self.draft = self._read()
        self.current = self.selector.currentData()
        self._rows(self.current['cases'] if self.current else self.draft)
        history = [run for run in self.runs if self.current and run['suite_id'] == self.current['id']]
        self._report(*history[:2])

    def _copy(self):
        if not self.current:
            return
        self.draft = self.current['cases']
        self.selector.setCurrentIndex(0)

    def _rows(self, cases):
        editable = self.current is None
        self.cases.setRowCount(0)
        self.cases.setRowCount(len(cases))
        self.cases.setColumnHidden(5, not editable)
        for i, case in enumerate(cases):
            mode = QComboBox()
            mode.setObjectName(f'acceptMode{i}')
            mode.addItems(['控制台', '函数'])
            mode.setCurrentIndex(int(case['mode'] == 'function'))
            path = QComboBox()
            path.setObjectName(f'acceptPath{i}')
            path.addItems(self.paths)
            if case['path'] not in self.paths:
                path.addItem(case['path'])
            path.setCurrentText(case['path'])
            name = QLineEdit(case['function'])
            name.setObjectName(f'acceptFunction{i}')
            name.setMaxLength(128)
            name.setEnabled(mode.currentIndex() == 1)
            mode.currentIndexChanged.connect(lambda index, field=name: field.setEnabled(index == 1))
            raw = QPlainTextEdit()
            raw.setObjectName(f'acceptInput{i}')
            expected = QPlainTextEdit()
            expected.setObjectName(f'acceptExpected{i}')
            for field, key in ((raw, 'input'), (expected, 'expected')):
                field.setPlainText(case[key])
                field.setTabChangesFocus(True)
                field.setReadOnly(not editable)
            name.setReadOnly(not editable)
            mode.setEnabled(editable)
            path.setEnabled(editable)
            delete = button('删除', f'acceptDelete{i}', partial(self._delete, i))
            for col, widget in enumerate((mode, path, name, raw, expected, delete)):
                self.cases.setCellWidget(i, col, widget)

    def _read(self):
        cases = []
        for i in range(self.cases.rowCount()):
            mode, path, name, raw, expected = (self.cases.cellWidget(i, col) for col in range(5))
            function = mode.currentIndex() == 1
            cases.append({'path': path.currentText(), 'mode': 'function' if function else 'stdio',
                          'function': name.text().strip() if function else '',
                          'input': raw.toPlainText(), 'expected': expected.toPlainText()})
        return cases

    def _delete(self, index):
        cases = self._read()
        del cases[index]
        self._rows(cases)

    def _add(self):
        cases = self._read()
        if len(cases) >= api.CASE_LIMIT:
            return self._error('每套最多 10 条。')
        self._rows(cases + [self._blank()])
        self.cases.scrollToBottom()

    def _extract(self):
        text = self.prompt.text().strip()
        if not text:
            return self._extracted(self.suggestions)
        program = dict(self.host.revision['program'], generation={'requirements': [
            {'text': text, 'path': self.entry, 'start_line': 1}]})
        work = self.host.work
        self._lock(True, '正在本机提取用例…')
        self.host.async_call(lambda: api._suggest(program, api._keys(work)), self._extracted, self._error)

    def _extracted(self, suggestions):
        if not suggestions:
            return self._error('没有找到示例。请填写“输入 95 返回 优秀”或“输入 5 输出 10”。')
        cases = self._read()
        if cases == [self._blank()]:
            cases = []
        merged = cases + [case for case in suggestions if case not in cases]
        self._rows(merged[:api.CASE_LIMIT])
        self._lock(False, '最多保留 10 条。请检查输入、预期、文件与函数名，使用虚构测试数据。')

    def _saved(self):
        context = self.host.context()
        if context['revision_id'] != self.revision_id or context.get('drafts'):
            host = self.host
            self.handoff(lambda: host.ensure_saved(host.open_acceptance))
            return False
        return True

    def _confirm(self):
        if self.current or self.busy or not self._saved():
            return
        task = partial(api.confirm_suite, self.host.work, revision_id=self.revision_id, cases=self._read())
        self._lock(True, '正在保存本套用例…')
        self.host.async_call(task, self._confirmed, self._error)

    def _confirmed(self, suite):
        self.selector.insertItem(1, self._title(suite), suite)
        self.selector.setCurrentIndex(1)
        self.status.setText('已保存套件，尚未运行。需要修改时可复制为新套件。')

    def _run(self):
        if self.busy or not self.current or not self._saved():
            return
        self._lock(True, '等待确认…')
        count = len(self.current['cases'])
        text = f'使用内置 Python 在独立临时副本执行 {count} 条用例？每条限时 3 秒。结果将保存在本机。'
        self.consent('acceptConsent', text, self._execute, lambda: self._error('已取消，未运行验收。'))

    def _execute(self):
        if not self.current or self.host.context()['revision_id'] != self.revision_id:
            return self._error('请重新选择当前项目的验收套件。')
        self._lock(True, '正在逐条执行验收，请等待完成…')
        task = partial(api.start_run, self.host.work, revision_id=self.revision_id,
                       suite_id=self.current['id'], confirmed=True)
        self.host.job(task, self._completed, self._error)

    def _completed(self, result):
        self.runs.insert(0, result)
        self._report(result, result['previous'])

    def _report(self, latest=None, previous=None):
        self.latest = latest
        self.results.setRowCount(0)
        self.results.setVisible(bool(latest))
        if latest is None:
            self.comparison.setText('同一套件运行两次后可查看变化。')
            return self._lock(False, '本套件暂无运行记录。' if self.current else '请核对用例并保存。保存不会运行程序。')
        info = f"最近一次 · 版本 {latest['revision_id'][:8]} · {latest['created_at'][:19].replace('T', ' ')}"
        if previous:
            info += f"    上次 · 版本 {previous['revision_id'][:8]} · 通过 {previous['passed']}/{previous['total']}"
        self.comparison.setText(info)
        self.results.setRowCount(latest['total'])
        fail = None
        for i, item in enumerate(latest['results']):
            old = previous['results'][i]['passed'] if previous else None
            passed = item['passed']
            if not passed and fail is None:
                fail = i
            change = '首次' if old is None else '不变' if old == passed else '新通过' if passed else '退步'
            values = ('—' if old is None else '通过' if old else '失败', '通过' if passed else '失败',
                      change, item['actual'], item['error'])
            for col, value in enumerate(values):
                self.results.setItem(i, col, QTableWidgetItem(value))
        self.results.resizeRowsToContents()
        if fail is not None:
            self.results.selectRow(fail)
        suffix = '（历史版本，请重新验收）' if latest['revision_id'] != self.revision_id else ''
        self._lock(False, f"通过 {latest['passed']}/{latest['total']}{suffix}")

    def _selection(self):
        row = self.results.currentRow()
        self.repair.setEnabled(bool(not self.busy and self.latest and self.latest['revision_id'] == self.revision_id
                                    and row >= 0 and not self.latest['results'][row]['passed']))

    def _repair(self):
        row = self.results.currentRow()
        if not self.current or row < 0 or not self.repair.isEnabled():
            return
        case = self.current['cases'][row]
        target = case['function'] or '控制台程序'
        raw, expected = [json.dumps(case[key], ensure_ascii=False)[:800] for key in ('input', 'expected')]
        text = f'请修复第 {row + 1} 条验收用例，保留其他已通过的行为。\n{target} 输入 {raw} 时预期为 {expected}。'
        self.handoff(partial(self.host.append_requirement, text.replace('##', '＃＃'), case['path']))
