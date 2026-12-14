"""Python source pane with native text editing, a gutter and intent highlighting."""

import keyword
import math
import re
from time import perf_counter
from typing import ClassVar, cast

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPalette,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextFormat,
    QTextLayout,
)
from PySide6.QtWidgets import QPlainTextEdit, QTextEdit, QWidget
from reviewdesk.intent_precompile import scan_requirements

from .motion import motion_enabled


def normalized_lines(text: str) -> str:
    """The editing model uses LF. Workbench restores disk encoding and line endings."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def utf8_copy(text: str) -> bytes:
    """Keep a Python encoding cookie consistent with a UTF-8 Save As file."""
    lines = text.split("\n", 2)
    for index in range(min(2, len(lines))):
        line = lines[index]
        if not re.match(r"^[ \t\f]*(?:#|$)", line):
            break
        declaration = re.match(r"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)", line, re.ASCII)
        if declaration:
            lines[index] = line[:declaration.start(1)] + "utf-8" + line[declaration.end(1):]
            break
    return "\n".join(lines).encode("utf-8")


def requirement_block(text: str) -> str:
    """Write only Python comments, even if the pasted prose contains source code."""
    value = text.strip()
    if not value:
        raise ValueError("请先写一段需求。")
    lines = value.splitlines()
    block = "##\n" + "".join("# " + line + "\n" for line in lines) + "##\n"
    scan_requirements({"main.py": block})
    return block


def _ink(color, bold=False):
    style = QTextCharFormat()
    style.setForeground(QColor(color))
    if bold:
        style.setFontWeight(QFont.Weight.DemiBold)
    return style


class PythonInk(QSyntaxHighlighter):
    """Track multiline strings so marker-like string content stays a literal."""

    expression = re.compile(r"""[']{3}|["]{3}|#[^\n]*|'(?:\\.|[^'\\])*'?|"(?:\\.|[^"\\])*"?|\b\w+\b""")
    colors: ClassVar[dict] = {
        "comment": _ink("#9daed0"), "keyword": _ink("#f7abc9", True),
        "literal": _ink("#9ee2bf"), "intent": _ink("#91ead8", True),
        "function": _ink("#9acbff"), "number": _ink("#f5c695"),
        "constant": _ink("#d5baff"), "identifier": _ink("#c9bcff"),
    }
    quotes = ("", "'" * 3, '"' * 3)
    intent_open, intent_end = 3, 4

    @staticmethod
    def _quote_end(text, quote, start):
        """Only an unescaped triple quote can end a multi-line string."""
        while (end := text.find(quote, start)) >= 0:
            i = end
            while i and text[i - 1] == "\\":
                i -= 1
            if (end - i) % 2 == 0:
                return end
            start = end + 1
        return -1

    def highlightBlock(self, text):
        self.setCurrentBlockState(self.format_line(text, self.previousBlockState(), self.setFormat))

    @classmethod
    def format_line(cls, text, state, apply):
        """Share the same Python rules between Qt highlighting and time-sliced editing."""
        if state < 0 or state == cls.intent_end:
            state = 0
        if len(text) > 12000:
            return state
        # Qt indexes UTF-16 code units, including surrogate pairs.
        offsets = None
        if not text.isascii() and any(ord(ch) > 65535 for ch in text):
            offsets = [0]
            for ch in text:
                offsets.append(offsets[-1] + (2 if ord(ch) > 65535 else 1))

        def paint(start, end, category):
            if offsets:
                start, end = offsets[start], offsets[end]
            apply(start, end - start, cls.colors[category])

        if state == cls.intent_open:
            stripped = text.strip()
            if not stripped or stripped.startswith("#"):
                paint(0, len(text), "intent")
                return cls.intent_end if stripped == "##" else cls.intent_open
            state = 0
        i = 0
        while i < len(text) or state:
            if state:
                end = cls._quote_end(text, cls.quotes[state], i)
                if end < 0:
                    paint(i, len(text), "literal")
                    return state
                paint(i, end + 3, "literal")
                i, state = end + 3, 0
                continue
            token = cls.expression.search(text, i)
            if not token:
                break
            value, start, i = token.group(), token.start(), token.end()
            if value in cls.quotes:
                state = cls.quotes.index(value)
                kind = "literal"
            elif value.startswith("#"):
                kind = "comment"
                if not text[:start].strip() and value.startswith("##") and value.rstrip().endswith("##"):
                    paint(start, i, "intent")
                    return cls.intent_open if value.strip() == "##" else cls.intent_end
            elif value[0] in ("'", '"'):
                kind = "literal"
            elif value in ("None", "True", "False"):
                kind = "constant"
            elif keyword.iskeyword(value):
                kind = "keyword"
            elif value[0].isdigit():
                kind = "number"
            elif text[i:i+1] == "(":
                kind = "function"
            elif value in ("self", "cls") or value.isupper():
                kind = "identifier"
            else:
                continue
            paint(start, i, kind)
        return 0


