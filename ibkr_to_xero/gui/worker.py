"""One operation at a time, off the window's thread (plan 2026-12-01, running an operation).

An operation runs on a daemon thread, so that closing the window abandons a fetch IBKR is
still generating: a report is kept only once it has been checked, and the ledger's lock
dies with the process (D21). Results, failures and IBKR's progress come back as signals,
which Qt delivers on the window's thread.

Implements: AD-146
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal


class Worker(QObject):
    """Runs one callable on a thread of its own and reports back by signal.

    It counts as running until the window has taken the result (`settle`), not merely until
    the thread has finished: in between, the result is still on its way, and anything that
    looked would see the state from before it.
    """

    done = Signal(object)  # the callable's result
    failed = Signal(object)  # the exception it raised
    progress = Signal(str)  # IBKR's progress, from the Flex client

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def start(self, call: Callable[[], object]) -> None:
        if self._running:
            raise RuntimeError("an operation is already running")
        self._running = True
        threading.Thread(target=self._run, args=(call,), daemon=True).start()

    def settle(self) -> None:
        """Called by whoever handles `done` or `failed`, first: a step chained to it may
        start at once."""
        self._running = False

    def report(self, text: str) -> None:
        """A progress callback for Operations, called on the worker's thread."""
        self.progress.emit(text)

    def _run(self, call: Callable[[], object]) -> None:
        try:
            result = call()
        except BaseException as error:  # shown in the window, never lost
            self.failed.emit(error)
        else:
            self.done.emit(result)
