"""Choosing a drive: what is listed, and what happens before one is opened."""
import os
import threading

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QPushButton

from src.core import definitions, settings
from src.core.drive import DriveDetector, DriveInfo
from src.ui import drive_picker
from src.ui.drive_picker import DrivePickerView, is_last_used


def make_drive(path, label="", ventoy=True, **facts):
    return DriveInfo(path=path, label=label, filesystem="exFAT", total_gb=57.3, free_gb=21.4,
                     used_gb=35.9, free_pct=37.0, is_ventoy=bool(ventoy), is_removable=True,
                     has_managed_folder=False, ventoy=ventoy, **facts)


class Computer:
    """The drives plugged in, and how often each question about them was asked."""

    def __init__(self):
        self.drives = []
        self.listings = 0
        self.signature = "a"

    def list(self):
        self.listings += 1
        return list(self.drives)

    def plug(self, *drives):
        self.drives = list(drives)
        self.signature += "+"


@pytest.fixture
def computer(monkeypatch):
    computer = Computer()
    monkeypatch.setattr(DriveDetector, "get_drives", staticmethod(computer.list))
    monkeypatch.setattr(DriveDetector, "signature", staticmethod(lambda: computer.signature))
    # Long enough never to give up on a thread the test did not hold back.
    monkeypatch.setattr(drive_picker, "LISTING_WAIT", 10)
    return computer


@pytest.fixture
def opened():
    return []


@pytest.fixture
def show(qtbot, computer, opened):
    def _show(*drives, message=""):
        computer.drives = list(drives)
        picker = DrivePickerView(opened.append, message=message)
        qtbot.addWidget(picker)
        picker.resize(920, 620)
        picker.show()
        return picker
    return _show


@pytest.fixture
def stick(tmp_path):
    """A folder that is there to be opened, as path and label."""
    folder = tmp_path / "KINGSTON"
    folder.mkdir()
    return str(folder)


def paths(picker):
    return [picker.list_layout.itemAt(i).widget().drive.path
            for i in range(picker.list_layout.count() - 1)]


def last_used(drive):
    settings.set("last_drive", {"path": drive.path, "label": drive.label})


# ------------------------------------------------------------- what is listed

def test_ventoy_drives_come_first_and_the_last_used_one_before_them(show):
    plain = make_drive("/a", ventoy=False)
    one, two = make_drive("/b"), make_drive("/c")
    last_used(two)
    picker = show(plain, one, two)
    assert paths(picker) == ["/c", "/b", "/a"]
    assert [card.last_used for card in picker.cards] == [True, False, False]


def test_the_last_used_drive_has_the_focus_and_nothing_opens_by_itself(show, opened, qtbot):
    drive = make_drive("/b", "STICK")
    last_used(drive)
    picker = show(make_drive("/a"), drive)
    assert picker.focusWidget() is picker.cards[0].btn
    qtbot.wait(20)
    assert opened == []


def test_a_last_used_drive_far_down_the_list_is_scrolled_to(show, qtbot):
    plain = make_drive("/z", "STICK", ventoy=False)
    last_used(plain)
    picker = show(*[make_drive(f"/{name}") for name in "abcdefgh"], plain)
    picker.activateWindow()
    bar = picker.scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0 and bar.value() == bar.maximum())


def test_without_a_last_used_drive_no_button_asks_for_attention(show):
    picker = show(make_drive("/a"))
    assert picker.focusWidget() is picker.scroll


def test_another_stick_with_the_same_letter_is_not_the_last_used_one():
    last_used(make_drive("/b", "ONE"))
    assert is_last_used(make_drive("/b", "ONE"))
    assert not is_last_used(make_drive("/b", "TWO"))
    assert not is_last_used(make_drive("/c", "ONE"))


@pytest.mark.parametrize("stored", ["E:\\", {}, {"path": 3}, {"path": ""}])
def test_a_last_used_drive_that_makes_no_sense_is_none(stored):
    settings.set("last_drive", stored)
    assert not is_last_used(make_drive("/b"))


def test_the_system_disk_is_not_offered(show):
    picker = show(make_drive("/data", ventoy=None, is_system=True), make_drive("/b"))
    assert paths(picker) == ["/b"]