class _SlicedInk:
    """Format long documents in order, yielding between short GUI-thread batches."""

    def __init__(self, document):
        self.document = document
        self.timer = QTimer(document)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._step)
        document.contentsChange.connect(self._changed)
        self.rehighlight()

    def rehighlight(self):
        self.start = 0
        self.blocks = self.document.blockCount()
        self.through = self.blocks - 1
        self.timer.start(0)

    def _changed(self, position, removed, added):
        if not (removed or added):
            return
        first = self.document.findBlock(position).blockNumber()
        last = self.document.findBlock(min(position + added, self.document.characterCount() - 1)).blockNumber()
        blocks = self.document.blockCount()
        # Keep pending work when lines shift, without rescanning to EOF on rapid typing.
        if self.timer.isActive():
            self.through = max(last, max(self.through, self.start) + max(0, blocks - self.blocks))
            self.start = max(0, min(self.start, first))
        else:
            self.start, self.through = max(0, first), last
            self.timer.start(0)
        self.blocks = blocks

    def _step(self):
        deadline = perf_counter() + .004
        block = self.document.findBlockByNumber(self.start)
        if not block.isValid():
            return
        first = block.position()
        state = block.previous().userState()
        spans = []

        def apply(offset, length, style):
            span = QTextLayout.FormatRange()
            span.start, span.length, span.format = offset, length, style
            spans.append(span)

        while block.isValid():
            spans.clear()
            previous = block.userState()
            state = PythonInk.format_line(block.text(), state, apply)
            block.layout().setFormats(spans)
            block.setUserState(state)
            end = block.position() + block.length()
            if block.blockNumber() >= self.through and state == previous:
                break
            block = block.next()
            if block.isValid() and perf_counter() >= deadline:
                self.start = block.blockNumber()
                self.timer.start(1)
                break
        # Layout formatting must not enter the undo history or change the draft.
        self.document.markContentsDirty(first, end - first)


class LineNumbers(QWidget):
    """Two finite transitions per visible editor. No animation touches document contents."""

    def __init__(self, editor):
        super().__init__(editor)
        self.marker_y = self.origin = None
        self.locating = False
        self.marked = frozenset()
        self.travel = QVariantAnimation(self)
        self.travel.setDuration(155)
        self.travel.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.pulse = QVariantAnimation(self)
        for animation in (self.travel, self.pulse):
            animation.setStartValue(0.)
            animation.setEndValue(1.)
            animation.valueChanged.connect(self._advance)

    def _enabled(self):
        return self.isVisible() and motion_enabled() and not self.window().isMinimized()

    def _advance(self):
        if not self._enabled():
            self.travel.stop()
            self.pulse.stop()
        if self.locating:
            editor = cast(CodeEditor, self.parent())
            caret = editor.cursorRect()
            editor.viewport().update(0, caret.y(), editor.viewport().width(), caret.height())
        self.update()

    def moved(self, delta: int) -> None:
        self.travel.stop()
        if self.locating:
            self.pulse.stop()
            self.locating = False
        if self.marker_y is not None and 0 < abs(delta) <= 4 and self._enabled():
            self.origin = self.marker_y
            self.travel.start()
        self.update()

    def emphasize(self, rows=()) -> None:
        """Briefly highlight the destination line or the newly scanned requirement markers."""
        if not self._enabled():
            return
        self.pulse.stop()
        if self.locating:
            # Invalidate the previous tint before a scan takes over the gutter.
            self._advance()
        self.locating = not rows
        self.marked = frozenset(rows)
        self.pulse.setDuration(560 if self.locating else 760)
        self.pulse.start()
        self._advance()

    def strength(self) -> float:
        if self.pulse.state() == QAbstractAnimation.State.Running:
            return math.sin(math.pi * self.pulse.currentValue())
        return 0.

    def hideEvent(self, event):
        self.travel.stop()
        self.pulse.stop()
        self.marker_y = None
        self.locating = False
        super().hideEvent(event)

    def paint_marker(self, painter, top, height):
        if self.travel.state() == QAbstractAnimation.State.Running:
            top = self.origin + (top - self.origin) * self.travel.currentValue()
        self.marker_y = top
        color = QLinearGradient(0, top, 0, top + height)
        color.setColorAt(0, QColor("#aabfff"))
        color.setColorAt(1, QColor("#92ead7"))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(1.5, top + 1, 3, height - 2), 1.5, 1.5)

    def paintEvent(self, event):
        cast(CodeEditor, self.parent()).paint_numbers(event, self)


