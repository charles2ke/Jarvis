"""A background thread that shows reminders while a session waits for input."""

from __future__ import annotations

import threading
from typing import Callable, Iterable


class Ticker:
    """Calls ``check`` every ``interval`` seconds and passes what it returns to ``show``."""

    def __init__(
        self,
        check: Callable[[], Iterable[str]],
        show: Callable[[str], None],
        interval: float = 1.0,
    ) -> None:
        self._check = check
        self._show = show
        self._interval = interval
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="jarvis-reminders", daemon=True)

    def _run(self) -> None:
        while not self._stopped.wait(self._interval):
            try:
                for text in self._check():
                    self._show(text)
            except Exception as exc:  # stop rather than repeat the same failure every second
                self._show(f"(reminders stopped: {exc})")
                return

    def __enter__(self) -> "Ticker":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stopped.set()
        # A check may already have removed a reminder from memory. Do not let
        # shutdown terminate its delivery before ``show`` has had a chance.
        self._thread.join()
