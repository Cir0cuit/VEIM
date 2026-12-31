"""Choosing a drive: what is listed, and what happens before one is opened."""
import os
import threading

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QPushButton

from src.core import definitions, inventory, settings
from src.core.drive import DriveDetector, DriveInfo
from src.ui import drive_picker
from src.ui.drive_picker import DrivePickerView, is_last_used, remember_drive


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
    monkeypatch.setattr(drive_picker, "NEXT_LISTING_WAIT", 10)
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
def answers(monkeypatch):
    """The questions asked. Each is answered with the button named in
    answers.say, or as Return would when that is empty."""
    class Answers(list):
        say = ""

    asked = Answers()

    def _exec(box):
        asked.append(box)
        button = next((b for b in box.buttons() if b.text() == asked.say), box.defaultButton())
        monkeypatch.setattr(box, "clickedButton", lambda: button, raising=False)
    monkeypatch.setattr(QMessageBox, "exec", _exec)
    return asked


@pytest.fixture
def stick(tmp_path):
    """A folder that is there to be opened, as path and label."""
    folder = tmp_path / "KINGSTON"
    folder.mkdir()
    return str(folder)


@pytest.fixture
def as_drive(monkeypatch):
    """Have a folder answer as the root of this drive."""
    def _as_drive(drive):
        monkeypatch.setattr(os.path, "ismount", lambda p: str(p) == drive.path)
        monkeypatch.setattr(DriveDetector, "inspect_path", staticmethod(
            lambda p: drive if str(p) == drive.path else None))
        return drive
    return _as_drive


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


def test_the_log_is_in_reach_before_any_drive_is_open(show, folders_shown):
    from src.ui.options_menu import OptionsButton
    [options] = show().findChildren(OptionsButton)
    next(a for a in options.menu().actions() if a.text() == "Open Log Folder").trigger()
    assert len(folders_shown) == 1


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


def test_tab_goes_down_the_list_whenever_the_drives_came(show, computer, qapp):
    picker = show()
    computer.plug(make_drive("/b"))
    picker._look_for_change()
    computer.plug(make_drive("/a", ventoy=False), make_drive("/b"), make_drive("/c"))
    picker._look_for_change()
    qapp.processEvents()
    picker.scroll.setFocus()
    order = []
    for _ in range(4):
        QTest.keyClick(picker.focusWidget(), Qt.Key.Key_Tab)
        order.append(picker.focusWidget())
    assert order[:3] == [card.btn for card in picker.cards] and order[3].text() == "Refresh"


def test_only_the_first_look_is_waited_for(show, computer, monkeypatch, qtbot):
    picker = show(make_drive("/a"))
    monkeypatch.setattr(drive_picker, "NEXT_LISTING_WAIT", 0.0)
    computer.drives = [make_drive("/a"), make_drive("/b")]
    awake, listing = threading.Event(), computer.list
    monkeypatch.setattr(DriveDetector, "get_drives", staticmethod(
        lambda: awake.wait(10) and listing()))
    picker.refresh()
    assert [c.drive.path for c in picker.cards] == ["/a"], "they stay meanwhile"
    awake.set()
    qtbot.waitUntil(lambda: len(picker.cards) == 2)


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


@pytest.mark.parametrize("listed", [True, False])
def test_a_drive_that_does_not_answer_is_said_to(show, computer, monkeypatch, qtbot, listed):
    monkeypatch.setattr(drive_picker, "OVERDUE_MS", 20)
    awake = threading.Event()
    listing = computer.list

    def dead():
        awake.wait(10)
        return listing()
    if listed:
        picker = show(make_drive("/b"))
        assert picker.overdue.text() == ""
    monkeypatch.setattr(drive_picker, "LISTING_WAIT", 0.01)
    monkeypatch.setattr(drive_picker, "NEXT_LISTING_WAIT", 0.0)
    monkeypatch.setattr(DriveDetector, "get_drives", staticmethod(dead))
    if listed:
        picker.refresh()
    else:
        picker = show(make_drive("/b"))
    qtbot.waitUntil(lambda: "not answering" in picker.overdue.text())
    awake.set()
    qtbot.waitUntil(lambda: picker._look is None)
    assert picker.overdue.text() == "" and paths(picker) == ["/b"]
    qtbot.wait(40)
    assert picker.overdue.text() == ""


