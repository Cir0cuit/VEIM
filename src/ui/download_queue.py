"""Whose turn it is to download, and how far all of it is together.

The library puts its downloads in here and says how each one ended. What shows
progress outside the rows - the sidebar, the window's title, the taskbar -
only listens. Nothing in here touches the drive or the network.
"""
import contextlib
import math
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QObject, QTimer, Signal

from src.core import settings
from src.core.downloader import DownloadTask
from src.ui.components import is_stalled

# How many run at once. More share the same link and the same stick, and hours
# pass before the first of them can be booted.
PARALLEL_DEFAULT = 2
PARALLEL_MAX = 4

# How often progress is looked at. Nothing is reported by a transfer whose
# mirror has gone silent, so this cannot be left to the transfers.
TICK_MS = 1000

# An image is counted as done once it is on the drive, not once its bytes are:
# checking it and writing it out can take minutes.
ALMOST = 0.99

WAITING, ASIDE, RUNNING = "waiting", "aside", "running"
DONE, FAILED, GONE = "done", "failed", "gone"       # how one ends


def parallel_limit() -> int:
    """The user's choice of how many run at once."""
    return max(1, min(PARALLEL_MAX, settings.get("parallel_downloads", PARALLEL_DEFAULT)))


def ordinal(n: int) -> str:
    ending = "th" if n % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{ending}"


def waiting_text(position: int) -> str:
    """What the row of the `position`th in line says."""
    return "Waiting, next in line" if position == 1 else f"Waiting, {ordinal(position)} in line"


def time_left(seconds: Optional[float]) -> str:
    """"12 min left", "" when it cannot be told. In minutes: how large the ones
    still waiting are is an estimate."""
    if seconds is None:
        return ""
    if seconds < 60:
        return "less than a minute left"
    minutes = math.ceil(seconds / 60)
    if minutes < 60:
        return f"{minutes} min left"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min left" if minutes else f"{hours} h left"


@dataclass
class _Entry:
    begin: Callable[[], None]
    state: str = WAITING
    # Runs with nothing beside it: it needs room that another would take.
    alone: bool = False
    # Whoever asked for it may be gone by the time it starts.
    unattended: bool = False
    expected: int = 0           # bytes, as far as known before it starts
    task: Optional[DownloadTask] = None


