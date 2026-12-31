"""The window does not wait for a drive that is busy writing."""
import os
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt

from src.core import downloader
from src.core.drive import DriveDetector
from src.core.inventory import InventoryManager
from src.ui.stall_watch import StallWatch
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, asked, installed, land, new_task, open_workspace, press_update, run_update, told)


def _until(qapp, condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it never happened"
        qapp.processEvents()
        time.sleep(0.005)


@pytest.fixture
def slow_drive(monkeypatch):
    """A drive that says nothing until `answer` is set."""
    answer, asked_on = threading.Event(), []
    real = InventoryManager.present

    def present(self):
        asked_on.append(threading.current_thread())
        if threading.current_thread() is not threading.main_thread():
            answer.wait(10)
        return real(self)
    monkeypatch.setattr(InventoryManager, "present", present)
    yield SimpleNamespace(answer=answer, asked_on=asked_on)
    answer.set()


def test_the_regular_look_at_the_drive_is_not_waited_for(installed, qapp, slow_drive, monkeypatch):
    run_update(installed)
    slow_drive.asked_on.clear()
    shown = []
    monkeypatch.setattr(installed.sidebar, "set_drive", lambda *a: shown.append(a))
    monkeypatch.setattr(DriveDetector, "inspect_path", staticmethod(
        lambda path, info=installed.library.drive_info: SimpleNamespace(
            free_gb=3.0, total_gb=9.0, ventoy=info.ventoy, label="")))
    installed._watch.info = None
    installed._look_at_drive()
    installed._look_at_drive()          # the timer, while the drive still says nothing
    assert not shown
    slow_drive.answer.set()
    _until(qapp, lambda: shown)
    assert shown[0][1:3] == (3.0, 9.0) and len(shown) == 1
    assert threading.main_thread() not in slow_drive.asked_on


def test_a_drive_pulled_out_while_downloading_is_noticed(installed, qapp, monkeypatch):
    run_update(installed)
    monkeypatch.setattr(InventoryManager, "present", lambda self: False)
    installed._look_at_drive()
    _until(qapp, lambda: installed.library.away)


def test_an_answer_from_before_does_not_undo_a_later_one(installed, qapp, slow_drive):
    run_update(installed)
    seen = []
    installed._watch.seen.connect(seen.append)
    installed._look_at_drive()
    installed.refresh_drive()
    slow_drive.answer.set()
    _until(qapp, lambda: installed._watch._asked is None)
    assert not seen


def test_coming_back_sorts_the_drive_only_when_something_is_new(installed, qapp, monkeypatch, tmp_path):
    library = installed.library
    _until(qapp, lambda: installed._watch._asked is None and installed._strangers is not None)
    run_update(installed)
    sorted_ = []
    monkeypatch.setattr(library, "refresh", lambda: sorted_.append(1))

    def come_back():
        library._on_app_state(Qt.ApplicationState.ApplicationActive)
        _until(qapp, lambda: installed._watch._asked is None)
        return len(sorted_)
    assert come_back() == 0, "sorted on opening it"
    (tmp_path / "Managed_ISOs" / "holiday.iso").write_bytes(b"x" * 100)
    assert come_back() == 1
    assert come_back() == 1
    (tmp_path / "photo.iso.copy.part").write_bytes(b"x")
    assert come_back() == 1, "a file on its way to the drive root"
    os.remove(tmp_path / "Managed_ISOs" / ARCH_ISO)
    assert come_back() == 2
    (tmp_path / "Managed_ISOs" / "x.iso.part").write_bytes(b"x")
    assert come_back() == 2, "what a download leaves is no news"


def test_a_new_file_is_seen_though_somebody_looks_at_the_drive_meanwhile(
        installed, qapp, slow_drive, monkeypatch, tmp_path):
    _until(qapp, lambda: slow_drive.answer.set() or installed._watch._asked is None)
    slow_drive.answer.clear()
    run_update(installed)
    sorted_ = []
    monkeypatch.setattr(installed.library, "refresh", lambda: sorted_.append(1))
    (tmp_path / "Managed_ISOs" / "holiday.iso").write_bytes(b"x" * 100)
    installed.library._on_app_state(Qt.ApplicationState.ApplicationActive)
    installed.refresh_drive()
    slow_drive.answer.set()
    _until(qapp, lambda: sorted_)


def test_the_drive_is_sorted_once_when_the_last_download_is_over(installed, qapp, monkeypatch):
    _until(qapp, lambda: installed._watch._asked is None)
    sorted_ = []
    monkeypatch.setattr(installed.library, "refresh", lambda: sorted_.append(1))
    installed.library.queue.finished.emit(1, 0)
    _until(qapp, lambda: sorted_)
    assert sorted_ == [1]


def test_an_entry_that_cannot_be_read_hides_no_other(tmp_path):
    manager = InventoryManager(str(tmp_path))
    (tmp_path / "a.iso").write_bytes(b"x")
    try:
        os.symlink(tmp_path / "gone", tmp_path / "0-dangling")
    except OSError:
        pytest.skip("no symlinks here")
    before = manager.strangers(frozenset(), frozenset())
    (tmp_path / "z.iso").write_bytes(b"x")
    assert manager.strangers(frozenset(), frozenset()) != before


def test_nothing_looks_at_a_drive_that_is_left(installed, qapp, slow_drive):
    installed._look_for_news()
    idle = installed._watch.close()
    assert not idle.is_set()
    installed._look_for_news()
    slow_drive.answer.set()
    assert idle.wait(5)
    _until(qapp, lambda: installed._watch._asked is None)
    assert installed._watch._again is None


def test_without_downloads_the_drive_is_sorted_at_once(installed, monkeypatch):
    sorted_ = []
    monkeypatch.setattr(installed.library, "refresh", lambda: sorted_.append(1))
    installed.library._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert sorted_ == [1]


def test_downloads_take_turns_at_writing_out():
    turns, at_once, most = downloader._DriveTurns(), [0], [0]

    def flush(device):
        with turns.flush(device):
            at_once[0] += 1
            most[0] = max(most[0], at_once[0])
            time.sleep(0.03)
            at_once[0] -= 1
    threads = [threading.Thread(target=flush, args=(1,)) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert most[0] == 1


def test_the_window_goes_first_but_not_for_ever(monkeypatch):
    monkeypatch.setattr(downloader, "GIVE_WAY_SECONDS", 0.3)
    turns, flushed = downloader._DriveTurns(), []

    def flush(device):
        with turns.flush(device):
            flushed.append((device, time.monotonic() - began))
    began = time.monotonic()
    with turns.first(1):
        threads = [threading.Thread(target=flush, args=(d,)) for d in (1, 2)]
        [t.start() for t in threads]
        threads[0].join(5)
    threads[1].join(5)
    waited = dict(flushed)
    assert waited[2] < 0.2, "another drive has nothing to do with it"
    assert 0.25 < waited[1] < 2, "a question that stays open holds nobody up"


def test_a_flush_waits_while_the_window_stands_still():
    turns, waits = downloader._DriveTurns(), [True]
    turns.window_waits = lambda: waits[0]
    flushed = threading.Event()

    def flush():
        with turns.flush(1):
            flushed.set()
    thread = threading.Thread(target=flush)
    thread.start()
    assert not flushed.wait(0.1)
    waits[0] = False
    assert flushed.wait(5)
    thread.join(5)


def test_the_window_stands_still_when_it_does_not_come_back(qapp):
    watch = StallWatch()
    assert not watch.is_waiting()
    watch.run(True)
    qapp.processEvents()
    assert not watch.is_waiting()
    time.sleep(0.15)
    assert watch.is_waiting()
    watch.run(False)
    assert not watch.is_waiting()


def test_a_cancelled_download_writes_nothing_out_any_more(tmp_path, monkeypatch):
    task = downloader.DownloadTask("https://example.invalid/x.iso", str(tmp_path / "x.iso"))
    task.is_cancelled = True
    monkeypatch.setattr(downloader, "flush_to_drive", lambda f: pytest.fail("flushed"))
    with open(tmp_path / "x.iso.part", "wb") as f, pytest.raises(downloader._Halted):
        task._flush(f)


def test_nobody_waits_for_the_drive_with_the_lock_in_hand(tmp_path, monkeypatch):
    real = downloader._path_key

    def path_key(path):
        assert downloader._lock.acquire(timeout=1), "asked the drive while holding the lock"
        downloader._lock.release()
        return real(path)
    monkeypatch.setattr(downloader, "_path_key", path_key)
    downloader.discard_files(str(tmp_path / "x.iso"))
    downloader.DownloadTask("https://example.invalid/x.iso", str(tmp_path / "x.iso")).cancel()


def test_the_window_still_goes_first_after_a_long_flush(monkeypatch):
    monkeypatch.setattr(downloader, "GIVE_WAY_SECONDS", 0.4)
    turns, order = downloader._DriveTurns(), []
    begun = threading.Event()

    def long_one():
        with turns.flush(1):
            begun.set()
            time.sleep(0.6)
            order.append("long")

    def next_one():
        with turns.flush(1):
            order.append("next")
    first = threading.Thread(target=long_one)
    first.start()
    begun.wait(5)
    with turns.first(1):
        second = threading.Thread(target=next_one)
        second.start()
        first.join(5)
        time.sleep(0.1)
        order.append("window")
    second.join(5)
    assert order == ["long", "window", "next"]


@pytest.mark.parametrize("size,seconds,expected", [
    (8, 0.1, 24), (64, 0.1, 32), (16, 8, 4), (16, 0, 32)])
def test_a_slow_drive_gets_smaller_portions(size, seconds, expected):
    mb = 1024 * 1024
    assert downloader._next_flush(size * mb, seconds) == pytest.approx(expected * mb, rel=0.01)


def test_the_log_says_what_held_the_window_up(qapp, monkeypatch):
    from src.ui import stall_watch
    monkeypatch.setattr(stall_watch, "STALL_SECONDS", 0.1)
    said = []
    monkeypatch.setattr(stall_watch.log, "info", said.append)
    watch = StallWatch()
    watch.run(True)

    def something_slow():
        time.sleep(0.5)
    something_slow()
    watch.run(False)
    assert any("held up in something_slow (test_responsive.py:" in text for text in said)


# -- what is written to the drive when a download ends -------------------------

def test_an_arrived_iso_is_recorded_by_its_own_thread(installed, qapp, monkeypatch):
    recorded_on, real = [], InventoryManager.add_or_update

    def add(self, *args, **kwargs):
        recorded_on.append(threading.current_thread())
        return real(self, *args, **kwargs)
    monkeypatch.setattr(InventoryManager, "add_or_update", add)
    library = installed.library
    _, task = run_update(installed)
    with open(task.dest_path, "wb") as f:
        f.write(b"new")
    transfer = threading.Thread(target=task.callbacks["completion_callback"], args=(True, ""))
    transfer.start()
    transfer.join(10)
    assert recorded_on == [transfer], "before the window knows"
    _until(qapp, lambda: not library.active_tasks)
    assert recorded_on == [transfer], "once is enough"
    assert library.cards[ARCH].item.version == "2026.10.01"
    assert not os.path.exists(os.path.join(library.inventory_mgr.managed_dir, ARCH_ISO))


def test_the_records_can_be_read_while_one_is_added(tmp_path):
    from src.core.inventory import InventoryItem
    manager = InventoryManager(str(tmp_path))
    record = InventoryItem("a", "b", "A", "1", "a.iso")
    manager.items = type(manager.items)({str(i): record for i in range(50)})
    for i, _ in enumerate(manager.items.values()):
        manager.items[f"new{i}"] = record
    for i, ck in enumerate(manager.items):
        del manager.items[ck]
    assert not manager.items


def test_many_isos_are_adopted_with_one_write(tmp_path, monkeypatch):
    names = ["archlinux-2026.01.01-x86_64.iso", "debian-13.1.0-amd64-netinst.iso",
             "Fedora-KDE-Desktop-Live-43-1.6.x86_64.iso"]
    for name in names:
        (tmp_path / name).write_bytes(b"x" * 100)
    manager = InventoryManager(str(tmp_path))
    os.makedirs(manager.managed_dir, exist_ok=True)
    images = manager.find_candidates()
    assert len(images) >= 2
    writes, real = [], InventoryManager._save
    monkeypatch.setattr(InventoryManager, "_save", lambda self: writes.append(1) or real(self))
    assert manager.adopt_many([(i, i.filename) for i in images], {"other.iso": True}) == (
        [""] * (len(images) + 1))
    assert len(writes) == 1
    again = InventoryManager(str(tmp_path))
    assert {i.filename for i in again.items.values()} == {i.filename for i in images}
    assert "other.iso" in again.excluded


def test_none_is_adopted_when_it_cannot_be_written_down(tmp_path, monkeypatch):
    (tmp_path / "archlinux-2026.01.01-x86_64.iso").write_bytes(b"x" * 100)
    manager = InventoryManager(str(tmp_path))
    os.makedirs(manager.managed_dir, exist_ok=True)
    images = manager.find_candidates()
    monkeypatch.setattr(InventoryManager, "_save", lambda self: "no")
    assert manager.adopt_many([(i, "x") for i in images], {"b.iso": True}) == (
        ["no"] * (len(images) + 1))
    assert not manager.items and "b.iso" not in manager.excluded


def test_starting_beside_a_running_download_asks_the_drive_nothing(installed, monkeypatch):
    library = installed.library
    _, running = run_update(installed)
    running.done.clear()
    task = new_task(installed, "debian-13.2.0-amd64-netinst.iso", "13.2.0", "debian", "netinst",
                    "Debian Net Install")
    task.needed_bytes = 1000
    library._look_ahead(task)                   # as the worker does before it hands it over
    press_update(installed, "debian::netinst", "13.2.0")
    window, real = threading.main_thread(), os.path.lexists
    asked_here = []
    monkeypatch.setattr(os.path, "lexists", lambda path: (
        asked_here.append(path) if threading.current_thread() is window else None, real(path))[1])
    monkeypatch.setattr(type(library), "free_bytes", lambda self: asked_here.append("free") or 0)
    library._on_ready_slot("debian::netinst", library._download_tokens["debian::netinst"], task)
    assert library.active_tasks["debian::netinst"] is task and not asked_here
    running.done.set()


def test_files_added_beside_a_running_download_are_looked_at_on_a_thread(
        installed, qapp, tmp_path_factory, monkeypatch, told):
    from src.ui import bringing_in
    library = installed.library
    _, running = run_update(installed)
    running.done.clear()
    source = tmp_path_factory.mktemp("pc") / "tool.iso"
    source.write_bytes(b"x" * 1000)
    looked_on, real = [], bringing_in.is_on
    monkeypatch.setattr(bringing_in, "is_on", lambda *a: (
        looked_on.append(threading.current_thread()), real(*a))[1])
    library.add_files([str(source), str(source)])
    _until(qapp, lambda: library._incoming)
    assert looked_on and threading.main_thread() not in looked_on
    assert len(library._incoming) == 1 and "being copied already" in told[-1][1]
    copied = os.path.join(library.inventory_mgr.ventoy_root, "tool.iso")
    _until(qapp, lambda: os.path.exists(copied))
    running.done.set()
