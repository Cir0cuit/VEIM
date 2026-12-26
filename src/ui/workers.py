"""Threads that report to an object of the UI.

Such an object can outlive the view it belongs to: a thread that is still at
work has it to report to. Python then deleted it wherever the last mention of
it went, which was on that thread, while the UI thread was handing it the very
report - and that ended the process. So each is kept here until its thread is
over, and is let go by the UI thread.
"""
import threading
from typing import Callable, List, Tuple

from PySide6.QtCore import QObject

_kept: List[Tuple[Callable[[], bool], QObject]] = []


def keep(owner: QObject, is_over: Callable[[], bool]):
    """Hold on to `owner` until `is_over()`, or a little longer. On the UI
    thread only, as start() is: this is also where the others are let go."""
    _kept[:] = [entry for entry in _kept if not entry[0]()]
    _kept.append((is_over, owner))


def start(owner: QObject, target: Callable[..., None], *args, name: str = ""):
    """Run `target` on a thread of its own, which reports to `owner`."""
    thread = threading.Thread(target=target, args=args, name=name or None, daemon=True)
    keep(owner, lambda: not thread.is_alive())
    thread.start()
