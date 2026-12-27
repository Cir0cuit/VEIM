"""Saving what is on a drive as a list, and downloading what a list names."""
import json

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog

from src.core import iso_list
from src.core.definitions import registry
from src.core.iso_list import Listed, NotAList
from src.ui.list_dialog import Choice, ListDialog
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, DEBIAN, asked, installed, open_workspace, run_update, told)

GB = 1024 ** 3


@pytest.fixture
def write(tmp_path_factory):
    folder = tmp_path_factory.mktemp("Documents")

    def it(data, name="VEIM list.json"):
        path = folder / name
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return str(path)
    return it


def edition(key, flavor, **more):
    return {"key": key, "flavor_id": flavor, "name": key.title(), "version": "1", **more}


# -------------------------------------------------------------------- the file

def test_what_is_saved_can_be_read(installed, tmp_path_factory):
    path = str(tmp_path_factory.mktemp("d") / "l.json")
    assert iso_list.save(path, installed.library.inventory_mgr.get_all_items()) == ""
    assert iso_list.read(path) == [
        Listed("arch", "standard", "Arch Linux", "2026.09.01", 1000),
        Listed("debian", "netinst", "Debian Net Install", "13.1.0", 1000)]


def test_an_inventory_does_as_well(installed, tmp_path):
    manager = installed.library.inventory_mgr
    manager.set_excluded("mine.iso", True)
    listed = iso_list.read(manager.inventory_file)
    assert [(i.key, i.name) for i in listed] == [
        ("arch", "Arch Linux"), ("debian", "Debian Net Install")]


@pytest.mark.parametrize("data, said", [
    ("not json", "damaged, or not a list"),
    ("[]", "is not a list saved by VEIM"),
    ('{"a": 1}', "names no distributions"),
    ('{"veim_list": 1, "isos": 5}', "names no distributions"),
    ('{"veim_list": 2, "isos": []}', "saved by a newer VEIM"),
    ("[" * 100_000, "damaged, or not a list"),
])
def test_another_file_is_told_from_a_list(write, data, said):
    with pytest.raises(NotAList, match=said):
        iso_list.read(write(data))


def test_a_list_edited_by_hand(write):
    path = write({"veim_list": 1, "isos": [
        5, {"key": ""}, {"key": "arch", "flavor_id": ["x"], "size_bytes": "big"},
        edition("kali", "live"), edition("kali", "live", version="2")]})
    assert iso_list.read(path) == [Listed("arch", ""), Listed("kali", "live", "Kali", "1")]


def test_a_file_that_cannot_be_one_is_not_read(write, monkeypatch):
    monkeypatch.setattr(iso_list, "MAX_BYTES", 10)
    with pytest.raises(NotAList, match="too large"):
        iso_list.read(write("x" * 11))
    with pytest.raises(NotAList, match="Could not read"):
        iso_list.read("nowhere/at/all.json")


# --------------------------------------------------------------------- saving

def menu_action(lib, text):
    # The menu goes with its last mention, and its actions with it.
    menu = lib._page_menu()
    return menu, next(a for a in menu.actions() if a.text() == text)


def test_save_list(installed, tmp_path_factory, monkeypatch, told):
    lib = installed.library
    path = str(tmp_path_factory.mktemp("d") / "mine.json")
    monkeypatch.setattr(type(lib), "_ask_save_path", lambda self: path)
    _menu, action = menu_action(lib, "Save List…")
    action.trigger()
    assert lib.subtitle.text() == f"List of 2 distributions saved as {path}"
    assert len(iso_list.read(path)) == 2 and told == []


def test_the_drives_own_inventory_is_not_written_over(installed, monkeypatch, told):
    lib = installed.library
    before = open(lib.inventory_mgr.inventory_file, encoding="utf-8").read()
    monkeypatch.setattr(type(lib), "_ask_save_path", lambda self: lib.inventory_mgr.inventory_file)
    lib._save_list()
    assert "Choose another" in told[0][1]
    assert open(lib.inventory_mgr.inventory_file, encoding="utf-8").read() == before


@pytest.mark.parametrize("replace", [False, True])
def test_a_name_that_got_its_ending_from_veim_is_asked_about(installed, asked, monkeypatch,
                                                            tmp_path_factory, replace):
    folder = tmp_path_factory.mktemp("documents")
    (folder / "backup.json").write_text("mine")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(folder / "backup"), ""))
    asked.answer = replace
    installed.library._save_list()
    assert len(asked) == 1 and "Replace backup.json?" in asked[0]
    assert ((folder / "backup.json").read_text() == "mine") is not replace


@pytest.mark.parametrize("name", ["backup", "backup.json"])
def test_no_second_question_about_a_name(installed, asked, monkeypatch, tmp_path_factory, name):
    folder = tmp_path_factory.mktemp("documents")
    if name.endswith(".json"):
        (folder / name).write_text("mine")      # the system's dialog has asked
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(folder / name), ""))
    installed.library._save_list()
    assert asked == [] and "veim_list" in (folder / "backup.json").read_text()