class CodeEditor(QPlainTextEdit):
    """One persistent editor per open file retains undo history and selection."""

    unsafe_paste = Signal()

    def __init__(self, path: str, text: str, opened: dict | None):
        super().__init__()
        self.path = path
        self.opened = opened
        self.setObjectName("codeEditor")
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Base, QColor("#10162d"))
        palette.setColor(QPalette.ColorRole.Text, QColor("#edf4ff"))
        palette.setColor(QPalette.ColorRole.Highlight, QColor("#314575"))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
        self.setPalette(palette)
        self.setReadOnly(not opened)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setFont(QFont(["Consolas", "Microsoft YaHei UI"], 12))
        self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(" "))
        self.document().setDocumentMargin(12)
        self.margin = 0
        self.active_line = -1
        self._intent_ids = set()
        self.numbers = LineNumbers(self)
        self.numbers.setObjectName("lineNumbers")
        self.numbers.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.blockCountChanged.connect(self.update_margin)
        self.updateRequest.connect(self._update_numbers)
        self.cursorPositionChanged.connect(self.highlight_line)
        self.setPlainText(text)
        # Qt maps literal paragraph / frame separators to the same code point
        # as an ordinary line break. Never let that change a saved program.
        self.original = None
        self._intent_revision = -1
        self._intent_text = ""
        if self.source_text() != normalized_lines(text):
            self.original = text
            self.setReadOnly(True)
        if path.lower().endswith((".py", ".pyw", ".pyi")) and len(text) < 350000 and self.blockCount() < 8000:
            highlighter = _SlicedInk if self.blockCount() >= 800 or len(text) >= 48_000 else PythonInk
            self.ink = highlighter(self.document())
        self.update_margin()
        self.highlight_line()

    def source_text(self) -> str:
        """Preserve nonbreaking spaces and literal U+2028 inside Python strings."""
        if self.original is not None:
            return self.original
        return self.document().toRawText().replace("\u2029", "\n")

    def intent_source(self) -> str:
        """Read a changed buffer once for the scanner. Saves always read the live document."""
        revision = self.document().revision()
        if revision != self._intent_revision:
            text = self.source_text()
            self._intent_text = text if "##" in text else ""
            self._intent_revision = revision
        return self._intent_text

    def insertFromMimeData(self, source):
        text = source.text()
        if any(c in text for c in ("\u2029", "\ufdd0", "\ufdd1")):
            self.unsafe_paste.emit()
            return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event):
        if not self.isReadOnly() and not event.modifiers() and event.key() == Qt.Key.Key_Tab:
            cursor = self.textCursor()
            if not cursor.hasSelection():
                self.insertPlainText(" " * (4 - cursor.positionInBlock() % 4))
                return
        super().keyPressEvent(event)

    def highlight_line(self):
        cursor = self.textCursor()
        number = cursor.blockNumber()
        if number == self.active_line and self.extraSelections():
            return
        delta = number - self.active_line
        self.active_line = number
        line = QTextEdit.ExtraSelection()
        line.format.setBackground(QColor("#212c4b"))
        line.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
        line.cursor = cursor
        line.cursor.clearSelection()
        self.setExtraSelections([line])
        self.numbers.moved(delta)

    def show_intents(self, items: list[dict]) -> None:
        """React to confirmed request blocks only, without parsing again on every keystroke."""
        blocks = [item for item in items if item["path"] == self.path]
        if len(blocks) > len(self._intent_ids):
            added = [block for block in blocks if block["id"] not in self._intent_ids]
            rows = [line for block in added for line in range(block["start_line"] - 1, block["end_line"])]
            if rows:
                self.numbers.emphasize(rows)
        self._intent_ids = {item["id"] for item in blocks}

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.numbers.locating or not (amount := self.numbers.strength()):
            return
        caret = self.cursorRect()
        # No text movement, cursor replacement or change to the user's selection.
        glow = QLinearGradient(0, 0, self.viewport().width(), 0)
        glow.setColorAt(0, QColor(154, 235, 220, round(36 * amount)))
        glow.setColorAt(1, QColor(197, 177, 252, round(8 * amount)))
        with QPainter(self.viewport()) as painter:
            painter.fillRect(0, caret.y(), self.viewport().width(), caret.height(), glow)

    def update_margin(self):
        width = self.fontMetrics().horizontalAdvance("0") * max(3, len(str(self.blockCount()))) + 27
        if width == self.margin:
            return
        self.margin = width
        self.setViewportMargins(self.margin, 0, 0, 0)
        self._position_numbers()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "numbers"):
            self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(" "))
            self.update_margin()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_numbers()

    def _position_numbers(self):
        r = self.contentsRect()
        self.numbers.setGeometry(QRect(r.left(), r.top(), self.margin, r.height()))

    def _update_numbers(self, rect, dy):
        if dy:
            self.numbers.marker_y = None
            if self.numbers.travel.state() == QAbstractAnimation.State.Running:
                self.numbers.travel.stop()
                self.numbers.update()
            self.numbers.scroll(0, dy)
        else:
            self.numbers.update(0, rect.y(), self.margin, rect.height())

    def paint_numbers(self, event, gutter):
        """Redraw only exposed rows; the native scroll path moves all remaining pixels."""
        dirty = event.rect()
        with QPainter(gutter) as painter:
            painter.fillRect(dirty, QColor("#0e1429"))
            painter.fillRect(self.margin - 1, dirty.top(), 1, dirty.height(), QColor("#283655"))
            pulse = gutter.strength()
            marker = None
            font = self.font()
            font.setPixelSize(max(10, round(self.fontMetrics().height() * .72)))
            painter.setFont(font)
            block = self.firstVisibleBlock()
            offset = self.contentOffset().y()
            default_height = self.fontMetrics().height()
            while block.isValid():
                y = round(self.blockBoundingGeometry(block).top() + offset)
                if y > dirty.bottom():
                    break
                layout = block.layout()
                height = round(layout.lineAt(0).height()) if layout.lineCount() else default_height
                if y + height >= dirty.top() and block.isVisible():
                    number = block.blockNumber()
                    active = number == self.active_line
                    if active:
                        painter.fillRect(0, y, self.margin, height, QColor("#212c4b"))
                        marker = (y, height)
                    intent = block.userState() in (PythonInk.intent_open, PythonInk.intent_end)
                    if intent:
                        painter.fillRect(self.margin - 3, y + 1, 3, height - 2, QColor("#b29be8"))
                    if pulse and ((active and gutter.locating) or (intent and number in gutter.marked)):
                        painter.fillRect(0, y, self.margin, height, QColor(181, 172, 255, round(46 * pulse)))
                        painter.fillRect(self.margin - 5, y + 1, 5, height - 2, QColor(151, 246, 211, round(218 * pulse)))
                    painter.setPen(QColor("#a0f2da" if active else "#95a6c9"))
                    painter.drawText(0, y, self.margin - 13, height,
                                     Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(number + 1))
                block = block.next()
            if marker:
                gutter.paint_marker(painter, *marker)
