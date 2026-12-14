"""Saved-version review, triage and manuals with explicit paid send confirmation."""

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QLineEdit,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from reviewdesk.openai_api import BUDGET_USD_TO_CNY
from reviewdesk.quality_dimensions import DIMENSION_LABELS

from .generation_widgets import button, label, reader
from .insight_widgets import InsightsDialog, Table, choices, row
from .model_picker import CloudCombo
from .price_display import UNKNOWN_PRICE, receipt_cost

STATUSES = {'new': '待核对', 'accepted': '已采纳', 'ignored': '已忽略'}
LEVELS = {'error': '错误', 'warning': '警告', 'info': '提示', 'high': '高', 'medium': '中', 'low': '低'}


def _history(combo, items, describe, preferred=None):
    combo.blockSignals(True)
    combo.clear()
    for item in items:
        combo.addItem(f"{item['created_at'][:19].replace('T', ' ')}  ·  {describe(item)}", item['id'])
    combo.setCurrentIndex(max(0, combo.findData(preferred)) if items else -1)
    combo.setEnabled(bool(items))
    combo.blockSignals(False)


class ReviewDialog(InsightsDialog):
    """Check a saved revision and inspect its report and document history."""

    def __init__(self, host: QWidget):
        super().__init__(host, 'review', '代码审查')
        self.setMinimumSize(780, 470)
        self.pending = self.report = self.manual = None
        self._review_ui(self.page('审查与报告'))
        self._manual_ui(self.page('项目说明书'))
        self.tabs.currentChanged.connect(self._tab_changed)

    def initial_load(self) -> None:
        self._load_reports()

    def _review_ui(self, layout):
        self.scope = choices('reviewScope')
        self.scope.addItem('全部文件', '')
        for path in self.paths:
            self.scope.addItem(path, path)
        self.ruff = QCheckBox('启用 Ruff')
        self.ruff.setObjectName('reviewRuff')
        self.ruff.setChecked(True)
        self.local = button('本地审查', 'reviewLocal', self._local, 'primary')
        self.options = QWidget()
        form = QVBoxLayout(self.options)
        form.setContentsMargins(0, 0, 0, 0)
        line = row(label('范围'), self.scope, self.ruff)
        line.setStretch(1, 1)
        self.dimensions = {}
        for key, text in DIMENSION_LABELS.items():
            check = QCheckBox(text)
            check.setChecked(True)
            self.dimensions[key] = check
            line.addWidget(check)
        line.addWidget(self.local)
        form.addLayout(line)
        self.model = CloudCombo(self.host, 'reviewModel')
        self.model.populate(self.host.model)
        self.budget = QSpinBox()
        self.budget.setObjectName('reviewBudget')
        self.budget.setRange(256, 32000)
        self.budget.setSingleStep(1000)
        self.budget.setValue(6000)
        self.preview = button('预览 AI 审查', 'reviewPreview', self._preview)
        models = row(self.model, label('上下文预算'), self.budget,
                     self.preview, button('设置密钥', 'reviewSettings', self._settings))
        models.setStretch(0, 1)
        form.addLayout(models)
        layout.addWidget(self.options)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        report, send = QWidget(), QWidget()
        self.stack.addWidget(report)
        self.stack.addWidget(send)
        self._report_ui(QVBoxLayout(report))
        preview = QVBoxLayout(send)
        self.price = label()
        self.price.setObjectName('reviewPrice')
        self.preview_text = reader('reviewPreviewText', True)
        self.send = button('确认发送并审查', 'reviewConfirm', self._confirm_review, 'primary')
        preview.addWidget(self.price)
        preview.addWidget(label('请核对以下将发送的上下文。自动脱敏可能遗漏敏感信息，确认后将请求模型并可能产生费用。', 'muted'))
        preview.addWidget(self.preview_text, 1)
        preview.addLayout(row(None, button('取消发送', 'reviewCancel', self._cancel), self.send))
        self._cancel()

    def _report_ui(self, layout):
        layout.setContentsMargins(0, 0, 0, 0)
        self.history = choices('reviewHistory')
        self.history.setPlaceholderText('当前版本暂无报告')
        self.history.currentIndexChanged.connect(self._open_report)
        self.download = button('导出 Markdown', 'reviewExport', lambda: self._export_report('md'))
        self.json = button('导出 JSON', 'reviewJson', lambda: self._export_report('json'))
        line = row(label('审查历史'), self.history, self.download, self.json)
        line.setStretch(1, 1)
        layout.addLayout(line)
        self.summary = label('', 'muted')
        self.summary.setObjectName('reviewSummary')
        layout.addWidget(self.summary)
        self.findings = Table('reviewFindings', ['问题', '文件与行号', '级别', '核对状态'], lambda f: (
            f['title'], f"{f['path']}:{f['start_line']}", LEVELS.get(f['severity'], f['severity']),
            STATUSES.get(f['status'], f['status'])))
        self.findings.setColumnWidth(1, 160)
        self.findings.setColumnWidth(2, 60)
        self.findings.setColumnWidth(3, 88)
        self.findings.selectionModel().currentRowChanged.connect(self._show_finding)
        self.findings.doubleClicked.connect(self._locate)
        self.details = reader('reviewDetails')
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.findings)
        split.addWidget(self.details)
        split.setSizes([590, 390])
        layout.addWidget(split, 1)
        self.locator = button('定位源码', 'reviewLocate', self._locate)
        self.decision = choices('reviewStatus')
        for key, name in STATUSES.items():
            self.decision.addItem(name, key)
        self.note = QLineEdit()
        self.note.setMaxLength(1000)
        self.note.setObjectName('reviewNote')
        self.note.setPlaceholderText('记录采纳或忽略的理由，不修改代码')
        self.save = button('保存核对', 'reviewSaveStatus', self._triage)
        layout.addLayout(row(self.locator, self.decision, self.note, self.save))
        self._display(None)

    def _manual_ui(self, layout):
        self.manuals = choices('manualHistory')
        self.manuals.setPlaceholderText('当前版本暂无说明书')
        self.manuals.currentIndexChanged.connect(self._open_manual)
        self.manual_export = button('导出 Markdown', 'manualExport', self._export_manual)
        self.manual_zip = button('导出分册 ZIP', 'manualBundle', self._export_parts)
        self.manual_reader = reader('manualText')
        self.manual_detail = choices('manualDetail')
        self.manual_detail.addItem('简要说明', 'summary')
        self.manual_detail.addItem('详细说明', 'detailed')
        self.manual_create = button('生成本地说明书', 'manualGenerate', self._generate_manual, 'primary')
        self.manual_create.setEnabled(bool(self.paths))
        layout.addLayout(row(label('从已保存代码提取模块、函数、调用与变量说明，不调用模型。', 'muted'), None,
                             self.manual_detail, self.manual_create))
        line = row(label('说明书历史'), self.manuals, self.manual_export, self.manual_zip)
        line.setStretch(1, 1)
        layout.addLayout(line)
        layout.addWidget(self.manual_reader, 1)
        self._display_manual(None)

    def _settings(self):
        self.accept()
        self.host.open_settings()

    def _tab_changed(self, index):
        if index == 1:
            self._cancel()
            self._load_manuals()

    def _request(self, ai):
        dimensions = [key for key, check in self.dimensions.items() if check.isChecked()]
        if not dimensions:
            self.status.setText('请至少选择一个审查方向。')
            return None
        path = self.scope.currentData()
        payload = {'revision_id': self.revision_id, 'use_ai': ai, 'use_ruff': self.ruff.isChecked(),
                   'paths': [path] if path else [], 'review_dimensions': dimensions}
        if ai:
            payload.update(model=self.model.currentData(), budget=self.budget.value(), max_cost_cny=None)
        return payload

    def _local(self):
        request = self._request(False)
        if request:
            self._submit(request)

    def _preview(self):
        request = self._request(True)
        if not request:
            return
        work = self.work

        def ready(preview):
            self.pending = dict(request, preview_id=preview['preview_id'])
            self.options.setEnabled(False)
            self.stack.setCurrentIndex(1)
            self.send.setEnabled(True)
            price = UNKNOWN_PRICE
            if preview['estimated_cost_cny'] is not None:
                cny = Decimal(preview['estimated_cost_cny'])
                price = (f"保守估算 ¥{cny}（约 ${cny / BUDGET_USD_TO_CNY:.5f}）  ·  参考汇率 {BUDGET_USD_TO_CNY}"
                         f"\n估算于 {datetime.now():%Y-%m-%d %H:%M}  ·  单价核对于 {preview['price_checked_at']}  "
                         f"{preview['price_source']}")
            self.price.setText(f"{preview['model']}  ·  {len(preview['files'])} 个文件  ·  约 {preview['estimated_tokens']} Token"
                               f"  ·  {price}")
            self.preview_text.setPlainText(preview['context'])
            self.status.setText('预览有效期为十分钟。' + ' '.join(preview.get('limitations', []))[:350])

        self.invoke(lambda: work.preview_review(request), ready, '正在本机准备审查上下文…')

    def _cancel(self):
        self.pending = None
        self.stack.setCurrentIndex(0)
        self.options.setEnabled(True)
        self.local.setEnabled(bool(self.paths))
        self.preview.setEnabled(bool(self.paths))
        self.send.setEnabled(False)
        self.preview_text.clear()
        self.status.clear()

    def _confirm_review(self):
        if not self.pending or self.busy:
            return
        request = self.pending
        self._cancel()
        current = dict(self._request(True) or {}, preview_id=request['preview_id'])
        if request['revision_id'] != self.host.context()['revision_id'] or request != current:
            self.status.setText('版本或审查选项已变化，请重新预览。')
            return
        self._submit(request)

    def _submit(self, request):
        work = self.work
        request['client_request_id'] = uuid4().hex
        self.invoke(lambda: work.generate_review(request), lambda result: self._load_reports(result['review_id']),
                    '正在审查已保存版本…', job=True)

    def _load_reports(self, preferred=None):
        work, rev = self.work, self.revision_id

        def load():
            rows = work.list_reviews(rev)
            identifier = preferred or (rows[0]['id'] if rows else None)
            return rows, work.get_review(identifier) if identifier else None

        def loaded(result):
            rows, data = result
            _history(self.history, rows, lambda item: f"{item['mode']} · {item['finding_count']} 条问题", preferred)
            self._display(data)

        self.invoke(load, loaded, '正在读取审查历史…')

    def _open_report(self):
        identifier, work = self.history.currentData(), self.work
        self._display(None)
        if identifier:
            self.invoke(lambda: work.get_review(identifier), self._display, '正在读取报告…')

    def _display(self, data, index=0):
        self.report = data
        report = data['report'] if data else {}
        findings, usage = report.get('findings', []), report.get('usage', {})
        receipt = (f"输入 {usage['prompt_tokens']} / 输出 {usage['completion_tokens']} Token · {receipt_cost(usage)}"
                   if usage.get('actual') else usage.get('note') or '用量未知')
        self.summary.setText(f"{report.get('file_count', 0)} 个文件 · {len(findings)} 条问题 · {receipt}" if data else '可直接运行本地检查，或先预览模型审查范围。')
        self.findings.fill(findings, index)
        self.download.setEnabled(bool(data))
        self.json.setEnabled(bool(data))
        self.status.clear()
        self._show_finding()

    def _show_finding(self):
        item = self.findings.selected()
        for widget in (self.locator, self.decision, self.note, self.save):
            widget.setEnabled(bool(item))
        notes = self.report['report'].get('limitations', []) if self.report else []
        text = ''
        if item:
            self.decision.setCurrentIndex(self.decision.findData(item['status']))
            self.note.setText(item.get('judgment_note', ''))
            text = (f"{item['title']}\n{item['path']} · 第 {item['start_line']}–{item['end_line']} 行\n"
                    f"{item['source']}  {item.get('rule_id', '')}\n\n证据\n{item['evidence']}\n\n建议\n{item['recommendation']}")
            if item.get('condition'):
                text += '\n\n触发条件\n' + item['condition']
        else:
            self.note.clear()
            if self.report:
                text = '此报告没有可展示的问题。请核对检查范围及限制。'
        if notes:
            text += '\n\n检查限制\n' + '\n'.join(notes)
        if self.report:
            usage = self.report['report'].get('usage', {})
            if usage.get('actual'):
                text += f"\n\n模型回执\n{usage['model']}  ·  {usage.get('recorded_at', '')}\n"
                if usage.get('estimated_cost_cny') in (None, '未知'):
                    text += UNKNOWN_PRICE
                else:
                    text += f"估算单价来源（{usage.get('price_checked_at', '')}）\n{usage.get('price_source', '')}"
        self.details.setPlainText(text)

    def _locate(self):
        item = self.findings.selected()
        if item:
            self.locate(item['path'], item['start_line'])

    def _triage(self):
        if not self.report or not self.findings.selected():
            return
        work, identifier = self.work, self.report['id']
        index = self.findings.currentIndex().row()
        status, note = self.decision.currentData(), self.note.text()

        def saved(data):
            self._display(data, index)
            self.status.setText('核对状态已保存。')

        self.invoke(lambda: work.update_finding(identifier, index, status, note), saved, '正在保存核对状态…')

    def _export_report(self, extension):
        work, identifier = self.work, self.report['id']
        self.export('审查报告.' + extension, lambda: work.review_download(identifier, extension))

    def _generate_manual(self):
        work = self.work
        request = {'revision_id': self.revision_id, 'use_ai': False, 'detail': self.manual_detail.currentData()}
        self.invoke(lambda: work.generate_manual(request), lambda result: self._load_manuals(result['manual_id']),
                    '正在生成本地说明书…', job=True)

    def _load_manuals(self, preferred=None):
        store, rev = self.work.store, self.revision_id

        def load():
            rows = store.list_manuals(rev)
            identifier = preferred or (rows[0]['id'] if rows else None)
            return rows, store.get_manual(identifier) if identifier else None

        def loaded(result):
            rows, data = result
            _history(self.manuals, rows, lambda item: f"{item['character_count']} 字", preferred)
            self._display_manual(data)

        self.invoke(load, loaded, '正在读取说明书…')

    def _open_manual(self):
        identifier, store = self.manuals.currentData(), self.work.store
        self._display_manual(None)
        if identifier:
            self.invoke(lambda: store.get_manual(identifier), self._display_manual, '正在读取说明书…')

    def _display_manual(self, data):
        self.manual = data
        self.manual_reader.setPlainText(data['markdown'] if data else '')
        self.manual_export.setEnabled(bool(data))
        self.manual_zip.setVisible(bool(data and data.get('parts')))
        self.status.setText((data or {}).get('export_error') or '')

    def _export_manual(self):
        markdown = self.manual['markdown']
        self.export('项目说明书.md', lambda: markdown)

    def _export_parts(self):
        store, identifier = self.work.store, self.manual['id']
        self.export('项目说明书.zip', lambda: store.manual_bundle(identifier))
