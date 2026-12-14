"""Keep a live Qt console in sync with bounded process snapshots."""

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QPlainTextEdit


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def update_output(view: QPlainTextEdit, previous: str | None, text: str) -> str:
    """Append only new text, keeping selections and the reader's scroll position."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text == previous:
        return text
    vertical, horizontal = view.verticalScrollBar(), view.horizontalScrollBar()
    top, left = vertical.value(), horizontal.value()
    selected = view.textCursor()
    anchor, position = selected.anchor(), selected.position()
    follow = top == vertical.maximum() and not selected.hasSelection()
    body, marker, errors = (previous or "").partition("\n错误输出\n")
    current, divider, diagnostics = text.partition("\n错误输出\n")
    if previous is None:
        view.setUndoRedoEnabled(False)
        view.setPlainText(text)
    elif text.startswith(previous):
        writer = QTextCursor(view.document())
        writer.movePosition(QTextCursor.MoveOperation.End)
        writer.insertText(text[len(previous):])
    elif marker and divider and current.startswith(body) and diagnostics.startswith(errors):
        # Both channels grew. Insert new stdout before the existing error section.
        start = _units(body)
        addition = current[len(body):]
        writer = QTextCursor(view.document())
        writer.setPosition(start)
        writer.insertText(addition)
        if len(diagnostics) > len(errors):
            writer.movePosition(QTextCursor.MoveOperation.End)
            writer.insertText(diagnostics[len(errors):])
        if min(anchor, position) >= start:
            shift = _units(addition)
            anchor += shift
            position += shift
        if top > body.count("\n"):
            top += addition.count("\n")
    else:
        # Incomplete UTF-8 sequences and the initial waiting message can change in place.
        view.setPlainText(text)
    if previous is not None:
        # Qt moves the active end of a selection when writing at that exact offset.
        end = view.document().characterCount() - 1
        cursor = view.textCursor()
        if (anchor, position) != (cursor.anchor(), cursor.position()):
            cursor.setPosition(min(anchor, end))
            cursor.setPosition(min(position, end), QTextCursor.MoveMode.KeepAnchor)
            view.setTextCursor(cursor)
    vertical.setValue(vertical.maximum() if follow else top)
    horizontal.setValue(left)
    return text
