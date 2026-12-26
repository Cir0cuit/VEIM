"""Choosing a drive: what is listed, and what happens before one is opened."""
import os

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt

from src.core import definitions
from src.core.drive import DriveDetector, DriveInfo
from src.ui import drive_picker
from src.ui.drive_picker import DrivePickerView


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
    return computer


@pytest.fixture
def opened():
    return []


@pytest.fixture
def show(qtbot, computer, opened):
    def _show(*drives):
        computer.drives = list(drives)
        picker = DrivePickerView(opened.append)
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


def test_a_long_path_leaves_the_select_button_on_the_card(show, qapp):
    from src.core.branding import load_fonts
    load_fonts()
    name = "A very descriptive name for a bootable stick " * 4
    picker = show(make_drive(f"/run/media/someone/{name}", name),
                  make_drive("E:\\", name, warning="Mounted read-only."))
    qapp.processEvents()
    for card in picker.findChildren(drive_picker.DriveCard):
        assert card.width() <= picker.scroll.viewport().width()
        assert card.rect().contains(card.btn.geometry())
    assert picker.findChildren(drive_picker.DriveCard)[0].title.toolTip() == picker.findChildren(drive_picker.DriveCard)[0].drive.path


def test_a_label_the_path_already_ends_in_is_not_repeated():
    assert drive_picker._label_beside(make_drive("/media/me/STICK", "STICK")) == ""
    assert drive_picker._label_beside(make_drive("E:\\", "E:\\")) == ""
    assert drive_picker._label_beside(make_drive("E:\\", "STICK")) == "STICK"


def test_the_buttons_say_which_drive_they_open(show):
    picker = show(make_drive("E:\\", "STICK"))
    assert picker.findChildren(drive_picker.DriveCard)[0].btn.accessibleName() == "Select E: STICK"


def test_a_card_opens_only_when_let_go_inside_it(show, qtbot, opened, stick):
    definitions.get()
    picker = show(make_drive(stick))
    card = picker.findChildren(drive_picker.DriveCard)[0]
    left = Qt.MouseButton.LeftButton
    inside, outside = QPoint(20, 20), QPoint(20, card.height() + 30)

    qtbot.mousePress(card, left, pos=inside)
    qtbot.mouseRelease(card, left, pos=outside)
    assert opened == [], "dragged off before letting go"
    qtbot.mouseRelease(card, left, pos=inside)
    assert opened == [], "never pressed"
    qtbot.mouseClick(card, left, pos=inside)
    assert opened == [stick]
