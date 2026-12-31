"""Says in the log what held the window up, while downloads run. Whoever
reports that VEIM freezes can then send the reason along."""
import sys
import threading
import time
import traceback

import shiboken6
from PySide6.QtCore import QObject, QTimer

from src.core.logger import log

BEAT_MS = 250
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
        self._timer.setInterval(BEAT_MS)
        self._timer.timeout.connect(self._on_beat)

    def _on_beat(self):
        self._beat = time.monotonic()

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
