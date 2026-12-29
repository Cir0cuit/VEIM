"""What the library page says about the drive as a whole."""
import json
import os
from dataclasses import replace

import pytest

pytest.importorskip("PySide6")

from src.core import definitions
from src.core.drive import DriveDetector
from src.core.definitions import registry
from src.core.inventory import InventoryManager
from src.ui.notices import NoticeBoard
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, ARCH_NAME, DEBIAN, asked, installed, land, new_task, open_workspace,
    run_update, told)


def _ventoy_json(tmp_path, **settings):
    (tmp_path / "ventoy").mkdir(exist_ok=True)
    (tmp_path / "ventoy" / "ventoy.json").write_text(json.dumps(settings), encoding="utf-8")


def _image_list(tmp_path):
    return json.loads((tmp_path / "ventoy" / "ventoy.json").read_text("utf-8"))["image_list"]


# ------------------------------------------------------------ the board

def test_the_board_takes_no_room_when_there_is_nothing_to_say(qapp):
    board = NoticeBoard()
    assert board.isHidden()
    board.show_notice("app", "Later.")
    board.show_notice("inventory", "First.", "Do It", lambda: None, dismissable=False)
    assert not board.isHidden()
    order = [board._layout.itemAt(i).widget().label.text() for i in range(2)]
    assert order == ["First.", "Later."]
    assert board.notice("inventory").btn_dismiss.isHidden()
    board.show_notice("app", "")
    board.show_notice("inventory", "")
    assert board.isHidden()


def test_a_sentence_that_was_dismissed_is_not_said_again(qapp):
    board = NoticeBoard()
    board.show_notice("problem", "Disk full.")
    board.notice("problem").btn_dismiss.click()
    board.show_notice("problem", "Disk full.")
    assert board.text("problem") == "" and board.isHidden()
    board.show_notice("problem", "Write-protected.")
    assert board.text("problem") == "Write-protected."


# ----------------------------------------------------- what could not be done

def test_what_a_write_could_not_do_is_said_until_it_works(installed, monkeypatch):
    from src.core import inventory
    lib = installed.library
    real = inventory.write_whole

    def refuse(path, data):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(inventory, "write_whole", refuse)
    _, task = run_update(installed)
    land(installed, ARCH, task)
    assert "Could not write veim_inventory.json" in lib.notices.text("problem")

    monkeypatch.setattr(inventory, "write_whole", real)
    lib.tidy_managed()
    assert lib.notices.text("problem") == ""


def test_a_file_that_cannot_be_deleted_is_named(installed, monkeypatch, told, tmp_path):
    lib = installed.library
    monkeypatch.setattr(lib, "_ask_removal", lambda item: "delete")
    monkeypatch.setattr(os, "remove",
                        lambda path: (_ for _ in ()).throw(PermissionError(13, "in use")))
    for _ in range(2):
        lib.cards[ARCH].btn_remove.click()
    assert [title for title, _ in told] == ["Could not delete"] * 2, "asked twice, told twice"
    assert ARCH_ISO in told[0][1] and ARCH in lib.cards


