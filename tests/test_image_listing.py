"""Listing the images VEIM does not manage, away from the UI thread."""
import os
import threading
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt

from src.core.inventory import InventoryManager
from src.ui import image_listing
from src.ui.image_listing import ImageListing
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, asked, installed, land, open_workspace, run_update, told)


class Gate:
    """Holds every walk of the drive until it is opened, and counts them."""

    def __init__(self, monkeypatch):
        self.open = threading.Event()
        self.walks = self.at_once = self.most_at_once = 0
        real = InventoryManager.image_scan

        def image_scan(manager):
            walk = real(manager)

            def held():
                self.walks += 1
                self.at_once += 1
                self.most_at_once = max(self.most_at_once, self.at_once)
                assert threading.current_thread() is not threading.main_thread()
                found = walk()
                self.open.wait(10)
                self.at_once -= 1
                return found
            return held
        monkeypatch.setattr(InventoryManager, "image_scan", image_scan)


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setattr(image_listing, "WAIT_SECONDS", 0.05)
    gate = Gate(monkeypatch)
    yield gate
    gate.open.set()


def _until(qapp, condition):
    deadline = time.monotonic() + 10
    while not condition() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    assert condition()


def test_a_slow_drive_opens_at_once_and_says_it_is_being_read(open_workspace, gate, qapp, tmp_path):
    (tmp_path / "mine.iso").write_bytes(b"iso")
    ws = open_workspace()
    lib = ws.library
    assert lib.lbl_reading.isVisible() and lib.lbl_unmanaged.isVisible()
    assert lib.lbl_reading.text() == "Reading the drive…"
    assert lib.empty_container.isHidden(), "called empty before it was read"

    gate.open.set()
    _until(qapp, lambda: lib.unmanaged_rows)
    assert lib.lbl_reading.isHidden() and list(lib.unmanaged_rows) == ["/mine.iso"]


def test_an_empty_drive_is_called_empty_once_it_was_read(open_workspace, gate, qapp):
    lib = open_workspace().library
    gate.open.set()
    _until(qapp, lambda: lib.listing.known)
    _until(qapp, lambda: not lib.empty_container.isHidden())
    assert lib.lbl_unmanaged.isHidden()


def test_one_walk_at_a_time_and_none_forgotten(qapp, gate, tmp_path):
    (tmp_path / "a.iso").write_bytes(b"iso")
    listing = ImageListing(InventoryManager(str(tmp_path)))
    assert not listing.request()
    _until(qapp, lambda: gate.at_once == 1)
    (tmp_path / "b.iso").write_bytes(b"iso")
    for _ in range(3):
        assert not listing.request()
    gate.open.set()
    _until(qapp, lambda: len(listing.images) == 2)
    assert gate.walks == 2 and gate.most_at_once == 1


def test_a_listing_that_was_overtaken_changes_nothing(qapp, gate, tmp_path):
    listing = ImageListing(InventoryManager(str(tmp_path)))
    gate.open.set()
    _until(qapp, lambda: listing.request() or listing.known)
    gate.open.clear()
    (tmp_path / "a.iso").write_bytes(b"iso")
    listing.request()
    _until(qapp, lambda: gate.at_once == 1)
    time.sleep(0.05)                    # past the walk itself, which has seen it
    os.remove(tmp_path / "a.iso")
    listing.request()
    seen = []
    listing.changed.connect(lambda: seen.append([i.path for i in listing.images]))
    gate.open.set()
    _until(qapp, lambda: seen)
    assert seen == [[]]


def test_a_walk_that_fails_keeps_what_was_listed(qapp, tmp_path, monkeypatch):
    (tmp_path / "a.iso").write_bytes(b"iso")
    listing = ImageListing(InventoryManager(str(tmp_path)))
    assert listing.request() and len(listing.images) == 1
    monkeypatch.setattr(InventoryManager, "image_scan", lambda self: lambda: 1 / 0)
    listing.request()
    assert len(listing.images) == 1


def test_nothing_found_on_a_drive_that_went_is_no_answer(qapp, tmp_path, monkeypatch):
    (tmp_path / "a.iso").write_bytes(b"iso")
    manager = InventoryManager(str(tmp_path))
    listing = ImageListing(manager)
    listing.request()
    os.remove(tmp_path / "a.iso")
    monkeypatch.setattr(manager, "present", lambda: False)
    assert not listing.request()
    assert len(listing.images) == 1


