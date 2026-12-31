"""The bootable files on the drive that VEIM does not manage, listed without
holding the window up.

Ventoy looks through the whole drive, so VEIM has to as well, and a stick full
of photos takes seconds. That used to happen on the UI thread, again after
every download.
"""
import threading
from dataclasses import replace
from typing import List, Optional, Set

from PySide6.QtCore import QObject, Signal

from src.core.inventory import InventoryManager, UnmanagedImage
from src.core.logger import log
from src.ui import workers

# How long whoever asks for a listing waits for it. A normal stick answers
# within it, and its rows are then there from the first moment.
WAIT_SECONDS = 0.15


class _Scan:
    """One look through the drive, on a thread of its own."""

    def __init__(self):
        self.done = threading.Event()
        self.stop = threading.Event()       # the drive is to be let go
        self.images: Optional[List[UnmanagedImage]] = None      # None when it failed
        self.present = False                # whether the drive was still there after it


class ImageListing(QObject):
    """The last listing, and the one under way. Never more than one runs: a
    slow drive is not made faster by being walked twice.

    Has no parent, and lives as long as the thread that may still report to
    it; see workers.py.
    """

    changed = Signal()          # a listing that was not waited for has come in
    _ended = Signal(object)     # _Scan, from the worker thread

    def __init__(self, inventory: InventoryManager):
        super().__init__()
        self._inventory = inventory
        self._images: List[UnmanagedImage] = []
        self.known = False      # whether the drive has been listed at all yet
        self._scan: Optional[_Scan] = None
        self._again = False     # asked for since the one under way began
        self._forgotten: Set[str] = set()       # what forget() was told since then
        self._closed = False
        self._ended.connect(self._take)

    @property
    def images(self) -> List[UnmanagedImage]:
        """What the last listing found, less what VEIM manages by now."""
        manager = self._inventory
        managed = {f"/managed_isos/{item.filename.lower()}" for item in manager.items.values()}
        waiting = {name.lower() for name in manager.to_delete}
        return [replace(image, excluded=image.filename in manager.excluded,
                        to_delete=image.in_managed and image.filename.lower() in waiting)
                for image in self._images if image.ventoy_path.lower() not in managed]

    def forget(self, image: UnmanagedImage):
        """This file is gone from where it was, before the next listing says
        so - and also if the one under way has seen it there."""
        self._forgotten.add(image.ventoy_path)
        self._images = [i for i in self._images if i.ventoy_path != image.ventoy_path]

    def request(self, wait: Optional[float] = None) -> bool:
        """List the drive again. True when the answer is there already;
        otherwise `changed` follows. By default the caller waits a moment."""
        if self._closed:
            return False
        if self._scan is not None:
            self._again = True
            return False
        scan = _Scan()
        walk = self._inventory.image_scan(scan.stop.is_set)
        self._scan = scan
        self._forgotten.clear()

        def _worker():
            try:
                # What the rows say about the boot menu goes by it.
                with self._inventory.lock:
                    self._inventory.ventoy_config.load()
                scan.images = walk()
            except Exception as e:
                log.exception(f"Could not list the images on the drive: {e}")
            # Asked here: a drive that is written to takes its time to answer.
            scan.present = self._inventory.present()
            scan.done.set()
            self._ended.emit(scan)

        workers.start(self, _worker)
        if scan.done.wait(WAIT_SECONDS if wait is None else wait):
            return self._accept(scan)
        return False

    def _accept(self, scan: _Scan) -> bool:
        self._scan = None
        # With the drive pulled out meanwhile, nothing found means nothing.
        if not scan.present:
            return False
        self.known = True
        if scan.images is not None:
            self._images = [i for i in scan.images if i.ventoy_path not in self._forgotten]
        return True

    def _take(self, scan: _Scan):
        if scan is not self._scan:
            return              # waited for
        again, self._again = self._again, False
        if scan.stop.is_set():
            self._scan, news = None, False      # it has not seen the whole drive
        else:
            # Shown even when another was asked for meanwhile: on a slow drive
            # that is always so, and nothing new would ever be.
            news = self._accept(scan)
        if again:
            news = self.request(0) or news
        if news:
            self.changed.emit()

    def close(self) -> threading.Event:
        """List nothing from now on, and break off what is under way. The event
        is set once no thread of this listing reads the drive any more; after
        reopen(), the next listing waits for that as well."""
        self._closed, self._again = True, False
        if self._scan is not None:
            self._scan.stop.set()
            return self._scan.done
        idle = threading.Event()
        idle.set()
        return idle

    def reopen(self):
        self._closed = False
