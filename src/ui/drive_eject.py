"""Ejecting the drive from a thread: the system may take minutes over it, while
it writes what is still in memory."""
import threading
import time
from typing import Iterable

from PySide6.QtCore import QObject, Signal

from src.core import eject
from src.core.logger import log

# How long VEIM's own threads are waited for. One that reads from a silent
# mirror, for a download that was cancelled, notices that after 20 seconds.
QUIET_SECONDS = 25
STILL_BUSY = "VEIM is not finished with the drive yet. Try again in a moment."


class Ejector(QObject):
    """Finds out whether the drive at `path` can be ejected, and does it.

    Has no parent, and lives as long as the thread that may still report to it.
    """

    offered = Signal(bool)
    ended = Signal(str)         # "" once it can be unplugged, else a sentence

    def __init__(self, path: str):
        super().__init__()
        self.path = path

    def look(self):
        """Ask whether to offer it; `offered` answers."""
        def _worker():
            try:
                answer = eject.can_eject(self.path)
            except Exception as e:
                log.exception(f"Could not tell whether {self.path} can be ejected: {e}")
                answer = False
            self.offered.emit(answer)

        threading.Thread(target=_worker, daemon=True).start()

    def start(self, quiet: Iterable[threading.Event] = ()):
        """Eject it, once every event in `quiet` says that a thread of VEIM has
        let go of it: until then VEIM is the program that keeps it in use."""
        def _worker():
            try:
                deadline = time.monotonic() + QUIET_SECONDS
                if all(e.wait(max(0.0, deadline - time.monotonic())) for e in quiet):
                    answer = eject.eject(self.path)
                else:
                    answer = STILL_BUSY
            except Exception as e:
                log.exception(f"Could not eject {self.path}: {e}")
                answer = eject.CANNOT
            self.ended.emit(answer)

        threading.Thread(target=_worker, daemon=True).start()