def fits(picker):
    """Whether the list is as high as what is in it."""
    host = picker.list_host
    wanted = (host.heightForWidth(picker.scroll.width()) if host.hasHeightForWidth()
              else host.sizeHint().height())
    return picker.scroll.height() == wanted


@pytest.mark.parametrize("before, after", [(1, 2), (1, 3), (3, 1), (1, 0), (0, 1)])
def test_the_list_is_as_high_as_the_drives_in_it(show, computer, qtbot, before, after):
    """A drive that comes later is of no use below the edge of the list."""
    from src.core.branding import load_fonts
    load_fonts()
    drives = [make_drive("/a", ventoy=False), make_drive("/b"),
              make_drive("/c", warning="Mounted read-only.")]
    picker = show(*drives[:before])
    qtbot.waitUntil(lambda: fits(picker))
    computer.plug(*drives[:after])
    picker._look_for_change()
    qtbot.waitUntil(lambda: fits(picker) and all(
        card.visibleRegion().boundingRect() == card.rect() for card in picker.cards))


def test_one_drive_in_small_text_leaves_no_gap(show, qapp, qtbot):
    """The list was no lower than a scroll bar can be."""
    before = qapp.font()
    small = QFont(before)
    small.setPixelSize(3)
    qapp.setFont(small)
    try:
        picker = show(make_drive("/a", ventoy=False))
        qtbot.waitUntil(lambda: bool(picker.cards) and fits(picker))
    finally:
        qapp.setFont(before)


def test_the_list_makes_room_for_drives_slow_to_answer(show, computer, monkeypatch, qtbot):
    monkeypatch.setattr(drive_picker, "LISTING_WAIT", 0.01)
    awake = threading.Event()
    listing = computer.list
    monkeypatch.setattr(DriveDetector, "get_drives",
                        staticmethod(lambda: awake.wait(10) and listing()))
    picker = show(*[make_drive(f"/{name}") for name in "abc"])
    qtbot.waitUntil(lambda: fits(picker))
    awake.set()
    qtbot.waitUntil(lambda: len(picker.cards) == 3 and fits(picker))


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


def test_a_drive_without_ventoy_asks_with_cancel_as_the_default(show, opened, answers, stick,
                                                                as_drive):
    definitions.get()
    drive = as_drive(make_drive(stick, "STICK", ventoy=False))
    card = show(drive).cards[0]
    card.btn.click()
    assert len(answers) == 1 and opened == []
    assert answers[0].defaultButton() is answers[0].button(QMessageBox.StandardButton.Cancel)
    assert "Ventoy is not installed on" in answers[0].text()

    answers.say = "Open Anyway"
    card.btn.click()
    assert opened == [stick]

    # Answered, so not asked again.
    card.btn.click()
    assert len(answers) == 2 and opened == [stick, stick]


def test_a_drive_that_lost_its_ventoy_is_asked_about(show, opened, answers, stick, as_drive):
    """It has been opened before, but the question has not been put."""
    definitions.get()
    remember_drive(as_drive(make_drive(stick, "STICK")).path)
    drive = as_drive(make_drive(stick, "STICK", ventoy=False))
    assert is_last_used(drive)
    show(drive).cards[0].btn.click()
    assert len(answers) == 1 and opened == []


def test_a_drive_without_a_name_is_asked_about_each_time(show, opened, answers, stick, as_drive):
    """Windows gives its letter as its label, and the next one has the same."""
    definitions.get()
    card = show(as_drive(make_drive(stick, stick, ventoy=False))).cards[0]
    answers.say = "Open Anyway"
    card.btn.click()
    card.btn.click()
    assert len(answers) == 2 and opened == [stick, stick]


@pytest.mark.parametrize("is_system", [True, False])
def test_nobody_is_told_to_install_ventoy_on_the_system_disk(show, answers, stick, as_drive,
                                                             is_system):
    as_drive(make_drive(stick, "Windows", ventoy=False, is_system=is_system))
    show()._open(stick)
    assert ("Install Ventoy" in answers[0].informativeText()) is not is_system