class DownloadQueue(QObject):
    """First come, first served, a few at a time.

    A round is everything from the first download put into an empty queue until
    it is empty again; the counts are the round's, and stay until the next.
    `ready` is asked before one is started: with the drive gone, those waiting
    go on waiting instead of failing one after the other.
    """

    turns_changed = Signal()        # who is waiting, and behind how many
    progressed = Signal()           # every second while one runs, and with every change
    only_aside = Signal()           # all that is left has been set aside
    one_failed = Signal()
    finished = Signal(int, int)     # the round is over: how many done, how many failed

    def __init__(self, ready: Callable[[], bool], parent=None):
        super().__init__(parent)
        self._ready = ready
        self._entries: Dict[str, _Entry] = {}       # in the order they came
        self.done = 0
        self.failed = 0
        self._sizes: List[int] = []         # of what the round has fetched so far
        self._left: Optional[float] = None
        self._round = False         # one is under way
        self._advancing = False
        self._closed = False
        self._tick = QTimer(self)
        self._tick.setInterval(TICK_MS)
        self._tick.timeout.connect(self._on_tick)

    # -- what the library says ---------------------------------------------

    def add(self, ck: str, begin: Callable[[], None], expected: int = 0,
            unattended: bool = False):
        """Put a download in line. `begin` is called when its turn comes, which
        may be at once; from then on it counts as running until end()."""
        if not self._round:
            self._round = True
            self.done = self.failed = 0
            self._sizes = []
        self._entries[ck] = _Entry(begin, expected=expected, unattended=unattended)
        self.advance()

    @contextlib.contextmanager
    def several(self):
        """What is added in this block goes in line together: nothing starts,
        and nobody is told, before the last of it is there."""
        self._advancing = True
        try:
            yield
        finally:
            self._advancing = False
            self.advance()

    def attach(self, ck: str, task: DownloadTask):
        """The transfer a running one has become."""
        if ck in self._entries:
            self._entries[ck].task = task

    def set_aside(self, ck: str):
        """Let the others go first; only_aside says when they have."""
        self._entries[ck].state = ASIDE
        self.advance()

    def take_back(self, ck: str, begin: Callable[[], None]):
        """Put one that was set aside in line again, to run alone."""
        entry = self._entries[ck]
        entry.begin, entry.state, entry.alone = begin, WAITING, True
        self.advance()

    def end(self, ck: str, how: str):
        """`ck` is over: DONE, FAILED, or GONE when the user took it back."""
        entry = self._entries.pop(ck, None)
        if entry is None:
            return
        if how == DONE:
            self.done += 1
            if entry.task is not None and entry.task.total_bytes > 0:
                self._sizes.append(entry.task.total_bytes)
        elif how == FAILED:
            self.failed += 1
            self.one_failed.emit()
        self.advance()

    def advance(self):
        """Start whatever may start now."""
        if self._advancing or self._closed:
            return              # the loop below looks again after each start
        self._advancing = True
        try:
            entry = self._next()
            while entry is not None:
                entry.state = RUNNING
                entry.begin()
                entry = self._next()
        finally:
            self._advancing = False
        for entry in self._in(WAITING):
            entry.unattended = True
        self._announce()

    def close(self):
        """Start nothing any more."""
        self._closed = True
        self._entries.clear()
        self._tick.stop()
        self.progressed.emit()

    # -- what others ask ---------------------------------------------------

    def _in(self, state: str) -> List[_Entry]:
        return [e for e in self._entries.values() if e.state == state]

    @property
    def running(self) -> int:
        return len(self._in(RUNNING))

    @property
    def waiting(self) -> List[str]:
        """Who is in line, the next one first."""
        return [ck for ck, e in self._entries.items() if e.state == WAITING]

    @property
    def is_only_aside(self) -> bool:
        return bool(self._entries) and all(e.state == ASIDE for e in self._entries.values())

    def holds(self, ck: str) -> bool:
        """Whether it is one of the round and not over."""
        return ck in self._entries

    def is_waiting(self, ck: str) -> bool:
        """Whether nothing has been done for it yet."""
        return ck in self._entries and self._entries[ck].state != RUNNING

    def is_unattended(self, ck: str) -> bool:
        return ck in self._entries and self._entries[ck].unattended

    @property
    def total(self) -> int:
        return self.done + self.failed + len(self._entries)

    @property
    def fraction(self) -> Optional[float]:
        """How much of the round is done, None while that cannot be told. Each
        download counts the same: how large one is shows only once it runs."""
        parts = [self._part(e) for e in self._entries.values()]
        if not parts or not self.done and all(part is None for part in parts):
            return None
        return (self.done + sum(part or 0.0 for part in parts)) / (self.done + len(parts))

    @property
    def seconds_left(self) -> Optional[float]:
        """An estimate for all that is left, None when there is nothing to base
        one on."""
        return self._left

    # -- inside --------------------------------------------------------------

    def _next(self) -> Optional[_Entry]:
        entry = next(iter(self._in(WAITING)), None)
        running = self._in(RUNNING)
        if (entry is None or self._closed or len(running) >= parallel_limit()
                or running and (entry.alone or any(e.alone for e in running))):
            return None
        return entry if self._ready() else None

    def _announce(self):
        self._left = self._estimate()
        if self._in(RUNNING):
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()
        self.turns_changed.emit()
        self.progressed.emit()
        if self.is_only_aside:
            self.only_aside.emit()
        elif self._round and not self._entries:
            self._round = False
            self.finished.emit(self.done, self.failed)

    def _on_tick(self):
        estimate = self._estimate()
        if estimate is not None and self._left is not None:
            # The speed goes up and down; the time left should not.
            estimate = self._left + (estimate - self._left) * 0.3
        self._left = estimate
        self.progressed.emit()

    @staticmethod
    def _part(entry: _Entry) -> Optional[float]:
        task = entry.task
        if task is None or task.total_bytes <= 0:
            return None
        return min(ALMOST, task.downloaded_bytes / task.total_bytes)

    def _estimate(self) -> Optional[float]:
        tasks = [e.task for e in self._in(RUNNING) if e.task is not None]
        speed = sum(t.speed_mbps for t in tasks if not is_stalled(t)) * 1024 ** 2
        if speed <= 0:
            return None
        sizes = self._sizes + [t.total_bytes for t in tasks if t.total_bytes > 0]
        left = 0.0
        for entry in self._entries.values():
            task = entry.task
            if task is not None and task.total_bytes > 0:
                left += task.total_bytes - task.downloaded_bytes
            elif entry.expected or sizes:
                left += entry.expected or sum(sizes) / len(sizes)
            else:
                return None
        return left / speed
