"""The menu of a row: what it offers when, and what comes of it."""
import json
import os

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint
from PySide6.QtGui import QContextMenuEvent, QGuiApplication
from PySide6.QtWidgets import QApplication, QMenu

from src.core import browser
from src.core.inventory import InventoryManager
from src.ui import components
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, ARCH_NAME, DEBIAN, asked, installed, open_workspace, press_update,
    run_update, told)


def entries(menu):
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def choose(menu, text):
    [action] = [a for a in menu.actions() if a.text() == text]
    action.trigger()


def card_menu(ws, ck=ARCH):
    return ws.library.cards[ck].build_menu()


def on_drive(ws, ck=ARCH):
    return InventoryManager(ws.library.drive_path).items[ck]


def keep_image_list(tmp_path, *paths):
    (tmp_path / "ventoy").mkdir(exist_ok=True)
    (tmp_path / "ventoy" / "ventoy.json").write_text(json.dumps({"image_list": list(paths)}))


def test_what_a_row_offers(installed):
    menu = card_menu(installed)
    assert entries(menu) == ["Show in Folder", "Verify", "Keep This Version", "Copy Download Link"]

    installed.library.inventory_mgr._change(ARCH, digest="a" * 64)
    installed.library.refresh_installed_list()
    installed.library.cards[ARCH].set_status_result("2026.10.01")
    assert entries(card_menu(installed)) == [
        "Show in Folder", "Verify", "Skip 2026.10.01", "Keep This Version", "Copy Checksum",
        "Copy Download Link"]


def test_the_same_menu_comes_with_the_right_button(installed, monkeypatch):
    opened = []
    monkeypatch.setattr(QMenu, "popup", lambda menu, at: opened.append((entries(menu), at)))
    card = installed.library.cards[ARCH]
    assert card.btn_more.accessibleName() == f"More {ARCH_NAME}"

    card.btn_more.click()
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(5, 5), QPoint(105, 205))
    QApplication.sendEvent(card, event)

    (from_button, corner), (from_mouse, at) = opened
    assert from_button == from_mouse == entries(card_menu(installed))
    assert at == QPoint(105, 205)
    right_edge = card.btn_more.mapToGlobal(card.btn_more.rect().bottomRight()).x()
    assert corner.x() < right_edge, "it would hang out of the window"


def test_while_it_downloads_only_what_does_no_harm(installed):
    run_update(installed)
    assert entries(card_menu(installed)) == ["Show in Folder", "Copy Download Link"]


def test_of_an_iso_deleted_to_make_room_there_is_nothing_to_show(installed):
    run_update(installed)
    installed.library.inventory_mgr.make_room(ARCH)
    installed.library._refresh_rows()
    assert "Show in Folder" not in entries(card_menu(installed))


def test_show_in_folder_names_the_file(installed, folders_shown, tmp_path):
    choose(card_menu(installed), "Show in Folder")
    assert folders_shown == [str(tmp_path / "Managed_ISOs" / ARCH_ISO)]


def test_without_a_file_manager_it_says_where_the_file_is(monkeypatch, installed):
    said = []
    monkeypatch.setattr(browser, "show_in_folder", lambda path: False)
    monkeypatch.setattr(components.QMessageBox, "exec",
                        lambda box: said.append(box.informativeText()))
    choose(card_menu(installed), "Show in Folder")
    assert said and said[0].endswith(ARCH_ISO)


def test_checksum_and_link_are_copied(installed):
    installed.library.inventory_mgr._change(ARCH, digest="a" * 64)
    installed.library.refresh_installed_list()
    choose(card_menu(installed), "Copy Checksum")
    assert QGuiApplication.clipboard().text() == "a" * 64
    choose(card_menu(installed), "Copy Download Link")
    assert QGuiApplication.clipboard().text() == "https://example.invalid/x.iso"


def test_verify_in_the_menu_verifies_this_one(installed, monkeypatch):
    lib, verified = installed.library, []
    monkeypatch.setattr(lib, "_verify", verified.append)
    choose(card_menu(installed, DEBIAN), "Verify")
    assert verified == [[DEBIAN]]


def test_a_damaged_iso_can_still_be_checked(installed):
    """Its row has no room for the button."""
    lib = installed.library
    lib.inventory_mgr.set_damaged(ARCH)
    lib.refresh_installed_list()
    assert lib.cards[ARCH].btn_check.isHidden()
    choose(card_menu(installed), "Check for Updates")
    assert installed.checks_asked == [ARCH]


# ----------------------------------------------------------------- the boot menu

def test_an_iso_the_users_list_leaves_out_can_be_added_to_it(installed, tmp_path):
    assert "Add to Boot Menu" not in entries(card_menu(installed))
    keep_image_list(tmp_path, "/other.iso")
    installed.library.refresh_installed_list()
    card = installed.library.cards[ARCH]
    assert "Not in the boot menu" in card.meta.text()

    choose(card_menu(installed), "Add to Boot Menu")

    config = json.loads((tmp_path / "ventoy" / "ventoy.json").read_text(encoding="utf-8"))
    assert config["image_list"] == ["/other.iso", f"/Managed_ISOs/{ARCH_ISO}"]
    assert "Not in the boot menu" not in card.meta.text()
    assert "Add to Boot Menu" not in entries(card_menu(installed))


def test_an_unmanaged_image_can_be_shown_named_and_listed(installed, folders_shown, tmp_path):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "mine.iso").write_bytes(b"iso")
    keep_image_list(tmp_path, "/other.iso")
    installed.library.refresh_installed_list()
    row = installed.library.unmanaged_rows["/tools/mine.iso"]
    assert entries(row.build_menu()) == ["Show in Folder", "Menu Name…", "Add to Boot Menu"]

    choose(row.build_menu(), "Show in Folder")
    assert folders_shown == [os.path.join(str(tmp_path), "tools", "mine.iso")]
    choose(row.build_menu(), "Add to Boot Menu")
    assert "Add to Boot Menu" not in entries(row.build_menu())