@pytest.mark.parametrize("ventoy", [True, None])
def test_only_a_drive_proven_to_have_no_ventoy_asks(show, opened, answers, stick, as_drive, ventoy):
    definitions.get()
    show(as_drive(make_drive(stick, ventoy=ventoy))).cards[0].btn.click()
    assert answers == [] and opened == [stick]


def test_a_drive_that_is_gone_is_not_opened(show, opened, computer, stick):
    picker = show(make_drive(stick))
    os.rmdir(stick)
    computer.drives = []
    picker.cards[0].btn.click()
    assert opened == []
    assert picker.message.text().endswith("is no longer connected.")
    assert picker.cards == []


def test_a_drive_pulled_during_the_question_is_not_opened(show, opened, computer, stick,
                                                          as_drive, monkeypatch):
    definitions.get()
    picker = show(as_drive(make_drive(stick, "STICK", ventoy=False)))

    def pulled(box):
        os.rmdir(stick)
        computer.drives = []
        anyway = next(b for b in box.buttons() if b.text() == "Open Anyway")
        monkeypatch.setattr(box, "clickedButton", lambda: anyway, raising=False)
    monkeypatch.setattr(QMessageBox, "exec", pulled)
    picker.cards[0].btn.click()
    assert opened == [] and picker.cards == []
    assert picker.message.text().endswith("is no longer connected.")


@pytest.mark.parametrize("left", [
    pytest.param({"device": 1, "is_mount": False}, id="its mount point stays behind"),
    pytest.param({"device": 2, "is_mount": True}, id="another drive has its letter"),
])
def test_what_is_at_the_path_of_a_drive_that_left_is_not_opened(show, opened, stick, monkeypatch,
                                                                left):
    definitions.get()
    there = {"device": 1, "is_mount": True}
    monkeypatch.setattr(inventory, "_volume_at", lambda path: inventory._Volume(
        size=there["device"], uuid="", **there))
    picker = show(make_drive(stick))
    there = left
    picker.cards[0].btn.click()
    assert opened == []
    assert picker.message.text().endswith("is no longer connected.")


@pytest.fixture
def browse(monkeypatch):
    def _browse(picker, folder):
        monkeypatch.setattr(drive_picker.QFileDialog, "getExistingDirectory",
                            lambda *a, **kw: str(folder).replace("\\", "/") if folder else "")
        picker._browse()
    return _browse


def test_a_drive_that_took_the_letter_of_a_listed_one_can_be_browsed_to(show, opened, browse,
                                                                        stick, monkeypatch):
    """The list can be behind for long, when another drive keeps it waiting."""
    definitions.get()
    device = 1
    monkeypatch.setattr(inventory, "_volume_at", lambda path: inventory._Volume(
        device, size=device, uuid="", is_mount=True))
    picker = show(make_drive(stick))
    device = 2
    browse(picker, stick)
    assert opened == [stick]


def test_browsing_to_managed_isos_opens_the_folder_holding_it(show, opened, browse, stick):
    definitions.get()
    managed = os.path.join(stick, "Managed_ISOs")
    os.mkdir(managed)
    picker = show()
    browse(picker, "")
    assert opened == []
    browse(picker, managed)
    assert opened == [stick]


@pytest.mark.parametrize("say, expected", [("", "drive"), ("Open Folder", "folder"),
                                           ("Cancel", None)])
def test_browsing_into_a_ventoy_drive_offers_the_drive(show, opened, browse, answers, stick,
                                                       monkeypatch, say, expected):
    definitions.get()
    folder = os.path.join(stick, "linux")
    os.mkdir(folder)
    monkeypatch.setattr(DriveDetector, "enclosing_library", staticmethod(
        lambda p: stick if p == folder else ""))
    answers.say = say
    if say == "Cancel":
        # Whatever the platform calls the button.
        monkeypatch.setattr(QMessageBox, "exec", lambda box: monkeypatch.setattr(
            box, "clickedButton", lambda: box.button(QMessageBox.StandardButton.Cancel),
            raising=False))
    browse(show(), folder)
    if answers:
        # A path would be cut off on it, and lose an "&".
        assert answers[0].defaultButton().text() == "Open Drive"
    assert opened == {"drive": [stick], "folder": [folder], None: []}[expected]


# --------------------------------------------- while the definitions still load

