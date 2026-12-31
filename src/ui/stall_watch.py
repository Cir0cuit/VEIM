"""Knows whether the window stands still, while downloads run.

It does when it waits for the drive. The downloads then let it have the drive to
itself for a moment, whatever it is that waits. What takes long all the same is
told in the log: whoever reports that VEIM freezes can send the reason along.
"""
import sys
import threading
import time
import traceback

import shiboken6
from PySide6.QtCore import QObject, Qt, QTimer

from src.core import downloader
from src.core.logger import log

BEAT_MS = 25
# Without a beat for this long, it is taken to stand still.
WAITING_SECONDS = 0.08
STALL_SECONDS = 1.0


class StallWatch(QObject):
    """Made on the UI thread, which it watches between start() and stop()."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ui = threading.get_ident()
        self._beat = 0.0
        self._over = threading.Event()
        self._over.set()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(BEAT_MS)
        self._timer.timeout.connect(self._on_beat)

    def _on_beat(self):
        self._beat = time.monotonic()

    def is_waiting(self) -> bool:
        """For any thread."""
        return not self._over.is_set() and time.monotonic() - self._beat > WAITING_SECONDS

    def run(self, on: bool):
        if on == self._timer.isActive():
            return
        if not on:
            self._timer.stop()
            self._over.set()
            return
        self._on_beat()
        self._timer.start()
        self._over = threading.Event()
        downloader._turns.window_waits = self.is_waiting
        threading.Thread(target=self._watch, args=(self._over,), name="stall-watch",
                         daemon=True).start()

    def _watch(self, over: threading.Event):
        told = 0.0
        # Also over once the window is gone, whoever forgot to say so.
        while not over.wait(STALL_SECONDS / 2) and shiboken6.isValid(self):
            beat = self._beat
            if beat == told or time.monotonic() - beat < STALL_SECONDS:
                continue
            told = beat
            frame = sys._current_frames().get(self._ui)
            where = traceback.extract_stack(frame)[-8:] if frame else []
            del frame
            log.info("The window is held up in " + " < ".join(
                f"{f.name} ({f.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{f.lineno})"
                for f in reversed(where)))
        over.set()          # nobody waits for a window that is gone
