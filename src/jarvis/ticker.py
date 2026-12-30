"""Background threads that show reminders while a session waits for input."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Deque, Iterable, List, Optional, Sequence

Copy = Callable[[str], Optional[str]]

#: Copies that may wait for one slow program; more than all saved reminders.
_MAX_WAITING = 200


def _thread(target: Callable[..., None], name: str, *args: object) -> threading.Thread:
    # A daemon, so that a program that never returns cannot keep Jarvis open.
    return threading.Thread(target=target, name=f"jarvis-{name}", args=args, daemon=True)


class _Lane:
    """Passes notices to one ``copy``, in order, on a thread of its own."""

    def __init__(self, copy: Copy, show: Callable[[str], None], name: str) -> None:
        self._copy = copy
        self._show = show
        self._waiting: Deque[str] = deque()
        self._changed = threading.Condition()
        self._busy = False
        self._closing = False
        self._done = False
        self._abandoned = False
        self.thread = _thread(self._run, name)

    def offer(self, text: str) -> bool:
        """Queue ``text`` without waiting; ``False`` when too many are waiting."""

        with self._changed:
            if len(self._waiting) >= _MAX_WAITING:
                return False
            self._waiting.append(text)
            self._changed.notify_all()
            return True

    def close(self, deadline: float) -> int:
        """Wait until ``deadline`` at most, and return how many copies are unfinished."""

        with self._changed:
            self._closing = True
            self._changed.notify_all()
            if self._changed.wait_for(lambda: self._done, max(0.0, deadline - time.monotonic())):
                return 0
            self._abandoned = True
            unfinished = len(self._waiting) + self._busy
            self._waiting.clear()
            return unfinished

    def _run(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._waiting or self._closing)
                if not self._waiting:
                    self._done = True
                    self._changed.notify_all()
                    return
                text = self._waiting.popleft()
                self._busy = True
            try:
                problem = self._copy(text)
            except Exception as exc:  # one failed copy must not stop the next
                problem = f"(a reminder could not be delivered: {exc})"
            with self._changed:
                self._busy = False
                abandoned = self._abandoned
            if problem and not abandoned:
                self._show(problem)


class Ticker:
    """Calls ``check`` every ``interval`` seconds and passes what it returns to ``show``.

    ``slow_check`` is polled on a thread of its own, so that preparing something
    that takes a while never delays ``check``. What ``check`` already took is
    shown before anything from ``slow_check``. Each of ``copies`` receives every
    notice after it was shown, in order and on one thread each, for deliveries
    that may block, such as speech; text that one returns is shown as well.

    Leaving the context waits for running checks and shows what they found.
    Copies then have ``grace`` seconds in total to finish. Any that do not are
    abandoned, and that is shown.
    """

    def __init__(
        self,
        check: Callable[[], Iterable[str]],
        show: Callable[[str], None],
        interval: float = 1.0,
        *,
        slow_check: Optional[Callable[[], Iterable[str]]] = None,
        copies: Sequence[Copy] = (),
        grace: float = 10.0,
    ) -> None:
        self._check = check
        self._slow_check = slow_check
        self._show = show
        self._interval = interval
        self._grace = grace
        self._showing = threading.Lock()
        # Held from taking reminders until they are shown.
        self._delivering = threading.Lock()
        self._stopped = threading.Event()
        self._checkers = [_thread(self._run, "reminders", "reminders", self._poll)]
        if slow_check is not None:
            self._checkers.append(_thread(self._run, "briefings", "briefings", self._poll_slow))
        self._lanes: List[_Lane] = [
            _Lane(copy, self._display, f"copies-{number}") for number, copy in enumerate(copies, 1)
        ]

    def _display(self, text: str) -> None:
        with self._showing:
            self._show(text)

    def _deliver(self, texts: Iterable[str]) -> None:
        for text in texts:
            self._display(text)
            self.send_copies(text)

    def _poll(self) -> None:
        with self._delivering:
            self._deliver(self._check())

    def _poll_slow(self) -> None:
        texts = list(self._slow_check()) if self._slow_check is not None else []
        if texts:
            with self._delivering:
                self._deliver(texts)

    def _run(self, name: str, poll: Callable[[], None]) -> None:
        while not self._stopped.wait(self._interval):
            try:
                poll()
            except Exception as exc:  # stop rather than repeat the same failure every second
                self._display(f"({name} stopped: {exc})")
                return

    def send_copies(self, text: str) -> None:
        """Queue the copies of a notice that was already shown; never waits for one."""

        for lane in self._lanes:
            if not lane.offer(text):
                self._display("(Too many notices are waiting, so I did not pass that one on.)")

    def __enter__(self) -> "Ticker":
        for thread in self._checkers:
            thread.start()
        for lane in self._lanes:
            lane.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stopped.set()
        # A check may already have removed a reminder from memory. Do not let
        # shutdown terminate its delivery before ``show`` has had a chance.
        for thread in self._checkers:
            thread.join()
        deadline = time.monotonic() + self._grace
        unfinished = sum(lane.close(deadline) for lane in self._lanes)
        if unfinished:
            self._display(
                f"(Desktop or spoken copies I did not wait for: {unfinished}. "
                "The notices themselves were shown here.)"
            )
