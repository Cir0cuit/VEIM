"""Ejecting the drive from a thread: the system may take minutes over it, while
it writes what is still in memory."""
import threading
from typing import Optional

from PySide6.QtCore import QObject, Signal

from src.core import eject
from src.core.logger import log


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

    def start(self, quiet: Optional[threading.Event] = None):
        """Eject it, once `quiet` says that VEIM has stopped reading it: until
        then VEIM itself is the program that keeps it in use."""
        def _worker():
            try:
                if quiet is not None:
                    quiet.wait()
                answer = eject.eject(self.path)
            except Exception as e:
                log.exception(f"Could not eject {self.path}: {e}")
                answer = eject.CANNOT
            self.ended.emit(answer)

        threading.Thread(target=_worker, daemon=True).start()
