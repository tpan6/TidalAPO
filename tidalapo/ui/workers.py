"""Background work helpers: network/IO never runs on the UI thread."""

from __future__ import annotations

import logging
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot

log = logging.getLogger(__name__)


class Dispatcher(QObject):
    """Runs ``fn(arg)`` on the thread this object lives in (create it on the UI thread)."""

    call = Signal(object, object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(self._run, Qt.ConnectionType.QueuedConnection)

    @Slot(object, object)
    def _run(self, fn: Callable[[Any], None], arg: Any) -> None:
        try:
            fn(arg)
        except Exception:
            log.exception("UI callback failed")


class _Task(QRunnable):
    def __init__(self, dispatcher: Dispatcher, fn: Callable[[], Any],
                 on_done: Callable[[Any], None] | None, on_error: Callable[[BaseException], None] | None) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._d, self._fn, self._done, self._err = dispatcher, fn, on_done, on_error

    def run(self) -> None:
        try:
            result = self._fn()
        except BaseException as exc:  # delivered to the UI thread
            if self._err:
                self._d.call.emit(self._err, exc)
            else:
                log.error("background task failed: %s", exc)
            return
        if self._done:
            self._d.call.emit(self._done, result)


class Worker:
    def __init__(self, dispatcher: Dispatcher, pool: QThreadPool | None = None) -> None:
        self._d = dispatcher
        self._pool = pool or QThreadPool.globalInstance()

    def run(self, fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
            on_error: Callable[[BaseException], None] | None = None) -> None:
        self._pool.start(_Task(self._d, fn, on_done, on_error))

    def wait_all(self, msecs: int = 3000) -> None:
        self._pool.waitForDone(msecs)
