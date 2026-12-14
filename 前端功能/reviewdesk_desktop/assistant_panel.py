"""Native editor sidebar. Chat can answer questions but cannot change editor content."""

from dataclasses import dataclass, field
from functools import partial

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QListView,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from reviewdesk import editor_chat
from reviewdesk.context import redact_secrets
from reviewdesk.openai_api import BUDGET_USD_TO_CNY
from reviewdesk.providers import provider_label

from .bottom_panel import PanelStrip
from .generation_widgets import button, label, reader
from .motion import EdgeLight
from .navigation import icon
from .price_display import UNKNOWN_PRICE, receipt_cost

_STYLE = """
#assistantPanel { background:#0e152b; border-left:1px solid #253352 }
#assistantPanel QLabel, #assistantPanel QCheckBox { color:#edf4ff; background:transparent }
#assistantPanel QCheckBox { font-size:12px; spacing:6px }
#assistantPanel QCheckBox:disabled { color:#95a7c8 }
#assistantPanel QCheckBox::indicator { width:12px; height:12px; border:1px solid #758db7;
                                       border-radius:4px; background:#080d1d }
#assistantPanel QCheckBox::indicator:disabled { border-color:#3f5278; background:#131d36 }
#assistantPanel QCheckBox::indicator:hover { border-color:#bda9ff }
#assistantPanel QCheckBox::indicator:checked { background:#bda9ff; border-color:#dfd5ff }
#assistantPanel QLabel[kind="muted"] { color:#95a7c8; font-size:12px }
#assistantPanel QLabel[kind="heading"] { color:#edf4ff; font-size:14px; font-weight:600 }
#assistantPanel QPushButton { border:0; padding:6px 7px; background:transparent; color:#adbfdf; border-radius:7px }
#assistantPanel QPushButton:hover, #assistantPanel QPushButton:focus { background:rgba(115,133,210,28); color:#edf4ff }
#assistantPanel QPushButton:disabled { color:#7387aa }
#assistantPanel #assistantModes QPushButton { padding:7px 4px; font-size:13px }
#assistantPanel #assistantModes QPushButton:checked { background:transparent; color:#edf4ff; font-weight:600 }
#assistantPanel #assistantScope { background:#131d36; border:1px solid #253352; border-radius:8px }
#assistantPanel #assistantSource { color:#d5e2ff; font-size:12px }
#assistantPanel #assistantEditState { font-size:11px; color:#86e9cb }
#assistantPanel #assistantEditState[locked="true"] { color:#ffd69c }
#assistantPanel #assistantCount { font-size:12px; font-weight:600; border-radius:6px;
                                 color:#92eee7; background:#143047; padding:2px 8px }
#assistantPanel QListView, #assistantPanel QPlainTextEdit { background:#0e152b; color:#edf4ff; border:0; padding:0;
                         selection-color:#edf4ff; selection-background-color:#244675; outline:0 }
#assistantPanel QListView::item { padding:9px 6px; margin-bottom:5px; background:#131d36; color:#dce7fb;
                                    border:1px solid #253352; border-radius:8px }
#assistantPanel QListView::item:disabled { color:#aebfde }
#assistantPanel QListView::item:hover, #assistantPanel QListView::item:selected {
    background:#162947; color:#edf4ff; border:1px solid #358ab2
}
#assistantPanel #assistantHistory { background:#0b1225; border-radius:8px; padding:6px }
#assistantPanel #assistantComposer { background:#080d1d; border-radius:12px; border:1px solid #34486f }
#assistantPanel #assistantComposer[focusMode="intent"] { border-color:#74c3c9 }
#assistantPanel #assistantComposer[focusMode="chat"] { border-color:#a493e7 }
#assistantPanel #assistantInput { background:#080d1d; color:#edf4ff; padding:0 }
#assistantPanel #assistantSettings, #assistantPanel #assistantClear { font-size:12px; padding:5px 4px }
#assistantPanel #assistantSubmit { color:#080d1d; border-radius:7px;
                                  background:qlineargradient(x1:0,y1:0,x2:1,y2:.35,stop:0 #a2f8dd,stop:1 #96d4ff);
                                  font-weight:600; padding:7px 10px; font-size:12px }
#assistantPanel #assistantSubmit:hover { background:#b9faf1 }
#assistantPanel #assistantSubmit[chat="true"] {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:.35,stop:0 #b8aeff,stop:1 #e8c2fc) }
#assistantPanel #assistantSubmit[chat="true"]:hover { background:#d9cdff }
#assistantPanel #assistantSubmit:disabled, #assistantPanel #assistantSubmit[chat="true"]:disabled {
    color:#95a7c8; background:#1a2947
}
"""


