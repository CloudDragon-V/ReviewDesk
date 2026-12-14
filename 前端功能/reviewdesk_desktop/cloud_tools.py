"""OpenAI task tools, with reviewed inputs and resumable cloud job IDs."""

from functools import partial

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from reviewdesk import cloud_activity, openai_batch, openai_decisions
from reviewdesk.hosted_agents import AGENT_MODELS
from reviewdesk.providers import provider_for_model

from .appearance import row
from .generation_widgets import OperationDialog, button, label, reader
from .model_picker import DEFAULT_MODEL, CloudCombo

SERVICES = ('agent', 'decision', 'batch')


def _editor(name: str, hint: str) -> QPlainTextEdit:
    field = QPlainTextEdit()
    field.setObjectName(name)
    field.setPlaceholderText(hint)
    field.setAccessibleName(hint)
    return field


def _decision_text(data: dict) -> str:
    if data['type'] == 'predicate':
        return f"条件成立概率    {data['probability']:.2%}"
    verdict = ('推荐    ' + data['choice'] if data['type'] == 'choice' else
               f"等级加权得分    {data['score']:.3f}    ·    最低等级为 0")
    lines = [verdict, f"置信度    {data['confidence']:.2%}", '']
    for option in data['probabilities']:
        title = option.get('label', option['value'])
        lines.append(f"{option['probability']:7.2%}    {title}")
    return '\n'.join(lines)


def _usage(data: dict) -> str:
    usage = data.get('usage') or {}
    if not usage.get('actual'):
        return '未取得完整用量回执'
    amount = usage.get('estimated_cost_cny')
    cost = f'预估 ¥{amount}' if amount not in (None, '未知') else '费用未知'
    return f"输入 {usage['prompt_tokens']}  /  输出 {usage['completion_tokens']} Token    ·    {cost}"


