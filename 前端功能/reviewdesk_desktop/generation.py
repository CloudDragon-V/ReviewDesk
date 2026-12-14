"""Native requirement preview, explicit generation and revision-aware proposal review."""

import re
from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from reviewdesk import generation_workflow as workflow
from reviewdesk.ollama_client import list_models

from .artifact_preview import ArtifactPreview, describe_actions
from .conversion import target_picker
from .generation_widgets import OperationDialog, button, label, reader
from .memory import MemoryDialog
from .model_picker import CloudCombo
from .motion import MotionStack
from .price_display import UNKNOWN_PRICE, receipt_cost


def _section(title, lines):
    return '\n\n' + title + '\n' + '\n'.join('•  ' + line for line in lines) if lines else ''


def _diagnostics(proposal):
    checks = proposal['checks']
    lines = ['静态检查已完成。' if checks['complete'] else '部分检查未完成，不能据此认定没有问题。']
    lines.extend(checks['warnings'])
    for key, title in [('new', '新增'), ('existing', '原有'), ('resolved', '已消除')]:
        lines.append(f'\n{title}  {len(checks[key])} 项')
        for item in checks[key]:
            lines.append(f"{item['path']}:{item['line']}:{item['column']}    {item['tool']} · {item['code']}")
            lines.append(item['message'])
            if key != 'resolved' and item['suggestion']:
                lines.append('建议  ' + item['suggestion'])
    return '\n'.join(lines) + _section('检查范围', proposal['warnings'])


def _receipt(proposal):
    if proposal['mode'] == 'extract':
        return '本机数据提取 · 未发送给模型，无 API 费用'
    if proposal['mode'] == 'demo':
        return '离线固定演示 · 未发送给模型，无 API 费用'
    usage = proposal['usage'] or {}
    local = proposal['mode'] == 'ollama'
    target = '本机 Ollama' if local else '云端模型'
    if not usage.get('actual'):
        return f'已发送至{target} · 用量未完整返回' + ('，无云端费用' if local else '，费用以服务商账单为准')
    cost = '无云端费用' if local else receipt_cost(usage)
    return f"已发送至{target} · 输入 {usage['prompt_tokens']} / 输出 {usage['completion_tokens']} Token · {cost}"