def test_an_iso_that_cannot_be_let_go_of_says_why(installed, monkeypatch, told):
    from src.core import inventory
    lib = installed.library

    def refuse(path, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(inventory, "write_whole", refuse)
    monkeypatch.setattr(lib, "_ask_removal", lambda item: "release")
    lib.cards[ARCH].btn_remove.click()
    assert told[0][0] == "Could not stop managing it" and "veim_inventory.json" in told[0][1]
    assert ARCH in lib.cards


def test_a_menu_name_that_cannot_be_written_is_said(installed, monkeypatch, told, tmp_path):
    lib = installed.library
    (tmp_path / "mine.iso").write_bytes(b"iso")
    lib.refresh_installed_list()
    monkeypatch.setattr(lib, "_ask_name", lambda current: "Mine")
    monkeypatch.setattr(lib.inventory_mgr, "set_image_alias", lambda image, name: "Read-only.")
    lib.unmanaged_rows["/mine.iso"].btn_rename.click()
    assert told == [("Could not change the menu name", "Read-only.")]


def test_a_new_catalog_name_is_written_once(installed, monkeypatch):
    """By a call that reads the drive first, not by saving what this window
    read an hour ago."""
    lib = installed.library
    calls = []
    real = InventoryManager.set_display_names
    monkeypatch.setattr(InventoryManager, "set_display_names",
                        lambda self, names: calls.append(names) or real(self, names))
    lib.inventory_mgr.items[ARCH].display_name = "Arch Linux (Monthly Snapshot)"
    lib._refresh_rows()
    lib._refresh_rows()
    assert calls == [{ARCH: ARCH_NAME}]


# ------------------------------------------------- a list that is damaged

@pytest.fixture
def damaged(installed, open_workspace, tmp_path):
    installed.library.shutdown()
    (tmp_path / "Managed_ISOs" / "veim_inventory.json").write_text("{not json", encoding="utf-8")
    old = 1_700_000_000
    for name in os.listdir(tmp_path / "Managed_ISOs"):
        os.utime(tmp_path / "Managed_ISOs" / name, (old, old))
    return open_workspace()


def test_a_damaged_list_is_said_and_nothing_is_changed(damaged, tmp_path):
    lib = damaged.library
    assert "could not be read" in lib.notices.text("inventory")
    assert lib.notices.text("problem") == "", "said twice"
    assert "could not be read" in lib.subtitle.text()
    assert lib.btn_adopt.isHidden() and lib.copies_on_drive("arch") == {}
    row = lib.unmanaged_rows[f"/Managed_ISOs/{ARCH_ISO}"]
    assert row.btn_adopt.isHidden() and row.btn_delete.isHidden() and row.btn_rename.isHidden()
    assert lib.lbl_unmanaged.label.text() == "On this drive", "who knows whose they are"


def test_nothing_is_downloaded_that_could_not_be_recorded(damaged):
    row = damaged.catalog.rows["arch"]
    row._on_button()
    assert damaged.library.active_tasks == {}
    assert "could not be read" in row.note.text()
    assert row.note.objectName() == "errorText"


def test_a_list_that_got_damaged_meanwhile_stops_the_update_at_once(installed, tmp_path):
    """Regression: found only once the whole ISO had been downloaded."""
    lib = installed.library
    (tmp_path / "Managed_ISOs" / "veim_inventory.json").write_text("{broken", encoding="utf-8")
    card = lib.cards[ARCH]
    card.set_status_result("2026.10.01", "")
    card.btn_update.click()
    assert lib.active_tasks == {} and not card.is_downloading
    assert "could not be read" in lib.notices.text("inventory")


def test_a_list_that_is_damaged_when_the_download_lands_has_a_way_out(installed, asked, tmp_path):
    lib = installed.library
    card, task = run_update(installed)
    (tmp_path / "Managed_ISOs" / "veim_inventory.json").write_text("{broken", encoding="utf-8")
    land(installed, ARCH, task)
    assert card.item.version == "2026.10.01" and not card.error
    assert "could not be read" in lib.notices.text("inventory")
    asked.answer = True
    lib.notices.notice("inventory").btn_action.click()
    assert lib.notices.text("inventory") == "" and not lib.inventory_mgr.unrecorded
    assert InventoryManager(str(tmp_path)).items[ARCH].filename == os.path.basename(task.dest_path)


def test_a_new_list_is_started_only_when_told_what_is_lost(damaged, asked, tmp_path):
    lib = damaged.library
    start = lib.notices.notice("inventory").btn_action
    start.click()
    assert "which to keep at their version" in asked[0]
    assert (tmp_path / "Managed_ISOs" / "veim_inventory.json").read_text() == "{not json"

    asked.answer = True
    start.click()
    assert lib.notices.text("inventory") == ""
    assert (tmp_path / "veim_inventory.damaged.json").exists()
    assert set(lib.cards) == {ARCH, DEBIAN}, "adopted again"


def test_a_list_that_can_be_read_again_costs_nothing(damaged, asked, tmp_path):
    lib = damaged.library
    (tmp_path / "Managed_ISOs" / "veim_inventory.json").write_text(
        '{"_excluded": ["mine.iso"]}', encoding="utf-8")
    lib.notices.notice("inventory").btn_action.click()
    assert asked == []
    assert lib.notices.text("inventory") == "" and lib.inventory_mgr.excluded == {"mine.iso"}


# ------------------------------------------------------ Ventoy, and VEIM

def test_a_drive_proven_to_have_no_ventoy_is_said(open_workspace, monkeypatch):
    real = DriveDetector.inspect_path
    proven = {"ventoy": None}
    monkeypatch.setattr(DriveDetector, "inspect_path", staticmethod(
        lambda path: replace(real(path), ventoy=proven["ventoy"])))
    ws = open_workspace()
    assert ws.library.notices.text("ventoy") == "", "a guess is no proof"
    proven["ventoy"] = False
    ws.refresh_drive()
    assert "no Ventoy on this drive" in ws.library.notices.text("ventoy")
    ws.library.notices.notice("ventoy").btn_dismiss.click()
    ws.library.refresh_installed_list()
    assert ws.library.notices.text("ventoy") == ""


def test_newer_recipes_that_need_a_newer_veim(installed, monkeypatch):
    lib = installed.library
    assert lib.notices.text("app") == ""
    monkeypatch.setattr(definitions, "needs_app", lambda: "9.1.0")
    lib._ask_app_later.timeout.emit()       # the check has ended meanwhile
    assert "VEIM 9.1.0" in lib.notices.text("app")


def test_settings_that_hide_managed_isos(installed, tmp_path):
    _ventoy_json(tmp_path, control=[{"VTOY_DEFAULT_SEARCH_ROOT": "/ISOs"}])
    lib = installed.library
    lib.refresh_installed_list()
    assert lib.notices.text("menu").startswith("ventoy.json tells Ventoy to look only in /ISOs.")
    assert "Not in the boot menu" not in lib.cards[ARCH].meta.text(), "said once, not per row"


# -------------------------------------------------------- the image_list

def test_images_the_users_list_leaves_out_say_so(installed, tmp_path):
    (tmp_path / "mine.iso").write_bytes(b"iso")
    (tmp_path / "listed.iso").write_bytes(b"iso")
    _ventoy_json(tmp_path, image_list=[f"/Managed_ISOs/{ARCH_ISO}", "/listed.iso"])
    lib = installed.library
    lib.refresh_installed_list()
    hidden = "Not in the boot menu"
    assert hidden not in lib.cards[ARCH].meta.text() and hidden in lib.cards[DEBIAN].meta.text()
    assert "image_list" in lib.cards[DEBIAN].meta.toolTip()
    assert hidden in lib.unmanaged_rows["/mine.iso"].meta.fullText()
    assert hidden not in lib.unmanaged_rows["/listed.iso"].meta.fullText()


def _fetch(ws, key, flavor, filename):
    lib = ws.library
    lib._on_catalog_install_request(registry().get_recipe(key), flavor)
    ck = f"{key}::{flavor}"
    task = new_task(ws, filename, "1", key, flavor, key)
    lib._on_ready_slot(ck, lib._download_tokens[ck], task)
    return ck, task


@pytest.mark.parametrize("answer", [True, False])
def test_the_first_new_download_asks_whether_to_list_it(installed, asked, tmp_path, answer):
    _ventoy_json(tmp_path, image_list=["/listed.iso"])
    installed.library.refresh_installed_list()
    asked.answer = answer
    land(installed, *_fetch(installed, "tails", "standard", "tails.iso"))
    land(installed, *_fetch(installed, "ubuntu", "desktop", "ubuntu.iso"))
    assert len(asked) == 1 and "[Leave It Out]" in asked[0]
    listed = ["/Managed_ISOs/tails.iso", "/Managed_ISOs/ubuntu.iso"] if answer else []
    assert _image_list(tmp_path) == ["/listed.iso"] + listed


def test_a_download_that_lands_before_the_answer_is_listed_too(installed, monkeypatch, tmp_path):
    _ventoy_json(tmp_path, image_list=["/listed.iso"])
    lib = installed.library
    lib.refresh_installed_list()
    started = []

    def answer():
        assert lib.active_tasks["tails::standard"] is not None, "it waited for the answer"
        started.append(lib.active_tasks["tails::standard"])
        land(installed, "tails::standard", started[0])
        return True
    monkeypatch.setattr(lib, "_ask_list", answer)
    _fetch(installed, "tails", "standard", "tails.iso")
    assert _image_list(tmp_path) == ["/listed.iso", "/Managed_ISOs/tails.iso"]
    assert "Not in the boot menu" not in lib.cards["tails::standard"].meta.text()


def test_an_update_asks_nothing_about_the_list(installed, asked, tmp_path):
    _ventoy_json(tmp_path, image_list=[f"/Managed_ISOs/{ARCH_ISO}"])
    installed.library.refresh_installed_list()
    _, task = run_update(installed)
    land(installed, ARCH, task)
    assert asked == []
    assert _image_list(tmp_path) == [f"/Managed_ISOs/{task._distro_meta['filename']}"]