class Loading:
    """Definitions that arrive when the test says so."""

    def __init__(self, monkeypatch):
        self.go = threading.Event()
        self.problem = ""
        self.have = None
        self.retries = 0
        monkeypatch.setattr(definitions, "loaded", lambda: self.have)
        monkeypatch.setattr(definitions, "checking", lambda: False)
        monkeypatch.setattr(definitions, "get", self.get)
        monkeypatch.setattr(definitions, "retry", self.retry)

    def get(self):
        assert threading.current_thread() is not threading.main_thread()
        self.go.wait(10)
        if self.problem:
            raise RuntimeError(self.problem)
        self.have = object()

    def retry(self):
        self.retries += 1
        self.problem = ""


@pytest.fixture
def loading(monkeypatch):
    loading = Loading(monkeypatch)
    yield loading
    loading.go.set()


def test_the_card_says_opening_while_definitions_load(show, opened, loading, stick, qtbot,
                                                      tmp_path):
    other = str(tmp_path)
    picker = show(make_drive(stick), make_drive(other))
    first, second = picker.cards
    first.btn.click()
    first.btn.click()
    assert first.btn.text() == "Opening…" and opened == []

    # Another choice takes its place.
    second.btn.click()
    assert (first.btn.text(), second.btn.text()) == ("Select", "Opening…")
    # A list brought up to date meanwhile still says so.
    picker._show([make_drive(other, "NEW")], [False])
    assert picker.cards[0].btn.text() == "Opening…"

    loading.go.set()
    qtbot.waitUntil(lambda: opened == [other])
    assert picker.cards[0].btn.text() == "Select"


def test_a_folder_without_a_card_says_opening_as_well(show, loading, stick):
    picker = show()
    picker._open(stick)
    assert picker.message.text() == f"Opening {stick}…"


def test_no_definitions_gives_the_reason_and_another_try(show, opened, loading, stick, qtbot):
    loading.problem = "No usable definitions; reinstall VEIM"
    loading.go.set()
    picker = show(make_drive(stick))
    picker.cards[0].btn.click()
    qtbot.waitUntil(lambda: picker.message.text() == loading.problem)
    assert opened == [] and picker.cards[0].btn.text() == "Select"
    # It still holds when a drive is plugged in.
    picker._show([make_drive(stick), make_drive("/b")], [False, False])
    assert picker.message.text() == loading.problem

    picker.message.btn.click()
    assert loading.retries == 1
    qtbot.waitUntil(lambda: opened == [stick])


def test_a_drive_pulled_while_definitions_load_is_not_opened(show, opened, loading, stick, qtbot):
    picker = show(make_drive(stick))
    picker.cards[0].btn.click()
    os.rmdir(stick)
    loading.go.set()
    qtbot.waitUntil(lambda: picker.message.text().endswith("is no longer connected."))
    assert opened == []


@pytest.mark.parametrize("chosen", [True, False])
def test_browsing_takes_back_a_choice_still_loading(show, opened, loading, stick, qtbot,
                                                    monkeypatch, tmp_path, chosen):
    """It would otherwise open under the dialog, and take the picker away."""
    other = str(tmp_path)
    picker = show(make_drive(stick))
    picker.cards[0].btn.click()

    def dialog(*args):
        assert picker.cards[0].btn.text() == "Select"
        loading.go.set()
        qtbot.waitUntil(lambda: not picker._loading)
        assert opened == []
        return other if chosen else ""
    monkeypatch.setattr(drive_picker.QFileDialog, "getExistingDirectory", dialog)
    picker._browse()
    assert opened == ([other] if chosen else [])


def test_browsing_leaves_no_word_of_the_folder_it_takes_back(show, loading, stick, browse):
    picker = show()
    picker._open(stick)
    browse(picker, "")
    assert picker.message.text() == ""


def test_a_check_still_running_is_waited_for(monkeypatch):
    """get() gives up on it after three seconds, a slow link needs longer."""
    states = iter([True, True, False])
    asked = []

    def get():
        asked.append(1)
        raise RuntimeError("none yet")
    monkeypatch.setattr(definitions, "checking", lambda: next(states))
    monkeypatch.setattr(definitions, "get", get)
    assert drive_picker._load_definitions() == "none yet"
    assert len(asked) == 3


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