def _mark(widget, key, value):
    """Refresh only the widget whose visual state changed."""
    if widget.property(key) != value:
        widget.setProperty(key, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


class _Steps(QWidget):
    """A static guide that reduces to one line when the output panel expands."""

    entries = (("预览需求", "核对相关代码", "#92eee7"), ("生成提案", "检查修改差异", "#bda9ff"),
               ("应用修改", "编译并运行", "#86e9cb"))

    def __init__(self):
        super().__init__()
        self.setAccessibleName("预览需求，生成提案，应用修改并运行")
        self.setFixedHeight(32)

    def paintEvent(self, event):
        compact = self.height() <= 40
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = self.font()
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(QPen(QColor("#253352"), 1))
            painter.drawLine(0, 0, self.width(), 0)
            if not compact:
                stroke = QLinearGradient(12, 19, 12, self.height()-15)
                for index, (_, _, color) in enumerate(self.entries):
                    stroke.setColorAt(index*.5, QColor(color))
                painter.setPen(QPen(stroke, .9))
                painter.setOpacity(.5)
                painter.drawLine(12, 19, 12, self.height() - 15)
                painter.setOpacity(1.)
            for i, (title, detail, color) in enumerate(self.entries):
                x = 10 + i * self.width() / 3 if compact else 12.
                y = 18. if compact else 19 + i * (self.height() - 34) / 2
                painter.setPen(QPen(QColor(color), 1))
                painter.setBrush(QColor("#131d36"))
                painter.drawEllipse(QPointF(x, y), 8, 8)
                painter.drawText(QRectF(x-9, y-9, 18, 18), Qt.AlignmentFlag.AlignCenter, str(i + 1))
                painter.setPen(QColor("#dce7fb"))
                width = self.width() / 3 - 24 if compact else self.width() - 31
                text = title if compact else f"{title}    {detail}"
                painter.drawText(QRectF(x + 12, y - 11, width, 22), Qt.AlignmentFlag.AlignVCenter,
                                 painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(width)))


@dataclass
class _Session:
    intent: str = ""
    question: str = ""
    history: list[dict] = field(default_factory=list)
    model: str = ""
    status: str = ""


def _prepare(work, model, path, question, selection, history):
    """Preflight offline. Never return the request object containing the provider key."""
    keys = [work.key(name) for name in ("deepseek", "openai")]

    def safe(text):
        for key in keys:
            if key:
                text = text.replace(key, "[REDACTED]")
        return redact_secrets(text)

    if safe(path) != path:
        raise ValueError("文件路径可能包含敏感信息，请先重命名。")
    payload = {"model": model, "path": path, "content": safe(selection), "question": safe(question),
               "history": [{"role": item["role"], "content": safe(item["content"])} for item in history],
               "max_cost_cny": None, "uncapped": True}
    request = editor_chat.prepare_editor_request(work, **payload)
    cost = request.estimated_cost_cny
    return payload, f"本次估算 USD {cost / BUDGET_USD_TO_CNY:.6f}" if cost is not None else UNKNOWN_PRICE


def _receipt(usage):
    if not usage.get("actual"):
        return "用量未知，费用以服务商账单为准。"
    return f"输入 {usage['prompt_tokens']} / 输出 {usage['completion_tokens']} Token · {receipt_cost(usage)}"