def test_an_empty_drive_has_no_list_to_save(open_workspace):
    lib = open_workspace().library
    assert not menu_action(lib, "Save List…")[1].isEnabled()
    assert menu_action(lib, "Install from List…")[1].isEnabled()


# ------------------------------------------------------------------ installing

@pytest.fixture
def chosen_from(monkeypatch):
    """Install from List with the dialog replaced; what it was offered."""
    def it(lib, path, pick=lambda choices: [c.listed for c in choices if not c.here]):
        offered = {}

        def ask(self, choices, missing):
            offered.update(choices=choices, missing=missing)
            return pick(choices)
        monkeypatch.setattr(type(lib), "_ask_which", ask)
        monkeypatch.setattr(type(lib), "_ask_list_path", lambda self: path)
        lib._install_from_list()
        return offered
    return it


def test_what_is_there_and_what_is_gone_is_not_downloaded(installed, write, chosen_from, told):
    lib = installed.library
    offered = chosen_from(lib, write({"veim_list": 1, "isos": [
        edition("arch", "standard"), edition("kali", "installer"), edition("void", "base"),
        edition("hannah", "montana"), edition("fedora", "no-such-spin")]}))
    assert {c.listed.key: c.here for c in offered["choices"]} == {
        "arch": "On this drive already", "kali": "", "void": ""}
    assert offered["choices"][-1].listed.key == "arch"
    assert offered["missing"] == ["Fedora", "Hannah"]
    assert set(lib.active_tasks) == {"kali::installer", "void::base"} and told == []
    # They may have to wait for hours, and nobody is there to be asked.
    assert set(lib.download_cards) == {"kali::installer", "void::base"}


def test_a_copy_nobody_manages_and_one_on_its_way(installed, write, chosen_from, tmp_path):
    lib = installed.library
    (tmp_path / "Fedora-Workstation-Live-44-1.7.x86_64.iso").write_bytes(b"x")
    lib.refresh_installed_list()
    run_update(installed)
    offered = chosen_from(lib, write({"veim_list": 1, "isos": [
        edition("arch", "standard"), edition("fedora", "workstation")]}))
    assert {c.listed.key: c.here for c in offered["choices"]} == {
        "arch": "On its way already", "fedora": "On this drive already, not managed by VEIM"}
    assert list(lib.active_tasks) == [ARCH]


def test_what_was_started_while_the_list_was_open_is_not_started_twice(
        installed, write, chosen_from):
    lib = installed.library

    def pick(choices):
        lib._on_catalog_install_request(registry().get_recipe("void"), "base")
        return [c.listed for c in choices]
    chosen_from(lib, write({"veim_list": 1, "isos": [
        edition("void", "base"), edition("arch", "standard")]}), pick)
    assert list(lib.active_tasks) == ["void::base"] and lib.queue.total == 1


def test_a_file_that_is_no_list_is_said(installed, write, chosen_from, told):
    assert chosen_from(installed.library, write("{}")) == {}
    assert "names no distributions" in told[0][1]
    assert chosen_from(installed.library,
                       write({"veim_list": 1, "isos": [edition("hannah", "x")]})) == {}
    assert "has none of the distributions" in told[1][1]


# ------------------------------------------------------------------ the dialog

def dialog(free=100 * GB, missing=()):
    return ListDialog([
        Choice(Listed("arch", "standard", "", "1", 2 * GB), "Arch Linux"),
        Choice(Listed("kali", "live", "", "2", 3 * GB), "Kali"),
        Choice(Listed("debian", "netinst"), "Debian", "On this drive already"),
    ], list(missing), lambda: free)


def test_all_but_those_already_here_are_ticked(qapp):
    box = dialog(missing=["Old"])
    assert [row.box.isChecked() for row in box.rows] == [True, True, False]
    assert not box.rows[2].box.isEnabled()
    assert box.btn_download.text() == "Download 2" and box.btn_download.isDefault()
    assert "1 is no longer in the catalog: Old." == box.lbl_missing.text()
    assert box.lbl_total.text() == "2 selected  ·  about 5.00 GB  ·  100.00 GB free"


def test_a_click_on_the_row_and_the_keys(qapp):
    box = dialog()
    box.show()
    QTest.mouseClick(box.rows[0], Qt.MouseButton.LeftButton, pos=QPoint(200, 20))
    QTest.mouseClick(box.rows[2], Qt.MouseButton.LeftButton, pos=QPoint(200, 20))
    assert [i.key for i in box.chosen()] == ["kali"]
    QTest.keyClick(box.rows[1].box, Qt.Key.Key_Space)
    assert box.chosen() == [] and not box.btn_download.isEnabled()
    box.btn_all.click()
    assert box.btn_download.text() == "Download 2" and box.btn_all.text() == "Select None"
    box.btn_all.click()
    assert box.chosen() == []
    box.close()


def test_it_warns_when_they_will_not_fit(qapp):
    box = dialog(free=4 * GB)
    assert "probably not enough" in box.lbl_total.text()
    assert box.lbl_total.objectName() == "errorText"
    box.rows[1].box.setChecked(False)
    assert "probably" not in box.lbl_total.text() and box.lbl_total.objectName() == "rowMeta"
