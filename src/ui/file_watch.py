"""The partial files on the drive, and whether each ISO is what was recorded,
looked up on a thread while downloads are writing.

Cancelling a download that had not even begun looked at every file on the
drive, and the window stood still until the drive was through with the others.
"""
import os
import threading
from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional

from PySide6.QtCore import QObject, Signal

from src.core.inventory import InventoryItem, InventoryManager
from src.core.logger import log
from src.ui import workers


@dataclass(frozen=True)
class Files:
    leftovers: list                 # Leftover
    copies: list                    # Leftover, of what was being copied in
    there: FrozenSet[str]           # of the paths asked about
    problems: Dict[str, str]        # inventory key -> InventoryManager.size_problem()
    items: Dict[str, InventoryItem]         # the records those are about


def look(manager: InventoryManager, find_all: Callable, find_copies: Callable,
         paths: Iterable[str], items: Dict[str, InventoryItem]) -> Files:
    """For any thread: it goes by what it is given, and by the drive."""
    leftovers, copies = find_all(manager.managed_dir)
    return Files(leftovers, [*copies, *find_copies(manager.menu_root())],
                 frozenset(p for p in paths if os.path.exists(p)),
                 {ck: manager.size_problem(item) for ck, item in items.items()}, items)


class FileWatch(QObject):
    """One look at a time. What is asked for meanwhile is asked once more after
    it, since it may have seen what is no longer so. Has no parent, and lives
    as long as the thread that reports to it; see workers.py."""

    seen = Signal(object)           # Files
    _ended = Signal(object)

    def __init__(self):
        super().__init__()
        self._next: Optional[Callable[[], Files]] = None
        self._closed = False
        self._idle = threading.Event()
        self._idle.set()
        self._looking = False
        self._ended.connect(self._take)

    def request(self, look_now: Callable[[], Files]):
        if self._closed:
            return
        if self._looking:
            self._next = look_now
            return
        self._looking, self._idle = True, threading.Event()
        workers.start(self, self._look, look_now, self._idle, name="file-watch")

    def _look(self, look_now: Callable[[], Files], idle: threading.Event):
        files = None
        try:
            files = look_now()
        except Exception as e:
            log.exception(f"Could not look at the files on the drive: {e}")
        idle.set()
        self._ended.emit(files)

    def _take(self, files: Optional[Files]):
        self._looking = False
        again, self._next = self._next, None
        # Also when more was asked for: somebody waits for an answer, and on a
        # slow drive there is always more. What is wrong by now is put right.
        if files is not None and not self._closed:
            self.seen.emit(files)
        if again is not None:
            self.request(again)

    def close(self) -> threading.Event:
        """Look at nothing from now on. Set once no thread of this uses the
        drive any more."""
        self._closed, self._next = True, None
        return self._idle

    def reopen(self):
        self._closed = False
