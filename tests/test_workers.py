"""Objects a thread reports to stay until it is over, and go on the UI thread."""
import gc
import threading
import time
import weakref

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QObject, Signal

from src.ui import workers


class Reporter(QObject):
    said = Signal(int)


@pytest.fixture(autouse=True)
def nothing_kept():
    before = list(workers._kept)
    workers._kept.clear()
    yield
    workers._kept[:] = before


def _until(condition):
    deadline = time.monotonic() + 10
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.001)
    assert condition()


def test_the_last_one_to_let_go_is_not_the_thread(qapp):
    """Regression: a listing left behind by its view was deleted by the thread
    that had just reported to it, and the process ended."""
    gate, over = threading.Event(), []

    def work(owner):
        gate.wait(10)
        owner.said.emit(1)
        over.append(threading.current_thread())
    owner = Reporter()
    ref = weakref.ref(owner)
    workers.start(owner, work, owner)
    del owner
    gate.set()
    _until(lambda: over)
    over[0].join(10)
    gc.collect()
    assert ref() is not None

    workers.start(Reporter(), lambda: None)         # the next one makes room
    gc.collect()
    assert ref() is None


def test_one_whose_thread_is_still_at_work_is_kept(qapp):
    ended = threading.Event()
    owner = Reporter()
    ref = weakref.ref(owner)
    workers.keep(owner, ended.is_set)
    del owner
    workers.keep(Reporter(), ended.is_set)
    gc.collect()
    assert ref() is not None
    ended.set()
    workers.keep(Reporter(), ended.is_set)
    gc.collect()
    assert ref() is None and len(workers._kept) == 1


def test_listings_dropped_under_way_end_nothing(qapp, tmp_path):
    from src.core.inventory import InventoryManager
    from src.ui.image_listing import ImageListing
    manager = InventoryManager(str(tmp_path))
    for _ in range(200):
        ImageListing(manager).request(0)
        qapp.processEvents()
    _until(lambda: all(is_over() for is_over, _ in workers._kept))