def test_no_ventoy_drive_is_said_above_the_list_with_the_way_out(show, monkeypatch, computer):
    links = []
    monkeypatch.setattr(drive_picker, "open_link", lambda url, parent: links.append(url))
    picker = show(make_drive("/a", ventoy=False))
    assert picker.no_ventoy.text().startswith(
        "No Ventoy drive found. Plug it in, or install Ventoy on a USB drive first.")
    picker.no_ventoy.btn.click()
    assert links == ["https://www.ventoy.net/"]

    computer.plug(make_drive("/a", ventoy=False), make_drive("/b"))
    picker._look_for_change()
    assert picker.no_ventoy.text() == ""


@pytest.mark.parametrize("system, said", [("Linux", True), ("Windows", False)])
def test_linux_says_that_a_drive_has_to_be_mounted(show, monkeypatch, system, said):
    monkeypatch.setattr(drive_picker.platform, "system", lambda: system)
    picker = show()
    assert picker._empty.title.text() == "No Ventoy drive found"
    assert ("mounted" in picker._empty.body.text()) is said


def test_a_long_path_leaves_the_select_button_on_the_card(show, qapp):
    from src.core.branding import load_fonts
    load_fonts()
    name = "A very descriptive name for a bootable stick " * 4
    picker = show(make_drive(f"/run/media/someone/{name}", name),
                  make_drive("E:\\", name, warning="Mounted read-only."))
    qapp.processEvents()
    for card in picker.cards:
        assert card.width() <= picker.scroll.viewport().width()
        assert card.rect().contains(card.btn.geometry())
    assert picker.cards[0].title.toolTip() == picker.cards[0].drive.path


def test_a_label_the_path_already_ends_in_is_not_repeated():
    assert drive_picker._label_beside(make_drive("/media/me/STICK", "STICK")) == ""
    assert drive_picker._label_beside(make_drive("E:\\", "E:\\")) == ""
    assert drive_picker._label_beside(make_drive("E:\\", "STICK")) == "STICK"


def test_the_buttons_say_which_drive_they_open(show):
    picker = show(make_drive("E:\\", "STICK"))
    assert picker.cards[0].btn.accessibleName() == "Select E: STICK"


# ----------------------------------------------------- drives coming and going

def test_a_drive_that_is_plugged_in_appears(show, computer, qtbot, monkeypatch):
    monkeypatch.setattr(drive_picker, "POLL_MS", 10)
    monkeypatch.setattr(drive_picker, "SETTLE_MS", 30)
    picker = show()
    qtbot.wait(60)
    assert computer.listings == 1, "the drives were asked although nothing changed"

    computer.plug(make_drive("/b"))
    qtbot.waitUntil(lambda: [c.drive.path for c in picker.cards] == ["/b"])
    # And looked at again: it may not have been readable the first time.
    computer.drives.append(make_drive("/c"))
    qtbot.waitUntil(lambda: paths(picker) == ["/b", "/c"])
    assert computer.listings == 3


def test_macos_is_given_longer_for_a_second_look(show, monkeypatch):
    monkeypatch.setattr(drive_picker.platform, "system", lambda: "Darwin")
    assert [t.interval() for t in show()._settle] == [1500, 6000]


def test_nothing_is_looked_for_while_the_picker_is_hidden(show):
    picker = show()
    assert picker._poll.isActive()
    picker.hide()
    assert not picker._poll.isActive()


def test_coming_back_to_veim_looks_again(show, computer):
    """Installing Ventoy can leave a drive's letter as it was."""
    picker = show(make_drive("/b", ventoy=False))
    computer.drives = [make_drive("/b")]
    picker._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert computer.listings == 1, "VEIM had not been left"
    picker._on_app_state(Qt.ApplicationState.ApplicationInactive)
    picker._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert picker.cards[0].drive.is_ventoy


