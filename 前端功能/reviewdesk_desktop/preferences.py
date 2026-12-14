"""Native preferences and local activity receipts."""

from functools import partial

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from reviewdesk.model_catalog import PROVIDERS, is_candidate, recognise
from reviewdesk.providers import provider_for_model
from shiboken6 import isValid

from .appearance import row
from .generation_widgets import button, label
from .model_picker import DEFAULT_MODEL, CloudCombo, ModelCatalog


def load_settings(host):
    host.settings = QSettings(str(host.work.directory / "desktop.ini"), QSettings.Format.IniFormat)
    host.catalog = ModelCatalog(host)
    saved = host.settings.value("model")
    host.model = DEFAULT_MODEL
    for provider in PROVIDERS:
        if is_candidate(provider, saved):
            # A previously chosen model may no longer be in today's account list.
            recognise(provider, (saved,))
            host.model = saved
            break


class Preferences(QDialog):
    """Keep credentials isolated by provider and only persist catalogue IDs and time."""

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("模型与密钥")
        self.setObjectName("settingsDialog")
        self.resize(530, 350)
        box = QVBoxLayout(self)
        box.setSpacing(12)
        box.addWidget(label("云端模型", "heading"))
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.services = QComboBox()
        self.services.setObjectName("settingsProvider")
        for provider, name in PROVIDERS.items():
            self.services.addItem(name, provider)
        self.services.setCurrentIndex(self.services.findData(provider_for_model(host.model)))
        self.models = CloudCombo(host, "settingsModel")
        self.refresh = button("刷新", "settingsRefresh", self._refresh)
        self.refresh.setToolTip("用已保存的密钥立即读取所选服务的模型目录")
        model_row = QHBoxLayout()
        model_row.addWidget(self.models, 1)
        model_row.addWidget(self.refresh)
        self.secret = QLineEdit()
        self.secret.setObjectName("settingsSecret")
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret.setMaxLength(512)
        self.remember = QCheckBox("使用 Windows 凭据管理器保存此密钥")
        self.notice = label("", "muted")
        self.notice.setObjectName("settingsStatus")
        form.addRow("服务商", self.services)
        form.addRow("默认模型", model_row)
        form.addRow("", self.notice)
        form.addRow("API 密钥", self.secret)
        form.addRow("", self.remember)
        box.addLayout(form)
        box.addWidget(label("打开时自动更新模型列表，只查询目录，不发送代码。", "muted"))
        tools = button("OpenAI 模型工具    ·    智能体 / 决策 / 批处理", "settingsCloudTools", self._open_tools)
        tools.setToolTip("使用已保存的 OpenAI 密钥。请先保存刚输入的新密钥。")
        box.addWidget(tools)
        box.addStretch()
        self.clear_key = button("移除密钥", "removeKey", self.remove, "danger")
        row(box, self.clear_key, None, button("取消", "settingsCancel", self.reject),
            button("保存", "settingsSave", self.save, "primary"))
        self.services.currentIndexChanged.connect(self.update_provider)
        host.catalog.changed.connect(self._status)
        self.update_provider()

    def _open_tools(self):
        if self.secret.text().strip():
            self.notice.setText("请先保存新密钥。之后可在「分析 → OpenAI 模型工具」打开。")
            return
        self.host.open_cloud_tools()

    def _status(self, provider):
        if provider != self.provider:
            return
        self.notice.setText(self.host.catalog.message(provider))
        self.refresh.setEnabled(provider not in self.host.catalog.pending and self.clear_key.isEnabled())

    def update_provider(self):
        self.secret.clear()
        self.remember.setChecked(False)
        self.provider = self.services.currentData()
        ready = bool(self.host.work.key(self.provider))
        self.clear_key.setEnabled(ready)
        self.secret.setPlaceholderText("已配置，留空保留现有密钥" if ready else "保存后自动获取模型列表")
        preferred = self.host.model if provider_for_model(self.host.model) == self.provider else None
        self.models.populate(preferred, self.provider)
        self.host.catalog.refresh(self.provider)
        self._status(self.provider)

    def _refresh(self):
        self.host.catalog.refresh(self.provider, force=True)

    def remove(self):
        if QMessageBox.question(self, "清除密钥", f"清除 {PROVIDERS[self.provider]} 的会话及 Windows 已存密钥？旧工作台也会受影响。",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            try:
                self.host.work.delete_key(self.provider)
                self.host.catalog.reset(self.provider)
                self.update_provider()
            except (RuntimeError, OSError, ValueError):
                self.notice.setText("无法删除凭据，请检查 Windows 凭据管理器。")

    def save(self):
        model = self.models.currentData()
        if self.secret.text().strip():
            try:
                self.host.work.set_key(self.secret.text(), self.remember.isChecked(), self.provider)
            except (RuntimeError, OSError, ValueError):
                self.notice.setText("无法保存密钥，请检查内容或仅在本次会话使用。")
                return
            self.host.catalog.reset(self.provider)
            self.host.catalog.refresh(self.provider)
        self.secret.clear()
        changed = self.host.model != model
        self.host.model = model
        self.host.settings.setValue("model", model)
        self.host.settings.remove("limit")
        self.host.settings.sync()
        if changed:
            self.host.catalog.defaultChanged.emit(model)
        self.accept()


class Activity(QDialog):
    def __init__(self, host, *, history=False):
        super().__init__(host)
        from .usage_panel import UsagePanel
        self.setObjectName("activityDialog")
        screen = self.screen().availableGeometry()
        self.resize(min(944, int(screen.width() * .93)), min(652, int(screen.height() * .9)))
        self.setWindowTitle("用量与费用")
        box = QVBoxLayout(self)
        box.setContentsMargins(15, 13, 15, 12)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("usageTabs")
        self.usage = UsagePanel(host, autoload=not history)
        self.tabs.addTab(self.usage, "用量概览")
        page = QWidget()
        self.tabs.addTab(page, "任务记录")
        box.addWidget(self.tabs, 1)
        log = QVBoxLayout(page)
        items = QListWidget()
        items.setObjectName("activityRecords")
        detail = QPlainTextEdit()
        detail.setObjectName("activityDetail")
        detail.setReadOnly(True)
        log.addWidget(items)
        log.addWidget(detail)
        self.records: list[dict] | None = None
        self.loading = False
        self.selection = 0

        def display(rec):
            lines = [rec.get('error') or rec.get('message') or '']
            lines.extend(e['message'] for e in rec['events'])
            usage = rec['usage'] or (rec.get("result") or {}).get("usage")
            if usage:
                lines.extend(f"{k}   {v}" for k, v in usage.items() if not isinstance(v, (dict, list)))
            else:
                lines.append("无用量回执。未返回的费用和 Token 数均为未知。")
            detail.setPlainText("\n".join(lines))
        def select(i):
            self.selection += 1
            selection = self.selection
            if self.records is None or i < 0:
                return
            rec = self.records[i]
            detail.setPlainText("正在读取任务详情…")

            def ready(data):
                if isValid(items) and selection == self.selection:
                    if data is None:
                        detail.setPlainText("无法读取任务详情，请重新选择。")
                    else:
                        display(data)

            host.async_call(partial(host.work.store.get_job, rec['id']), ready, lambda _: ready(None))

        def loaded(data):
            if not isValid(items):
                return
            self.loading = False
            self.records = data
            if data is None:
                detail.setPlainText("无法读取任务记录，请重新打开任务页。")
                return
            for rec in data:
                items.addItem(f"{rec['created_at'][:19]}    {rec['kind']}    {rec['status']}    {rec['message']}")
            if data:
                items.setCurrentRow(0)
            else:
                detail.setPlainText("暂无本地任务。")

        items.currentRowChanged.connect(select)
        note = label("按本机日期统计云端回执，旧版未记录的对话无法补计。", "muted")
        note.setWordWrap(False)

        def switched(index):
            note.setVisible(index == 0)
            if index == 0 and not self.usage.serial:
                self.usage.load(self.usage.monday)
            if index == 1 and self.records is None and not self.loading:
                self.loading = True
                detail.setPlainText("正在读取任务记录…")
                host.async_call(host.work.store.job_summaries, loaded, lambda _: loaded(None))

        row(box, note, None, button("关闭", "activityClose", self.accept))
        self.tabs.currentChanged.connect(switched)
        if history:
            self.tabs.setCurrentIndex(1)