def test_closing_says_when_the_drive_is_no_longer_read(qapp, gate, tmp_path):
    listing = ImageListing(InventoryManager(str(tmp_path)))
    listing.request()
    quiet = listing.close()
    assert not quiet.is_set()
    assert not listing.request() and gate.walks == 1
    gate.open.set()
    assert quiet.wait(10)
    assert listing.close().is_set()


# ----------------------------------------------------- when it is listed

def test_a_transfer_goes_by_the_last_listing(installed, monkeypatch):
    """Regression: every download that ended had the whole drive walked."""
    lib = installed.library
    walks = []
    real = InventoryManager.image_scan
    monkeypatch.setattr(InventoryManager, "image_scan",
                        lambda self: walks.append(1) or real(self))
    _, task = run_update(installed)
    land(installed, ARCH, task)
    run_update(installed, version="2026.11.01", filename="archlinux-2026.11.01-x86_64.iso")
    lib._cancel_download(ARCH)
    run_update(installed, version="2026.11.01", filename="archlinux-2026.11.01-x86_64.iso")
    lib._on_complete_slot(ARCH, False, "gone")
    assert walks == []
    assert lib.unmanaged_rows == {}, "what has landed is not one VEIM does not manage"


@pytest.mark.parametrize("action", ["adopt", "delete"])
def test_a_file_that_was_moved_or_deleted_goes_before_a_slow_listing_says_so(
        installed, monkeypatch, gate, tmp_path, action):
    lib = installed.library
    (tmp_path / "linuxmint-22.2-cinnamon-64bit.iso").write_bytes(b"iso")
    gate.open.set()
    monkeypatch.setattr(image_listing, "WAIT_SECONDS", 10)
    lib.refresh_installed_list()
    [row] = lib.unmanaged_rows.values()
    gate.open.clear()
    monkeypatch.setattr(image_listing, "WAIT_SECONDS", 0.05)
    monkeypatch.setattr(lib, "_ask_delete", lambda image: True)
    (row.btn_adopt if action == "adopt" else row.btn_delete).click()
    assert lib.unmanaged_rows == {}


def test_an_old_iso_still_in_use_is_listed_and_left_to_veim(installed, monkeypatch, tmp_path):
    lib = installed.library
    real = os.remove
    monkeypatch.setattr(os, "remove", lambda p: (_ for _ in ()).throw(PermissionError(13, "in use"))
                        if str(p).endswith(ARCH_ISO) else real(p))
    _, task = run_update(installed)
    land(installed, ARCH, task)

    row = lib.unmanaged_rows[f"/Managed_ISOs/{ARCH_ISO}"]
    assert "Replaced by an update" in row.meta.fullText()
    assert row.btn_adopt.isHidden() and row.btn_rename.isHidden()
    assert lib.btn_adopt.isHidden()
    assert f"The old {ARCH_ISO} could not be deleted" in lib.notices.text("problem")


@pytest.mark.parametrize("how", ["focus", "F5"])
def test_what_was_copied_onto_the_drive_meanwhile_shows_up(installed, qapp, tmp_path, how):
    lib = installed.library
    (tmp_path / "HBCD_PE_x64.iso").write_bytes(b"iso")
    if how == "focus":
        lib._on_app_state(Qt.ApplicationState.ApplicationActive)
    else:
        from PySide6.QtGui import QShortcut
        [key] = [s for s in installed.findChildren(QShortcut) if s.key().toString() == "F5"]
        key.activated.emit()
    _until(qapp, lambda: list(lib.unmanaged_rows) == ["/HBCD_PE_x64.iso"])


def test_a_file_still_arriving_is_looked_at_again(installed, tmp_path):
    lib = installed.library
    lib.tidy_managed()
    assert not lib._tidy_later.isActive()

    arriving = tmp_path / "Managed_ISOs" / "mine.iso"
    arriving.write_bytes(b"iso")
    lib.tidy_managed()
    assert lib._tidy_later.isActive() and lib._tidy_later.interval() > 60_000
    assert arriving.exists()

    old = time.time() - 3600
    os.utime(arriving, (old, old))
    lib._tidy_later.stop()
    lib.tidy_managed()
    assert not arriving.exists() and not lib._tidy_later.isActive()
    assert list(lib.unmanaged_rows) == ["/mine.iso"]


def test_a_file_dated_in_the_future_is_not_looked_at_for_ever(installed, tmp_path):
    future = tmp_path / "Managed_ISOs" / "mine.iso"
    future.write_bytes(b"iso")
    ahead = time.time() + 86400
    os.utime(future, (ahead, ahead))
    installed.library.tidy_managed()
    assert not installed.library._tidy_later.isActive()
