"""Keep blocking file, database and model operations off the GUI thread."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, Qt, Signal, Slot
from reviewdesk.service import scrub


class TaskBridge(QObject):
    """Keep Python callbacks on the owning Qt thread, including failures."""

    finished = Signal(int, object, str)
    activity = Signal(int)

    def __init__(self, parent, work):
        super().__init__(parent)
        self.work = work
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="desktop")
        self.callbacks = {}
        self.sequence = 0
        self.stopped = False
        self.finished.connect(self._done, Qt.ConnectionType.QueuedConnection)

    def submit(self, fn: Callable, success: Callable, failure: Callable) -> None:
        if self.stopped:
            return
        self.sequence += 1
        ticket = self.sequence
        self.callbacks[ticket] = (success, failure)
        self.activity.emit(len(self.callbacks))

        def execute():
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 - deliver all worker failures to the UI
                text = scrub(str(exc)) if isinstance(exc, (ValueError, RuntimeError, OSError)) else "操作失败，请核对输入或重新打开项目。"
                self.finished.emit(ticket, None, text[:800] or "操作失败。")
            else:
                self.finished.emit(ticket, result, "")

        self.pool.submit(execute)

    def job_result(self, job_id: str) -> dict:
        """Use the local completion signal instead of polling SQLite from a worker."""
        record = self.work.wait_for_job(job_id)
        if record["status"] == "succeeded":
            return record["result"]
        raise ValueError(record.get("error") or record.get("message") or "任务未完成。")

    @Slot(int, object, str)
    def _done(self, ticket, value, error):
        callback = self.callbacks.pop(ticket, None)
        self.activity.emit(len(self.callbacks))
        if callback is not None and not self.stopped:
            if error:
                callback[1](error)
            else:
                callback[0](value)

    def shutdown(self) -> None:
        self.stopped = True
        self.callbacks.clear()
        self.pool.shutdown(wait=True, cancel_futures=True)