class _DiffColors(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.formats = {}
        for mark, color, fill in (('+', '#63f2bc', '#102f32'), ('-', '#ff91b6', '#371d35'),
                                  ('@', '#bea8ff', '#251f46')):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            fmt.setBackground(QColor(fill))
            self.formats[mark] = fmt

    def highlightBlock(self, text):
        fmt = self.formats.get(text[:1])
        if fmt:
            # QTextBlock.length includes the closing paragraph separator, in UTF-16 units.
            self.setFormat(0, self.currentBlock().length() - 1, fmt)


def _show_edits(left, right, diff):
    """Highlight the already computed hunks without a second whole-file comparison."""
    removed, added = [], []
    position = None
    if len(diff) <= 120_000:
        for line in diff.split("\n"):
            if line.startswith("@@"):
                match = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
                position = [int(n) - 1 for n in match.groups()] if match else None
            elif position and line.startswith(" "):
                position[0] += 1
                position[1] += 1
            elif position and line.startswith(("-", "+")):
                side = int(line.startswith("+"))
                block = (right if side else left).document().findBlockByNumber(position[side])
                position[side] += 1
                if not block.isValid():
                    continue
                span = QTextEdit.ExtraSelection()
                span.cursor = QTextCursor(block)
                span.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                span.format.setBackground(QColor("#0e343c" if side else "#371b39"))
                span.format.setForeground(QColor("#78f7d3" if side else "#ff9fc9"))
                (added if side else removed).append(span)
                if len(removed) + len(added) > 1000:
                    removed.clear()
                    added.clear()
                    break
    left.setExtraSelections(removed)
    right.setExtraSelections(added)


class GenerationDialog(OperationDialog):
    """Tie the provider, editor snapshot and context selection to one preview."""

    def __init__(self, host, mode='ai', guided=False):
        super().__init__(host, 'generationDialog', '需求生成')
        screen = self.screen().availableGeometry()
        self.setMinimumSize(720, 500)
        self.resize(min(1020, int(screen.width() * .94)), min(690, int(screen.height() * .91)))
        self.prepared: dict | None = None
        self.proposal: dict | None = None
        self.snapshot: dict | None = None
        self.manual = set()
        self.local_models = []
        self.title = label('1  确认需求与生成范围', 'heading')
        self.body.addWidget(self.title)
        self.pages = MotionStack()
        self.body.addWidget(self.pages, 1)
        self.extraction = mode == 'extract'
        if self.extraction:
            from .extract_panel import ExtractPanel
            self.title.setText('1  从 Python 提取数据并更新读取代码')
            self.extract = ExtractPanel(self)
            self.pages.addWidget(self.extract)
        else:
            self._build_preview(mode)
            self._mode_changed()
        self._build_review(guided)
        QTimer.singleShot(0, self.extract.load if self.extraction else self._preview)

    def _page(self):
        page = QWidget()
        self.pages.addWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        return layout

    def _build_preview(self, mode):
        body = self._page()
        controls = QHBoxLayout()
        body.addLayout(controls)
        self.mode = QComboBox()
        self.mode.setObjectName('generationMode')
        for title, value in [('云端 AI', 'ai'), ('本机 Ollama', 'ollama'), ('免费固定演示', 'demo')]:
            self.mode.addItem(title, value)
        self.mode.setCurrentIndex(self.mode.findData(mode))
        self.model = CloudCombo(self.host, 'generationModel')
        self.discover = button('读取本机模型', 'generationDiscover', self._discover)
        self.settings = button('密钥设置', 'generationSettings', self.host.open_settings)
        self.demo_hint = label('仅用于原始三文件风险筛选示例。无需密钥，不连接模型。', 'muted')
        controls.addWidget(self.mode)
        controls.addWidget(self.model, 1)
        controls.addWidget(self.demo_hint, 1)
        for widget in (self.discover, self.settings):
            controls.addWidget(widget)
        controls.addWidget(button('项目记忆', 'generationMemory', self._memory))
        self.summary = label('', 'muted')
        self.summary.setObjectName('generationSummary')
        body.addWidget(self.summary)
        self.tabs = QTabWidget()
        self.tabs.setObjectName('generationPreviewTabs')
        body.addWidget(self.tabs, 1)
        plan = QSplitter()
        plan.setChildrenCollapsible(False)
        self.items = QListWidget()
        self.items.setObjectName('generationRequirements')
        self.items.setWordWrap(True)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.currentRowChanged.connect(self._requirement)
        self.plan = reader('generationPlan')
        plan.addWidget(self.items)
        plan.addWidget(self.plan)
        plan.setSizes([280, 640])
        self.tabs.addTab(plan, '需求与实现计划')
        self._build_scope()
        self.notebook = reader('generationNotebook')
        self.tabs.addTab(self.notebook, '项目记事本')
        choice = QHBoxLayout()
        self.output_format = target_picker('generationFormat', generation=True)
        self.output_format.currentIndexChanged.connect(self._invalidate)
        self.output_format.setToolTip('模板、图形、Excel 等可直接生成。需联网的内容由确认后的 Python 入口获取。')
        choice.addWidget(label('目标格式'))
        choice.addWidget(self.output_format)
        choice.addWidget(label('本次补充 · 限 1000 字，仅用于本次生成。', 'muted'), 1)
        body.addLayout(choice)
        self.note = QPlainTextEdit()
        self.note.setObjectName('generationPlanNote')
        self.note.setMaximumHeight(72)
        self.note.setPlaceholderText('例如，保留已有函数名，输入为空时返回空列表。')
        body.addWidget(self.note)
        row = QHBoxLayout()
        body.addLayout(row)
        row.addWidget(button('返回编辑器', 'generationClose', self.reject))
        row.addWidget(button('转换文件格式…', 'generationConvert', self._convert))
        row.addStretch()
        self.refresh = button('更新预览', 'generationPreview', self._preview)
        self.generate = button('确认生成', 'generationGenerate', self._ask_generate, 'primary')
        row.addWidget(self.refresh)
        row.addWidget(self.generate)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.model.currentIndexChanged.connect(self._invalidate)
        self.note.textChanged.connect(self._invalidate)
        self.budget.valueChanged.connect(self._invalidate)

    def _convert(self):
        self.reject()
        self.host.open_conversion()

    def _build_scope(self):
        scope = QWidget()
        layout = QVBoxLayout(scope)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText('按文件路径筛选')
        self.search.setObjectName('generationFilter')
        self.search.textChanged.connect(self._filter)
        self.budget = QSpinBox()
        self.budget.setObjectName('generationBudget')
        self.budget.setRange(2000, 64000)
        self.budget.setValue(24000)
        self.budget.setSingleStep(2000)
        row.addWidget(self.search, 1)
        row.addWidget(label('上下文字符上限'))
        row.addWidget(self.budget)
        layout.addLayout(row)
        layout.addWidget(label('勾选可强制纳入文件。其余按相关度自动选择。未纳入文件仍可能出现在路径清单和接口摘要中。', 'muted'))
        self.tree = QTreeWidget()
        self.tree.setObjectName('generationScope')
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderLabels(['文件路径', '源码范围', '相关度', '选择依据'])
        for column, width in enumerate((300, 110, 100)):
            self.tree.setColumnWidth(column, width)
        self.tree.itemChanged.connect(self._toggle)
        layout.addWidget(self.tree, 1)
        self.tabs.addTab(scope, '上下文文件')

    def _mode_changed(self):
        mode = self.mode.currentData()
        self.output_format.setEnabled(mode != 'demo')
        self.settings.setVisible(mode == 'ai')
        self.discover.setVisible(mode == 'ollama')
        self.demo_hint.setVisible(mode == 'demo')
        self.model.setVisible(mode != 'demo')
        self.model.cloud = mode == 'ai'
        with QSignalBlocker(self.model):
            self.model.clear()
            if mode == 'ollama':
                for name in self.local_models:
                    self.model.addItem(name, name)
                self.model.setPlaceholderText('请先读取本机模型')
            elif mode == 'ai':
                self.model.populate(self.host.model)
        self.generate.setText('生成演示代码' if mode == 'demo' else '确认生成…')
        self._invalidate()

    def _discover(self):
        self._invalidate()

        def loaded(result):
            self.local_models = result['models']
            self._mode_changed()
            if self.local_models:
                self.model.setCurrentIndex(0)
                self._preview()
            else:
                self.status.setText('本机 Ollama 没有可用模型。不会自动下载模型或改用云端。')

        self.invoke(list_models, loaded, '仅向 127.0.0.1:11434 请求本机模型列表…')

    def _memory(self):
        dialog = MemoryDialog(self.host)
        dialog.setParent(self, Qt.WindowType.Dialog)

        def resume(text, path):
            self.reject()
            self.host.append_requirement(text, path)

        dialog.on_continue = resume
        dialog.finished.connect(lambda _: self._invalidate() if dialog.saved else None)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def _invalidate(self):
        self.prepared = None
        self.items.setEnabled(False)
        self.generate.setEnabled(False)
        self.summary.setText('设置已变化，请更新预览。下方已有内容仅供参考。')
        self.status.setText('当前设置尚未发送。')

    def _toggle(self, item, column):
        path = item.text(0)
        if item.checkState(0) == Qt.CheckState.Checked:
            self.manual.add(path)
        else:
            self.manual.discard(path)
        self._invalidate()

    def _filter(self):
        query = self.search.text().casefold().strip()
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item is not None:
                item.setHidden(query not in item.text(0).casefold())

    def _preview(self):
        if self.busy or not self.isVisible():
            return
        self._invalidate()
        mode = self.mode.currentData()
        if mode == 'ollama' and not self.model.currentData():
            self.summary.setText('请选择已安装的本机模型。读取列表不会发送项目内容。')
            return
        self.snapshot = self.host.context()
        task = partial(workflow.preview_generation, self.host.work, **self.snapshot, mode=mode, desktop_resources=True,
                       target_format='' if mode == 'demo' else self.output_format.currentData(),
                       model=self.host.model if mode == 'demo' else self.model.currentData(), uncapped=mode == 'ai',
                       include_paths=sorted(self.manual), plan_note=self.note.toPlainText(), budget=self.budget.value())
        self.summary.setText('仅在本机分析需求、调用关系与上下文，未发送给模型。')
        self.invoke(task, self._show_preview, '正在生成本地预览…')

    def _show_preview(self, result):
        if self.snapshot != self.host.context():
            self._invalidate()
            return
        self.prepared = result
        stats = result['context_stats']
        cost = '无云端费用'
        if result['mode'] == 'ai':
            usd = result['estimated_cost_usd']
            cost = f'预计 USD {usd}' if usd is not None else UNKNOWN_PRICE
        self.summary.setText(f"未发送  ·  {len(result['requirements'])} 条需求  ·  纳入 {len(result['files'])} / "
                             f"{len(result['context_map'])} 个文件  ·  输入估算 {stats['full_estimated_tokens']} → "
                             f"{stats['estimated_tokens']} Token  ·  {cost}")
        self.items.clear()
        self.items.setEnabled(True)
        for item in result['requirements']:
            self.items.addItem(f"{item['path']}  第 {item['start_line']} 行\n" + ' '.join(item['text'].split())[:90])
        self.items.setCurrentRow(0)
        self.notebook.setPlainText(result['memory'])
        with QSignalBlocker(self.tree):
            self.tree.clear()
            for row in result['context_map']:
                state = '必选' if row['required'] else '已纳入' if row['selected'] else '未纳入'
                item = QTreeWidgetItem([row['path'], state, f"{row['score']:.5f}", row['reason']])
                if row['manual'] or not row['required']:
                    item.setCheckState(0, Qt.CheckState.Checked if row['manual'] else Qt.CheckState.Unchecked)
                self.tree.addTopLevelItem(item)
        self._filter()
        self.generate.setEnabled(result['generation_allowed'])
        self.status.setText(result['budget_error'] or '请核对本地推断的计划、文件范围和记事本。生成提案不会修改源码。')

    def _requirement(self, index):
        if not self.prepared or index < 0:
            return
        plan = self.prepared['plan']
        item = plan['items'][index]
        text = '原始需求\n' + self.prepared['requirements'][index]['text']
        if output := self.prepared.get('target_format'):
            text += '\n\n目标格式    ' + output
        text += '\n\n本地推断的目标\n' + item['intent']
        text += _section('可能涉及的定义', item['targets'])
        text += _section('约束', item['constraints'])
        text += _section('验收条件', item['acceptance'])
        text += _section('整体实现计划', plan['steps'])
        text += _section('关联文件', [f"{r['path']}  ·  {r['reason']}" + ('' if r['in_context'] else '（未纳入）')
                                   for r in plan['files']])
        self.plan.setPlainText(text + _section('需要确认', plan['risks'] + self.prepared['warnings']))

    def _ask_generate(self):
        data = self.prepared
        if not data or not data['generation_allowed']:
            return
        if data['mode'] == 'demo':
            self._generate()
            return
        target = ('本机 Ollama（127.0.0.1:11434）' if data['mode'] == 'ollama'
                  else f"{data['provider_label']} 云端服务（可能产生费用）")
        self.confirm('确认发送需求', f"将需求、项目记事本、路径清单和 {len(data['files'])} 个文件的源码"
                     f"发送至{target}。\n\n模型  {data['model']}\n{self.summary.text()}\n\n"
                     '自动脱敏无法识别所有敏感内容。请确认允许以上模型处理这些数据。',
                     '确认发送并生成', 'generationSendConfirm', self._generate)

    def _generate(self):
        if not self.prepared or self.snapshot != self.host.context():
            self._invalidate()
            return
        task = partial(workflow.start_generation, self.host.work, self.prepared['preview_id'],
                       include_programs=False)
        self.prepared = None
        self.generate.setEnabled(False)
        self.summary.setText('正在生成并检查修改，未写入项目。')

        def failed():
            self.summary.setText('未生成提案。请更新预览后再试。' + (
                '如请求已发送，用量请以服务商回执为准。' if self.mode.currentData() == 'ai' else ''))

        self.invoke(task, self._show_proposal, '请等待生成完成…', job=True, failure=failed)

    def _build_review(self, guided):
        body = self._page()
        self.receipt = label('', 'muted')
        self.receipt.setObjectName('generationReceipt')
        body.addWidget(self.receipt)
        self.files = QComboBox()
        self.files.setObjectName('generationChanges')
        self.files.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.files.currentIndexChanged.connect(self._change_file)
        body.addWidget(self.files)
        self.review_tabs = QTabWidget()
        self.review_tabs.setObjectName('generationReviewTabs')
        body.addWidget(self.review_tabs, 1)
        self.before = reader('generationBefore', True)
        self.after = reader('generationAfter', True)
        compare = QSplitter()
        compare.setChildrenCollapsible(False)
        for title, widget in [('修改前', self.before), ('修改后', self.after)]:
            panel = QWidget()
            column = QVBoxLayout(panel)
            column.addWidget(label(title, 'muted'))
            column.addWidget(widget, 1)
            compare.addWidget(panel)
        self.diff = reader('generationDiff', True)
        self.colors = _DiffColors(self.diff.document())
        self.checks = reader('generationChecks')
        self.description = reader('generationDescription')
        for widget, title in ((compare, '并排查看'), (self.diff, '统一差异'), (self.checks, '自动检查'),
                              (self.description, '修改说明与接口')):
            self.review_tabs.addTab(widget, title)
        self.artifact = ArtifactPreview()
        self.artifact_index = self.review_tabs.addTab(self.artifact, '文件预览')
        self.action_details = reader('generationActions')
        self.action_index = self.review_tabs.addTab(self.action_details, '执行计划')
        self.check_hint = label()
        body.addWidget(self.check_hint)
        row = QHBoxLayout()
        body.addLayout(row)
        row.addWidget(button('放弃提案', 'generationCancel', self.reject))
        row.addWidget(button('重新预览', 'generationBack', self._back))
        row.addStretch()
        self.apply = button('应用修改…', 'generationApply', lambda: self._ask_apply(False), '' if guided else 'primary')
        self.apply_run = button('应用并去运行…', 'generationApplyRun', lambda: self._ask_apply(True),
                                'primary' if guided else '')
        row.addWidget(self.apply)
        row.addWidget(self.apply_run)

    def _show_proposal(self, result):
        self.proposal = result
        self.title.setText('2  核对修改与检查结果')
        self.pages.setCurrentIndex(1)
        self.receipt.setText(f"{_receipt(result)}  ·  {len(result['edits'])} 个文件待保存")
        self.review_tabs.setCurrentIndex(0)
        self.review_tabs.setTabVisible(self.artifact_index, False)
        plan = result.get('actions')
        self.review_tabs.setTabVisible(self.action_index, bool(plan))
        self.action_details.setPlainText(describe_actions(plan) if plan else '')
        self.apply_run.setText('应用并查看执行计划…' if plan else '应用并去运行…')
        self.files.clear()
        for edit in result['edits']:
            self.files.addItem(('新建  ' if edit['action'] == 'create' else '修改  ') + edit['path'])
        if resources := result.get('resource_paths'):
            targets = result.get('binary_sizes') or resources
            self.files.setCurrentIndex(next(i for i, edit in enumerate(result['edits']) if edit['path'] in targets))
        checks = result['checks']
        self.checks.setPlainText(_diagnostics(result))
        self.review_tabs.setTabText(2, f"自动检查 · 新增 {len(checks['new'])}")
        status = '静态检查完成' if checks['complete'] else '部分静态检查未完成，请查看详情'
        self.check_hint.setText(f"{status}  ·  新增 {len(checks['new'])}  /  原有 {len(checks['existing'])}"
                                f"  /  已消除 {len(checks['resolved'])}  ·  未运行项目或测试")
        changes = [f"{s['path']}  {s['name']}\n    {s['before_signature'] or '新增'} → {s['after_signature'] or '已移除'}"
                   for s in result['symbol_changes'][:100]]
        self.description.setPlainText(result['summary'] + _section('各文件修改', [
            f"{edit['path']}  {edit['reason']}" for edit in result['edits']]) + _section('接口与实现变化（前 100 项）', changes))
        self.status.setText('将新建 ' + '、'.join(resources[:3]) + '。仅 Python 源码纳入版本历史。'
                             if resources else '尚未写入项目。应用将一并保存预览时的手写草稿。')
        self.apply.setEnabled(bool(result['edits']))
        self.apply_run.setEnabled(bool(result['edits']))

    def _change_file(self, index):
        if index < 0 or not self.proposal:
            return
        item = self.proposal['edits'][index]
        encoded = item['path'] in self.proposal.get('binary_sizes', {})
        self.review_tabs.setTabVisible(self.artifact_index, encoded)
        self.review_tabs.setTabText(0, '生成规格' if encoded else '并排查看')
        if encoded:
            self.artifact.show_file(self.host.work, self.proposal, item)
            self.review_tabs.setCurrentIndex(self.artifact_index)
        else:
            self.review_tabs.setCurrentIndex(0)
        self.before.setPlainText(item['before'])
        self.after.setPlainText(item['after'])
        _show_edits(self.before, self.after, item['diff'])
        # Large patches remain complete and selectable without a Python callback for every line.
        self.colors.setDocument(None)
        self.diff.setPlainText(item['diff'])
        if len(item['diff']) <= 120_000:
            self.colors.setDocument(self.diff.document())

    def _back(self):
        self.proposal = None
        self.pages.setCurrentIndex(0)
        if self.extraction:
            self.title.setText('1  从 Python 提取数据并更新读取代码')
            self.status.setText('尚未写入。可调整数据或目标文件名后再预览。')
        else:
            self.title.setText('1  确认需求与生成范围')
            self._preview()

    def _ask_apply(self, run):
        if not self.proposal:
            return
        target = '本机原目录' if self.host.revision.get('source_path') else '项目工作区'
        text = (f"确定将这 {len(self.proposal['edits'])} 个文件的修改及已预览的手写草稿保存到{target}？"
                '\n\n应用会创建新版本。静态检查不能证明需求已正确实现。')
        if resources := self.proposal.get('resource_paths'):
            text += '\n新建本地资源  ' + '、'.join(resources) + '\n已有文件不会被覆盖。资源不会随源码版本回退。'
        if run:
            text += ('\n将打开执行计划。确认执行后才会安装依赖、运行与验收。'
                     if self.proposal.get('actions') else '\n保存后将打开运行设置，仍需确认入口才会执行。')
        self.confirm('确认应用修改', text, '确认应用', 'generationApplyConfirm', lambda: self._apply(run))

    def _apply(self, run):
        if not self.snapshot or not self.proposal:
            return
        proposal = self.proposal
        self.apply.setEnabled(False)
        self.apply_run.setEnabled(False)
        if self.host.context() != self.snapshot or self.snapshot['revision_id'] != self.proposal['revision_id']:
            self.status.setText('版本或草稿已变化，已停止应用。请重新预览。')
            return

        def saved(result):
            if run and proposal.get('actions'):
                result = dict(result, actions=proposal['actions'])
            self.accept()
            self.host.generation_applied(result, run)

        task = partial(workflow.apply_generation, self.host.work, self.proposal['proposal_id'], self.snapshot['revision_id'])
        self.invoke(task, saved, '正在重新校验并保存新版本…', job=True)