def test_one_left_alone_can_be_named_and_one_to_adopt_cannot(installed, tmp_path, monkeypatch):
    name = "tails-amd64-7.1.iso"
    (tmp_path / name).write_bytes(b"iso")
    lib = installed.library
    lib.refresh_installed_list()
    row = lib.unmanaged_rows[f"/{name}"]
    assert "Menu Name…" not in entries(row.build_menu()), "adopting it names it"

    lib.inventory_mgr.set_excluded(name, True)
    lib.refresh_installed_list()
    monkeypatch.setattr(lib, "_ask_name", lambda current: "My Tails")
    choose(row.build_menu(), "Menu Name…")
    assert row.title.fullText() == "My Tails"


# ------------------------------------------------------- keeping and skipping

def test_a_row_kept_at_its_version_says_so_and_waits_for_nothing(installed):
    lib = installed.library
    card = lib.cards[ARCH]
    card.set_status_result("2026.10.01")
    lib._refresh_subtitle()
    assert lib.btn_update_all.isVisible()

    choose(card_menu(installed), "Keep This Version")

    assert card.meta.text().startswith("Kept at 2026.09.01, 2026.10.01 is available  ·  ")
    assert card.btn_update.isHidden() and not lib.btn_update_all.isVisible()
    assert "update" not in lib.subtitle.text()
    assert on_drive(installed).held
    assert "Skip 2026.10.01" not in entries(card_menu(installed))
    [keep] = [a for a in card_menu(installed).actions() if a.isCheckable()]
    assert keep.isChecked()

    choose(card_menu(installed), "Keep This Version")
    assert card.btn_update.text() == "Update to 2026.10.01" and card.btn_update.isVisible()
    assert not on_drive(installed).held


def test_one_kept_before_any_check_says_it_too(installed):
    choose(card_menu(installed), "Keep This Version")
    assert installed.library.cards[ARCH].meta.text().startswith("Kept at 2026.09.01  ·  ")


def test_only_the_skipped_version_is_passed_over(installed):
    lib = installed.library
    card = lib.cards[ARCH]
    card.set_status_result("2026.10.01")
    choose(card_menu(installed), "Skip 2026.10.01")
    assert card.btn_update.isHidden() and "2026.10.01 skipped" in card.meta.text()

    card.set_status_result("2026.11.01")
    assert card.btn_update.text() == "Update to 2026.11.01"

    card.set_status_result("2026.10.01")
    choose(card_menu(installed), "Offer 2026.10.01 Again")
    assert card.btn_update.isVisible() and not on_drive(installed).skipped_version


def test_with_the_rest_up_to_date_there_is_nothing_to_update(installed):
    lib = installed.library
    lib.cards[ARCH].set_status_result("2026.10.01")
    lib.cards[DEBIAN].set_status_result("13.1.0")
    choose(card_menu(installed), "Skip 2026.10.01")
    assert "nothing to update" in lib.subtitle.text()
    assert "all up to date" not in lib.subtitle.text(), "one of them is not"


def test_what_could_not_be_written_is_said(installed, told, monkeypatch):
    monkeypatch.setattr(InventoryManager, "_write", lambda self: "The drive is read-only.")
    choose(card_menu(installed), "Keep This Version")
    assert told == [("Could not keep this version", "The drive is read-only.")]
    assert installed.library.cards[ARCH].meta.text().startswith("Version ")


def test_an_edition_that_is_gone_from_the_catalog_has_no_versions_to_keep(installed, monkeypatch):
    from src.ui import dashboard
    monkeypatch.setattr(dashboard, "offered", lambda key, flavor: None)
    installed.library._refresh_rows()
    assert entries(card_menu(installed)) == ["Show in Folder", "Verify", "Copy Download Link"]


def test_an_image_in_the_root_when_ventoy_does_not_look_in_managed_isos(installed, tmp_path):
    keep_image_list(tmp_path, "/other.iso")
    config = tmp_path / "ventoy" / "ventoy.json"
    config.write_text(json.dumps({**json.loads(config.read_text()),
                                  "control": [{"VTOY_MAX_SEARCH_LEVEL": "0"}]}))
    (tmp_path / "mine.iso").write_bytes(b"x")
    lib = installed.library
    lib.refresh_installed_list()
    row = lib.unmanaged_rows["/mine.iso"]
    assert "Not in the boot menu" in row.meta.fullText()
    assert "Add to Boot Menu" in entries(row.build_menu())
    # For these the page says it once, and being in that list would not help.
    assert "boot menu" not in lib.cards[ARCH].meta.text()
    assert "Add to Boot Menu" not in entries(card_menu(installed))


def test_a_damaged_iso_that_left_the_catalog_is_not_to_be_downloaded(installed, monkeypatch):
    from src.ui import dashboard
    monkeypatch.setattr(dashboard, "offered", lambda key, flavor: None)
    lib, card = installed.library, installed.library.cards[ARCH]
    lib._refresh_rows()
    assert "cannot look for updates" in card.meta.hint
    lib.inventory_mgr.set_damaged(ARCH)
    lib._refresh_rows()
    assert "cannot download it again" in card.meta.hint
    assert "Download it again" not in card.meta.hint and "boots" not in card.meta.hint


def test_the_menu_explains_what_verify_does(installed):
    menu = card_menu(installed)
    [verify] = [a for a in menu.actions() if a.text() == "Verify"]
    assert menu.toolTipsVisible() and "compare its checksum" in verify.toolTip()
