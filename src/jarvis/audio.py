"""Coordination for microphone recording and speech within this process."""

import threading
from contextlib import contextmanager
from typing import Iterator

_changed = threading.Condition()
_active = False
_pending_speech = 0


class SpeechReservation:
    """Keep a queued spoken copy ahead of a subsequent recording."""

    def __init__(self) -> None:
        global _pending_speech
        self._released = False
        with _changed:
            _pending_speech += 1

    def release(self) -> None:
        global _pending_speech
        with _changed:
            if not self._released:
                self._released = True
                _pending_speech -= 1
                _changed.notify_all()


@contextmanager
def use_audio(*, recording: bool = False) -> Iterator[None]:
    """Serialize audio and let already-queued speech finish before recording."""

    global _active
    with _changed:
        _changed.wait_for(lambda: not _active and (not recording or not _pending_speech))
        _active = True
    try:
        yield
    finally:
        with _changed:
            _active = False
            _changed.notify_all()