class CloudTools(OperationDialog):
    """Only send the active tool's explicit input after a separate confirmation."""

    def __init__(self, host):
        super().__init__(host, 'cloudTools', 'OpenAI 模型工具')
        area = self.screen().availableGeometry()
        self.resize(min(930, int(area.width() * .92)), min(710, int(area.height() * .9)))
        self.body.setSpacing(8)
        self.prompts = {}
        self.outputs = {}
        self.identifiers = {}
        self.models = {}
        self.polls = 0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._poll)
        self.tabs = QTabWidget()
        self.tabs.setObjectName('cloudServices')
        self.body.addWidget(self.tabs, 1)
        for service, title in zip(SERVICES, ('智能体 API', '决策 API', '批处理 API'), strict=True):
            self._build(service, title)
        self.attach = button('填入选中代码', 'cloudInsert', self._insert)
        editor = host.editors.get(host.active_path())
        self.selection = (editor.textCursor().selection().toPlainText()
                          if editor and editor.path in host.sources else '')
        self.attach.setEnabled(bool(self.selection.strip()))
        self.attach.setToolTip("仅将选中内容填入输入框，确认提交前请先检查。")
        self.copy = button('复制结果', 'cloudCopy', self._copy)
        self.use = button('带回需求草稿…', 'cloudDraft', self._draft)
        row(self.body, self.attach, self.copy, self.use, None, button('关闭', 'cloudClose', self.reject))
        self.tabs.currentChanged.connect(self._switch)
        self._switch()

    def _build(self, service: str, title: str) -> None:
        tab = QWidget()
        self.tabs.addTab(tab, title)
        body = QVBoxLayout(tab)
        body.setSpacing(7)
        top = QHBoxLayout()
        body.addLayout(top)
        top.addWidget(label('OpenAI', 'tag'))
        preferred = self.host.model if provider_for_model(self.host.model) == 'openai' else DEFAULT_MODEL
        if service == 'decision':
            top.addWidget(label(openai_decisions.MODEL))
            self.kind = QComboBox()
            self.kind.setObjectName('decisionType')
            for text, code in [('选择方案', 'choice'), ('判断条件', 'predicate'), ('等级评分', 'score')]:
                self.kind.addItem(text, code)
            top.addWidget(self.kind)
            top.addStretch()
            hint = '输入要判断的内容或任务。仅将当前页的输入、标准和候选项发送给决策模型。'
        elif service == 'agent':
            models = QComboBox()
            models.setObjectName('agentModel')
            for model in AGENT_MODELS:
                models.addItem(model, model)
            models.setCurrentIndex(max(0, models.findData(preferred)))
            self.models[service] = models
            top.addWidget(models)
            top.addStretch()
            hint = 'OpenAI 托管环境中处理独立任务。仅提交下方文字，未连接本机项目。模型与托管沙箱可能分别计费。'
        else:
            models = CloudCombo(self.host, 'batchModel')
            models.populate(preferred, 'openai')
            self.models[service] = models
            top.addWidget(models, 1)
            top.addWidget(label('单条输出 Token 上限'))
            self.limit = QSpinBox()
            self.limit.setObjectName('batchLimit')
            self.limit.setRange(64, 8192)
            self.limit.setValue(2048)
            top.addWidget(self.limit)
            hint = '每行一条独立任务，最多 500 条。异步批次可关闭后查询，输入与输出文件在平台上保留一段时间。'
        body.addWidget(label(hint, 'muted'))
        prompt = _editor(service + 'Input', {'agent': '描述任务，例如用 Python 检查下列函数的边界情况。',
                         'decision': '输入待判断的材料，例如项目需求、报错或代码。',
                         'batch': '每行一个问题。需要多行内容时，请把各条任务写在独立段落中，用单独一行 --- 分隔。'}[service])
        self.prompts[service] = prompt
        if service == 'decision':
            self.options = _editor('decisionOptions', '每行一个候选方案。')
            self.options.setPlainText('JSON\nCSV\nExcel')
            inputs = QHBoxLayout()
            inputs.addWidget(prompt, 3)
            inputs.addWidget(self.options, 2)
            body.addLayout(inputs, 2)
            self.criteria = QLineEdit()
            self.criteria.setObjectName('decisionCriteria')
            self.criteria.setMaxLength(2000)
            self.kind.currentIndexChanged.connect(self._mode)
            body.addWidget(self.criteria)
            self._mode()
        else:
            body.addWidget(prompt, 2)
        submit = button({'agent': '创建云端任务…', 'decision': '提交决策…', 'batch': '提交批次…'}[service],
                        service + 'Submit', self._submit, 'primary')
        if service != 'decision':
            ident = QComboBox()
            ident.setEditable(True)
            ident.setObjectName(service + 'Id')
            ident.setAccessibleName('云端任务编号')
            ident.setMinimumContentsLength(10)
            ident.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            ident.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            line = ident.lineEdit()
            if line is not None:
                line.setMaxLength(256)
                line.setPlaceholderText('任务 ID，可粘贴已有编号查询')
            ident.addItems(self._history(service))
            ident.currentTextChanged.connect(partial(self._reset_result, service))
            self.identifiers[service] = ident
            controls = QHBoxLayout()
            body.addLayout(controls)
            controls.addWidget(ident, 1)
            for action, text in [('status', '刷新'), ('cancel', '取消任务…'),
                                 ('results', '读取结果') if service == 'batch' else ('delete', '删除会话…')]:
                controls.addWidget(button(text, service + action.title(), partial(self._manage, action)))
            controls.addWidget(submit)
        else:
            row(body, label('概率和评分供参考，不自动应用。', 'muted'), None, submit)
        output = reader(service + 'Output')
        output.setPlaceholderText('结果显示在这里。关闭窗口后只保留任务编号和用量记录。')
        self.outputs[service] = output
        body.addWidget(output, 3)

    def _mode(self) -> None:
        kind = self.kind.currentData()
        self.options.setVisible(kind != 'predicate')
        self.criteria.setPlaceholderText({'choice': '选择标准，例如便于 Python 读取且保留数据类型',
            'predicate': '需要判断的条件，例如是否要求访问外部网络',
            'score': '评分标准。右侧每行一个等级，从低到高排列。'}[kind])

    def _history(self, service: str) -> list[str]:
        return [i for i in str(self.host.settings.value('cloud/' + service, '')).splitlines() if i][:20]

    def _remember(self, service: str, identifier: str, *, remove: bool = False) -> None:
        ids = [v for v in self._history(service) if v != identifier]
        if not remove:
            ids.insert(0, identifier)
        self.host.settings.setValue('cloud/' + service, '\n'.join(ids[:20]))
        self.host.settings.sync()
        field = self.identifiers[service]
        field.clear()
        field.addItems(ids[:20])
        if remove:
            field.setEditText('')

    def _service(self) -> str:
        return SERVICES[self.tabs.currentIndex()]

    def _switch(self) -> None:
        self.timer.stop()
        self.copy.setEnabled(bool(self.outputs[self._service()].toPlainText()))
        self.use.setEnabled(self.copy.isEnabled() and self.host.editable and self.host.active_path() in self.host.sources)
        self.status.setText('仅确认后发送输入。工作台不会自动提交项目文件。'
                            if self.host.work.key('openai') else '请在“选项 → 模型与密钥”中先配置 GPT 密钥。')

    def _reset_result(self, service: str, *_args) -> None:
        self.outputs[service].clear()
        self._switch()

    def _insert(self) -> None:
        self.prompts[self._service()].insertPlainText(self.selection)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.outputs[self._service()].toPlainText())

    def _draft(self) -> None:
        text = self.outputs[self._service()].toPlainText()
        if text and self.host.active_path() in self.host.sources:
            self.reject()
            self.host.append_requirement(text)

    def _submit(self) -> None:
        service = self._service()
        text = self.prompts[service].toPlainText().strip()
        if not text or not self.host.work.key('openai'):
            self.status.setText('请填写任务，并在模型设置中保存 OpenAI 密钥。')
            return
        params: dict = {}
        model = openai_decisions.MODEL if service == 'decision' else self.models[service].currentData()
        try:
            if service == 'batch':
                separator = '\n---\n' if '\n---\n' in text else '\n'
                prompts = [line.strip() for line in text.split(separator) if line.strip()]
                params.update(model=model, prompts=prompts, limit=self.limit.value())
                overview = openai_batch.preview(model, prompts, params['limit'])
                cost = overview.get('estimated_cost_cny')
                bill = f'估算 ¥{cost}' if cost is not None else '费用未知'
                note = f"将上传 {len(prompts)} 条任务，单条输出上限 {params['limit']} Token，{bill}。批次异步执行。"
            elif service == 'agent':
                params.update(model=model, text=text)
                note = '会创建 OpenAI 托管沙箱运行此任务。除了模型用量，沙箱可能另行收费。关闭窗口不会取消任务。'
            else:
                kind = self.kind.currentData()
                opts = [] if kind == 'predicate' else [v.strip() for v in self.options.toPlainText().splitlines() if v.strip()]
                params.update(kind=kind, text=text, criteria=self.criteria.text().strip(), options=opts)
                note = '会发送输入材料、判据和候选项，按决策接口价格计费。'
            cloud_activity.check_text(self.host.work, [text, params.get('criteria', ''), *params.get('options', [])])
        except (RuntimeError, ValueError) as exc:
            self.status.setText(str(exc)[:300])
            return
        self.timer.stop()
        self.confirm('确认提交 OpenAI', f'{model}    ·    输入正文 {len(text):,} 字符\n{note}\n'
                     '请确认输入不含不应上传的信息。以平台结算为准。',
                     '确认提交', 'cloudConfirm', partial(self._request, service, 'submit', params))

    def _manage(self, operation: str, *_args) -> None:
        service = self._service()
        ident = self.identifiers[service].currentText().strip()
        if not ident:
            self.status.setText('请先选择或粘贴任务编号。')
            return
        params = {'id': ident, 'model': self.models[service].currentData()}
        task = partial(self._request, service, operation, params)
        if operation in ('cancel', 'delete'):
            self.timer.stop()
            verb = '删除云端会话' if operation == 'delete' else '取消云端任务'
            self.confirm(verb, f'{verb} {ident}？已产生的费用不会退回。', verb, 'cloudManageConfirm', task)
        else:
            task()

    def _poll(self) -> None:
        if self.isVisible() and not self.busy and self.polls < 60:
            self._manage('status')

    def _request(self, service: str, operation: str, params: dict) -> None:
        self.timer.stop()
        if operation == 'submit':
            self.polls = 0
            self._reset_result(service)
        task = partial(cloud_activity.request, self.host.work, service, operation, params)

        def done(data):
            if operation == 'submit' and service != 'decision':
                self._remember(service, data['session_id' if service == 'agent' else 'id'])
            if operation == 'delete':
                self._remember(service, params['id'], remove=True)
                self.status.setText('已删除云端会话。')
                return
            again = False
            if service == 'decision':
                text, message = _decision_text(data), _usage(data)
            elif operation == 'results':
                text = '\n\n'.join(f"{v['custom_id']}    ·    {_usage(v)}\n" + (v['text'] if v['ok']
                                   else '失败    ' + v['error']) for v in data)
                message = f"读取 {len(data)} 条    ·    成功 {sum(bool(v['ok']) for v in data)} 条"
            elif service == 'agent':
                again = not data['terminal']
                text = data['output_text'] or data['message']
                message = f"{data['status']}    ·    {data['turn_status']}    ·    {_usage(data)}    ·    不含沙箱费用"
            else:
                again = data['status'] not in openai_batch.TERMINAL
                text = (f"状态    {data['status']}\n总计    {data['total']}    ·    完成 {data['completed']}"
                        f"    ·    失败 {data['failed']}\n{data['message']}")
                message = '批次仍在处理，可稍后刷新。' if again else '批次已结束，点「读取结果」查看已返回的各项。'
            self.outputs[service].setPlainText(text)
            self._switch()
            self.status.setText(message)
            if again and self.polls < 60:
                self.polls += 1
                self.timer.start(4000 if service == 'agent' else 30000)

        self.invoke(task, done, '正在等待 OpenAI 回复…')

