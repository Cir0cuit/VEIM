"""Looking at the drive while downloads are writing to it.

A stick answers nothing else while it writes out what it was given. Asked on the
UI thread, how much room there is held the whole window up for as long.
"""
import os
import threading
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, NamedTuple, Optional, Tuple

from PySide6.QtCore import QObject, Signal

from src.core.downloader import reserved_bytes
from src.core.drive import DriveDetector, DriveInfo
from src.core.inventory import InventoryManager
from src.core.logger import log
from src.ui import workers


@dataclass(frozen=True)
class Seen:
    connected: bool
    info: Optional[DriveInfo]
    reserved_bytes: int                         # what downloads have still to write
    sizes: Dict[str, int]                       # of the files asked about
    strangers: Optional[FrozenSet[tuple]]       # None when nobody asked
    just_sorted: bool                           # they are what sorting has left


class _Asked(NamedTuple):
    files: Tuple[str, ...]
    busy: Optional[FrozenSet[str]]
    just_sorted: bool


class DriveWatch(QObject):
    """Has no parent, and lives as long as the thread that reports to it; see
    workers.py. One look at a time: a slow drive is not made faster by two."""

    seen = Signal(object)       # Seen
    _ended = Signal(object, int)

    def __init__(self, inventory: InventoryManager):
        super().__init__()
        self._inventory = inventory
        self._asked: Optional[_Asked] = None        # what the look under way is for
        self._again: Optional[_Asked] = None
        self._turn = 0          # looks from before the last forget() are old news
        self._closed = False
        self.info: Optional[DriveInfo] = None       # what is known about the drive
        self._idle = threading.Event()
        self._idle.set()
        self._ended.connect(self._take)

    def forget(self):
        """Somebody has looked at the drive meanwhile. Not for strangers: that
        question is asked again."""
        self._turn += 1
        if self._asked is not None and self._asked.busy is not None:
            self._again = self._again or self._asked

    def close(self) -> threading.Event:
        """Look at nothing from now on. The event is set once no thread of this
        uses the drive any more."""
        self._closed, self._again = True, None
        self._turn += 1
        return self._idle

    def reopen(self):
        self._closed = False

    def request(self, files: Iterable[str] = (), busy: Optional[Iterable[str]] = None,
                just_sorted: bool = False):
        """Look, and tell with `seen`. `files` are partial files to measure.
        With `busy`, the names downloads are writing, also look for files the
        drive has to be sorted for."""
        self._ask(_Asked(tuple(files), None if busy is None else frozenset(b.lower() for b in busy),
                         just_sorted))

    def _ask(self, asked: _Asked):
        if self._closed:
            return
        if self._asked is not None:
            if asked.busy is not None:
                self._again = asked
            return
        self._asked, self._idle = asked, threading.Event()
        manager = self._inventory
        known = frozenset(item.filename.lower() for item in manager.items.values())
        workers.start(self, self._look, asked, known, self.info, self._turn, self._idle, name="drive-watch")

    def _look(self, asked: _Asked, known: FrozenSet[str], info: Optional[DriveInfo], turn: int,
              idle: threading.Event):
        files, busy, just_sorted = asked
        seen = None
        try:
            manager, sizes = self._inventory, {}
            connected = manager.present()
            if not connected:
                info = None
            elif info is not None:
                info = info.measured_again()
            else:
                info = DriveDetector.inspect_path(manager.ventoy_root)
            for path in files if connected else ():
                try:
                    sizes[path] = os.path.getsize(path)
                except OSError:
                    pass
            strangers = manager.strangers(known, busy) if connected and busy is not None else None
            seen = Seen(connected, info, reserved_bytes(folder=manager.ventoy_root), sizes, strangers,
                        just_sorted)
        except Exception as e:
            log.exception(f"Could not look at the drive: {e}")
        idle.set()
        self._ended.emit(seen, turn)

    def _take(self, seen: Optional[Seen], turn: int):
        self._asked = None
        again, self._again = self._again, None
        if seen is not None and turn == self._turn:
            self.seen.emit(seen)
        if again is not None:
            self._ask(again)