def test_a_change_keeps_the_other_cards_the_focus_and_the_place(show, computer, qapp):
    drives = [make_drive(f"/{name}", ventoy=False) for name in "abcdefgh"]
    picker = show(*drives)
    qapp.processEvents()
    kept = {card.drive.path: card for card in picker.cards}
    kept["/f"].btn.setFocus()
    bar = picker.scroll.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    place = bar.value()
    assert place > 0

    # /f reports another free space, which takes a new card.
    changed = make_drive("/f", ventoy=False)
    changed.free_gb = 3.0
    computer.plug(*drives[:5], changed, *drives[6:], make_drive("/z", ventoy=False))
    picker._look_for_change()
    qapp.processEvents()

    now = {card.drive.path: card for card in picker.cards}
    assert paths(picker) == [f"/{name}" for name in "abcdefghz"]
    assert all(now[path] is kept[path] for path in kept if path != "/f")
    assert now["/f"] is not kept["/f"] and now["/f"].drive.free_gb == 3.0
    assert picker.focusWidget() is now["/f"].btn
    assert bar.value() == place


def test_a_drive_that_arrives_takes_the_focus_from_nobody(show, computer):
    drive = make_drive("/b", "STICK")
    last_used(drive)
    picker = show(make_drive("/a"))
    browse = next(b for b in picker.findChildren(QPushButton) if b.text() == "Browse Folder…")
    browse.setFocus()
    computer.plug(make_drive("/a"), drive)
    picker._look_for_change()
    assert picker.focusWidget() is browse

    picker.scroll.setFocus()
    picker.refresh()
    assert picker.focusWidget() is picker.cards[0].btn


def test_a_drive_slow_to_answer_does_not_hold_the_window_up(show, computer, monkeypatch, qtbot):
    monkeypatch.setattr(drive_picker, "LISTING_WAIT", 0.01)
    awake = threading.Event()
    listing = computer.list

    def asleep():
        awake.wait(10)
        return listing()
    monkeypatch.setattr(DriveDetector, "get_drives", staticmethod(asleep))
    picker = show(make_drive("/b"))
    assert picker._empty.title.text() == "Looking for drives…"
    # Asked again meanwhile: once it answers it is looked at once more.
    picker.refresh()
    picker.refresh()
    awake.set()
    qtbot.waitUntil(lambda: computer.listings == 2 and picker._look is None)
    assert paths(picker) == ["/b"]


def test_a_failed_look_at_the_drives_leaves_an_empty_list(show, monkeypatch):
    def broken():
        raise OSError("no")
    monkeypatch.setattr(DriveDetector, "get_drives", staticmethod(broken))
    assert show()._empty.title.text() == "No Ventoy drive found"


def test_the_message_stands_until_another_drive_arrives(show, computer):
    left = make_drive("/k", ventoy=False)
    picker = show(left, make_drive("/a"), message="You can unplug KINGSTON now.")
    assert picker.message.isVisible()
    computer.plug(make_drive("/a"))
    picker._look_for_change()
    assert picker.message.text() == "You can unplug KINGSTON now."
    computer.plug(make_drive("/a"), left)
    picker._look_for_change()
    assert picker.message.text() == ""


# ------------------------------------------------------------ opening a drive

def test_a_card_opens_only_when_let_go_inside_it(show, qtbot, opened, stick):
    definitions.get()
    card = show(make_drive(stick)).cards[0]
    left = Qt.MouseButton.LeftButton
    inside, outside = QPoint(20, 20), QPoint(20, card.height() + 30)

    qtbot.mousePress(card, left, pos=inside)
    qtbot.mouseRelease(card, left, pos=outside)
    assert opened == [], "dragged off before letting go"
    qtbot.mouseRelease(card, left, pos=inside)
    assert opened == [], "never pressed"
    qtbot.mouseClick(card, left, pos=inside)
    assert opened == [stick]


# ----------------------------------------------------------------- the window

def test_opening_a_drive_makes_it_the_last_used_one(qtbot, computer, stick):
    from src.ui.app import VEIMMainWindow
    from src.ui.workspace import Workspace
    window = VEIMMainWindow()
    qtbot.addWidget(window)
    assert isinstance(window.centralWidget(), DrivePickerView)
    assert settings.get("last_drive") is None

    window.show_workspace(stick)
    assert isinstance(window.centralWidget(), Workspace)
    assert is_last_used(DriveDetector.inspect_path(stick))

    window.show_drive_picker("You can unplug KINGSTON now.")
    assert window.centralWidget().message.text() == "You can unplug KINGSTON now."