class AssistantPanel(QWidget):
    """Share a composer between requirement preview and explicitly confirmed cloud chat."""

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setObjectName("assistantPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setMinimumWidth(248)
        self.setStyleSheet(_STYLE)
        self.sending = self.chat = False
        self._revision = None
        self._editor = self._connection = None
        self._sessions = {}
        self._drafts = {}
        self._state = _Session()
        body = QVBoxLayout(self)
        body.setContentsMargins(12, 10, 12, 10)
        body.setSpacing(10)
        self.modes = PanelStrip("assistantModes", segmented=True)
        row = QHBoxLayout(self.modes)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(3)
        self.generate_tab = button("需求生成", "assistantGenerateTab", lambda: self.focus_input(False))
        self.chat_tab = button("AI 对话", "assistantChatTab", lambda: self.focus_input(True))
        self.generate_tab.setIcon(icon("assistant", "#92eee7"))
        self.chat_tab.setIcon(icon("chat", "#bda9ff"))
        for tab in (self.generate_tab, self.chat_tab):
            tab.setCheckable(True)
            tab.setIconSize(QSize(16, 16))
            row.addWidget(tab, 1)
        body.addWidget(self.modes)
        scope = QFrame()
        scope.setObjectName("assistantScope")
        source_row = QHBoxLayout(scope)
        source_row.setContentsMargins(9, 6, 9, 6)
        glyph = label()
        glyph.setPixmap(icon("code", "#92eee7").pixmap(QSize(16, 16), self.devicePixelRatioF()))
        source_row.addWidget(glyph)
        self.source = label()
        self.source.setObjectName("assistantSource")
        self.source.setWordWrap(False)
        self.source.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        source_row.addWidget(self.source, 1)
        self.edit_state = label()
        self.edit_state.setObjectName("assistantEditState")
        self.edit_state.setWordWrap(False)
        source_row.addWidget(self.edit_state)
        body.addWidget(scope)
        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        self._build_pages()
        self._build_composer(body)
        host.tabs.currentChanged.connect(self.sync)
        self.sync()
        self._display()

    def sizeHint(self) -> QSize:
        return QSize(300, 570)

    def _page(self):
        page = QWidget()
        self.pages.addWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        return layout

    def _build_pages(self):
        page = self._page()
        header = QHBoxLayout()
        self.heading = label("待生成需求", "heading")
        header.addWidget(self.heading, 1)
        self.count = label()
        self.count.setObjectName("assistantCount")
        self.count.setWordWrap(False)
        header.addWidget(self.count)
        page.addLayout(header)
        self.items = QListView()
        self.items.setObjectName("assistantIntents")
        self.items.setWordWrap(True)
        self.items.setIconSize(QSize(15, 15))
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setModel(self.host.intents.model())
        self.items.clicked.connect(self._locate)
        self.items.activated.connect(self._locate)
        page.addWidget(self.items, 1)
        self.empty_hint = label("在下方写需求，或在源码中用 ## 标记需求。\n预览阶段仅在本机分析。", "muted")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignTop)
        page.addWidget(self.empty_hint, 1)
        self.steps = _Steps()
        page.addWidget(self.steps)
        page = self._page()
        row = QHBoxLayout()
        row.addWidget(label("代码问答", "heading"))
        row.addStretch()
        self.clear = button("清空对话", "assistantClear", self._clear)
        row.addWidget(self.clear)
        page.addLayout(row)
        self.transcript = reader("assistantHistory")
        self.transcript.setPlaceholderText("可以询问代码逻辑、错误原因或改进建议。\n\n回复只供参考，不会改动文件。")
        page.addWidget(self.transcript, 1)
        self.selection = QCheckBox("附上选中代码")
        self.selection.setObjectName("assistantSelection")
        self.selection.toggled.connect(self._selection_label)
        page.addWidget(self.selection)
        self.status = label("", "muted")
        self.status.setObjectName("assistantStatus")
        page.addWidget(self.status)

    def _build_composer(self, body):
        self.composer = QFrame()
        self.composer.setObjectName("assistantComposer")
        self.light = EdgeLight(self.composer, inset=12)
        self.light.setObjectName("assistantFocusLight")
        body.addWidget(self.composer)
        layout = QVBoxLayout(self.composer)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        self.input = QPlainTextEdit()
        self.input.setObjectName("assistantInput")
        self.input.setFixedHeight(58)
        self.input.textChanged.connect(self._edited)
        self.input.installEventFilter(self)
        layout.addWidget(self.input)
        row = QHBoxLayout()
        self.settings = button("模型设置", "assistantSettings", self.host.open_settings)
        self.settings.setIcon(icon("settings", "#bda9ff"))
        self.settings.setIconSize(QSize(15, 15))
        self.submit = button("预览生成", "assistantSubmit", self._submit)
        row.addWidget(self.settings)
        row.addStretch()
        row.addWidget(self.submit)
        layout.addLayout(row)

    def eventFilter(self, watched, event):
        if watched is self.input and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self._focus_border()
        return super().eventFilter(watched, event)

    def _focus_border(self):
        mode = "chat" if self.chat else "intent"
        current = mode if self.input.hasFocus() else ""
        if self.composer.property("focusMode") != current:
            _mark(self.composer, "focusMode", current)
            if current:
                self.light.play(reverse=self.chat)
            else:
                self.light.stop()

    def _active(self):
        current = self.host.tabs.currentWidget()
        if current and (getattr(current, "opened", None) or {}).get("resource"):
            current = None
        rev = self.host.revision
        return (rev.get("project_id"), rev.get("revision_id")), current

    def sync(self, *_):
        """Refresh after a tab, revision, model or scanned requirement list changes."""
        revision, editor = self._active()
        changed = revision != self._revision or editor is not self._editor
        if revision != self._revision:
            # Saving creates a new revision. Carry unsent text only, never old history,
            # selections or callback targets. Drafts stay in RAM and use project IDs.
            if self._revision and self._revision[0]:
                for path, state in self._sessions.items():
                    key = self._revision[0], path
                    if state.intent or state.question:
                        self._drafts[key] = (state.intent, state.question)
                    else:
                        self._drafts.pop(key, None)
            self._sessions.clear()
            self._revision = revision
        if changed:
            if self._connection:
                QObject.disconnect(self._connection)
            self._editor = editor
            self._connection = editor.selectionChanged.connect(self._selection_changed) if editor else None
            path = editor.path if editor else ""
            if path not in self._sessions:
                self._sessions[path] = _Session(*self._drafts.pop((revision[0], path), ("", "")))
            self._state = self._sessions[path]
            self._selection_changed()
        if self._state.model != self.host.model:
            self._state.model = self.host.model
            self._state.history.clear()
            self._state.status = ""
            changed = True
        if changed:
            self._display()
        self._source()
        self._requirements()
        self._buttons()

    def _source(self):
        path = self._editor.path if self._editor else "请打开一个源文件"
        locked = not self._editor or self._editor.isReadOnly()
        self.edit_state.setText(("只读" if locked else "可编辑") if self._editor else "")
        _mark(self.edit_state, "locked", locked)
        self.source.setText(self.source.fontMetrics().elidedText(path, Qt.TextElideMode.ElideLeft,
                                                               max(95, self.width() - 112)))
        self.source.setToolTip(path)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._source()
        compact = self.height() < 480
        self.input.setFixedHeight(52 if compact else 72)
        self.steps.setFixedHeight(32 if compact else 96)

    def _requirements(self):
        items = self.host.intents
        size = items.count()
        warning = size > 0 and not items.item(0).data(Qt.ItemDataRole.UserRole)
        self.heading.setText("请检查需求格式" if warning else "待生成需求")
        self.count.setText(str(0 if warning else size))
        self.items.setVisible(bool(size))
        self.empty_hint.setVisible(not size)

    def _locate(self, item):
        location = item.data(Qt.ItemDataRole.UserRole)
        if location:
            self.host.locate(*location)

    def _selection_changed(self):
        self.selection.setChecked(False)
        cursor = self._editor.textCursor() if self._editor else None
        self.selection.setEnabled(bool(cursor and cursor.hasSelection()))

    def _selection_label(self, checked):
        if checked and self._editor:
            count = len(self._editor.textCursor().selection().toPlainText())
            self.selection.setText(f"已附上选中代码 · {count} 字")
        else:
            self.selection.setText("附上选中代码")

    def focus_input(self, chat: bool = False) -> None:
        """Switch modes without leaking the requirement draft into chat or vice versa."""
        self.sync()
        self.chat = chat
        self._display()
        self.input.setFocus()

    def _display(self):
        self.pages.setCurrentIndex(int(self.chat))
        self.modes.select(self.chat_tab if self.chat else self.generate_tab, "#bda9ff" if self.chat else "#92eee7")
        _mark(self.submit, "chat", self.chat)
        self._focus_border()
        self.generate_tab.setChecked(not self.chat)
        self.chat_tab.setChecked(self.chat)
        self.input.setPlaceholderText("询问当前文件…" if self.chat else "写下需求，追加到当前文件草稿…")
        self.input.setPlainText(self._state.question if self.chat else self._state.intent)
        self.transcript.setPlainText("\n\n".join(
            ("你\n" if row["role"] == "user" else "AI\n") + row["content"] for row in self._state.history))
        bar = self.transcript.verticalScrollBar()
        bar.setValue(bar.maximum())
        self._buttons()

    def _edited(self):
        if self.chat:
            self._state.question = self.input.toPlainText()
        else:
            self._state.intent = self.input.toPlainText()
        self._buttons()

    def _buttons(self):
        self.clear.setEnabled(not self.sending and bool(self._state.history))
        self.settings.setEnabled(not self.sending)
        self.input.setReadOnly(self.chat and self.sending)
        if self.chat:
            self.submit.setText("发送中…" if self.sending else "发送…")
            self.submit.setEnabled(bool(self._editor and self._state.question.strip() and not self.sending))
            self.status.setText(self._state.status or f"{self.host.model} · 发送前确认")
        else:
            adding = bool(self._state.intent.strip())
            self.submit.setText("追加并预览" if adding else "预览生成")
            can_edit = self._editor and not self._editor.isReadOnly()
            self.submit.setEnabled(bool(can_edit if adding else self.host.editable and self.host.intents.count()
                                        and self.host.intents.item(0).data(Qt.ItemDataRole.UserRole)))

    def _clear(self):
        self._state.history.clear()
        self._state.status = ""
        self._display()

    def _submit(self):
        if self._active() != (self._revision, self._editor) or self._state.model != self.host.model:
            self.sync()
            return
        if self.chat:
            self._ask()
        elif not self._state.intent.strip() or self.host.insert_intent(self._state.intent.strip()):
            self.input.clear()
            self.host.open_generation()

    def _ask(self):
        state = self._state
        question = state.question.strip()
        if not question or self.sending or not self._editor:
            return
        if len(question) > 4000:
            self.status.setText("问题最多 4000 字。")
            return
        selected = self._editor.textCursor().selection().toPlainText() if self.selection.isChecked() else ""
        path, model = self._editor.path, self.host.model
        work = self.host.work
        task = partial(_prepare, work, model, path, question, selected, state.history[-8:])
        self.sending = True
        state.status = "正在本机核对费用和密钥…"
        self._buttons()

        def finish(message):
            self.sending = False
            if state.model == model:
                state.status = str(message)[:220]
            if state is self._state:
                self._display()
            else:
                self._buttons()

        def received(result):
            if state.model == model:
                state.question = ""
                state.history = payload["history"][-6:] + [
                    {"role": "user", "content": payload["question"]},
                    {"role": "assistant", "content": result["reply"]},
                ]
            finish(_receipt(result["usage"]))

        def valid():
            return (state is self._state and self.chat and model == self.host.model
                    and self._active() == (self._revision, self._editor)
                    and (not selected or (self._editor is not None and self.selection.isChecked()
                         and selected == self._editor.textCursor().selection().toPlainText())))

        def confirmed():
            if not valid():
                finish("文件或设置已变化，未发送。")
                return
            state.status = "已确认，等待模型回复…"
            self._buttons()
            self.host.async_call(partial(editor_chat.editor_reply, work, **payload), received,
                                 lambda text: finish(f"{text}  费用以服务商回执为准。"))

        payload = {}

        def prepared(result):
            nonlocal payload
            payload, cost = result
            if not valid():
                finish("文件或设置已变化，未发送。")
                return
            box = QMessageBox(self)
            box.setWindowTitle("确认发送给云端模型")
            box.setTextFormat(Qt.TextFormat.PlainText)
            code = f"附上选中代码（{len(selected)} 字）" if selected else "不附加源码"
            box.setText(f"{provider_label(model)}  ·  {model}\n\n发送问题、相对路径 {path} 和最近 "
                        f"{len(payload['history']) // 2} 轮对话。{code}。\n"
                        f"{cost}。确认后可能产生费用。\n\n请确认内容可发送，自动脱敏可能遗漏敏感信息。")
            send = box.addButton("确认发送", QMessageBox.ButtonRole.AcceptRole)
            send.setObjectName("assistantSendConfirm")
            cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel)
            box.setEscapeButton(cancel)
            box.finished.connect(lambda _: confirmed() if box.clickedButton() is send else finish("已取消，未发送。"))
            self.host.show_dialog(box)

        self.host.async_call(task, prepared, finish)
