"""The keys of the library, and where the keyboard is after a button has gone."""
import os

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.core.definitions import registry
from src.ui.search import SearchField
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, DEBIAN, asked, installed, new_task, open_workspace, press_update, run_update,
    told)

CTRL = Qt.KeyboardModifier.ControlModifier


def press(ws, key, modifier=CTRL):
    QTest.keyClick(QApplication.focusWidget() or ws, key, modifier)
    QApplication.processEvents()


@pytest.fixture
def ws(installed):
    installed.activateWindow()
    QTest.qWaitForWindowActive(installed)
    return installed


# ------------------------------------------------------------------------ keys

def test_ctrl_1_and_2_are_the_two_pages(ws):
    press(ws, Qt.Key.Key_2)
    assert ws.stack.currentWidget() is ws.catalog and ws.catalog.search.hasFocus()
    press(ws, Qt.Key.Key_1)
    assert ws.stack.currentWidget() is ws.library


def test_ctrl_f_searches_what_is_on_screen(ws):
    assert ws.library.filter.isHidden()
    press(ws, Qt.Key.Key_F)
    assert ws.library.filter.isVisible() and ws.library.filter.hasFocus()

    press(ws, Qt.Key.Key_2)
    ws.catalog.search.setText("mint")
    ws.catalog.scroll.setFocus()
    press(ws, Qt.Key.Key_F)
    assert ws.catalog.search.hasFocus() and ws.catalog.search.selectedText() == "mint"


def test_ctrl_f_on_an_empty_drive_is_the_catalogs(open_workspace):
    ws = open_workspace()
    ws.activateWindow()
    press(ws, Qt.Key.Key_F)
    assert ws.stack.currentWidget() is ws.catalog and ws.catalog.search.hasFocus()


def test_ctrl_r_checks_all_from_either_page(ws):
    press(ws, Qt.Key.Key_2)
    press(ws, Qt.Key.Key_R)
    assert ws.stack.currentWidget() is ws.library
    assert sorted(ws.checks_asked) == [ARCH, DEBIAN]
    press(ws, Qt.Key.Key_R)
    assert len(ws.checks_asked) == 2, "asked again while it is asking"


def test_ctrl_u_updates_all_when_there_is_something_to_update(ws):
    press(ws, Qt.Key.Key_2)
    press(ws, Qt.Key.Key_U)
    assert ws.stack.currentWidget() is ws.catalog and not ws.library.active_tasks

    ws.library.cards[ARCH].set_status_result("2026.10.01")
    ws.library._refresh_subtitle()
    press(ws, Qt.Key.Key_U)
    assert list(ws.library.active_tasks) == [ARCH]
    assert ws.stack.currentWidget() is ws.library


def test_ctrl_u_shows_what_it_has_started(ws):
    lib = ws.library
    ws.resize(920, 260)
    lib.cards[DEBIAN].set_status_result("13.4.0")
    lib._refresh_subtitle()
    lib.scroll.verticalScrollBar().setValue(0)
    press(ws, Qt.Key.Key_U)
    QApplication.processEvents()
    row, view = lib.cards[DEBIAN], lib.scroll.viewport()
    assert view.rect().contains(row.rect().translated(row.mapTo(view, QPoint(0, 0))))


def test_without_its_drive_no_key_leads_anywhere(ws):
    ws.library.set_away(True)
    ws._show_page()
    for key in (Qt.Key.Key_1, Qt.Key.Key_2, Qt.Key.Key_F, Qt.Key.Key_R, Qt.Key.Key_U):
        press(ws, key)
    assert ws.stack.currentWidget() is ws.gone and not ws.checks_asked


def test_tab_goes_through_the_page_from_top_to_bottom(ws):
    """Regression: a download was reached after every ISO on the drive."""
    lib = ws.library
    open(os.path.join(lib.drive_path, "mine.iso"), "wb").close()
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    lib.cards[ARCH].set_status_result("2026.10.01")
    lib.refresh_installed_list()
    lib.notices.show_notice("menu", "Ventoy does not look there.")
    lib.notices.show_notice("problem", "Something could not be written.")
    QApplication.processEvents()
    lib.btn_more.setFocus()
    seen = []
    while len(seen) < 40:
        press(ws, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier)
        at = QApplication.focusWidget()
        if not lib.isAncestorOf(at) or at in seen:
            break
        seen.append(at)
    names = [w.accessibleName() or w.text() for w in seen if w is not lib.scroll]
    assert names[:2] == ["Dismiss: Something could not be written.",
                         "Dismiss: Ventoy does not look there."]
    places = [w.mapTo(ws, QPoint(0, 0)).y() // 20 for w in seen]
    assert places == sorted(places) and len(places) > 12, names
    assert names[2] == "Cancel Tails"


def test_no_key_does_two_things(ws):
    keys = [s.key().toString() for s in ws.window().findChildren(QShortcut)]
    assert len(keys) == len(set(keys)) and "F5" in keys


def test_the_buttons_name_their_key(ws):
    def names(widget, key):
        return QKeySequence(key).toString(QKeySequence.SequenceFormat.NativeText) in widget.toolTip()
    lib = ws.library
    assert names(lib.btn_check_all, "Ctrl+R") and names(lib.btn_update_all, "Ctrl+U")
    assert names(lib.filter, "Ctrl+F") and names(ws.catalog.search, "Ctrl+F")
    assert names(ws.sidebar._buttons["library"], "Ctrl+1")
    assert names(ws.sidebar._buttons["x86_64"], "Ctrl+2")
    assert names(ws.sidebar._buttons["arm64"], "Ctrl+3")


# ----------------------------------------------------------------------- focus

def focus(ws):
    return ws.window().focusWidget()


def test_from_check_and_back_to_it(ws):
    card = ws.library.cards[ARCH]
    card.btn_check.setFocus()
    press(ws, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    assert card.is_checking and focus(ws) is card.btn_more, "it was on Remove"
    ws.library._on_check_slot(ARCH, "2026.09.01")
    assert focus(ws) is card.btn_check


def test_an_empty_drive_leads_to_the_catalog_and_back_to_a_list(open_workspace):
    ws = open_workspace()
    ws.activateWindow()
    lib = ws.library
    assert focus(ws) is lib.empty_container.btn
    recipe = ws.catalog.rows["arch"].recipe
    lib._on_catalog_install_request(recipe, "standard")
    assert focus(ws) is lib.scroll, "the panel it was in is gone"
    lib.scroll.setFocus()
    lib._cancel_download(ARCH)
    assert focus(ws) is lib.empty_container.btn


def test_whoever_went_on_meanwhile_is_not_called_back(ws):
    card, other = ws.library.cards[ARCH], ws.library.cards[DEBIAN]
    card.btn_check.setFocus()
    card.btn_check.click()
    other.btn_remove.setFocus()
    ws.library._on_check_slot(ARCH, "2026.09.01")
    assert focus(ws) is other.btn_remove


def test_from_update_not_to_cancel(ws):
    lib = ws.library
    card = lib.cards[ARCH]
    card.set_status_result("2026.10.01")
    card.btn_update.setFocus()
    press(ws, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    assert card.is_downloading and focus(ws) is card.btn_more
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], new_task(ws))
    assert focus(ws) is card.btn_more

    card.btn_cancel.setFocus()
    card.btn_cancel.click()
    assert focus(ws) is card.btn_more, "not on to Remove either"


def test_from_check_all_and_update_all(ws):
    lib = ws.library
    lib.btn_check_all.setFocus()
    lib.btn_check_all.click()
    assert focus(ws) is lib.btn_more
    lib._on_check_slot(ARCH, "2026.10.01")
    lib._on_check_slot(DEBIAN, "13.1.0")
    assert focus(ws) is lib.btn_check_all

    lib.btn_update_all.setFocus()
    lib.btn_update_all.click()
    assert lib.btn_update_all.isHidden() and focus(ws) is lib.btn_sort


def test_a_row_that_goes_leaves_the_keyboard_with_the_list(ws, monkeypatch):
    lib = ws.library
    monkeypatch.setattr(lib, "_ask_removal", lambda item: "delete")
    lib.cards[ARCH].btn_remove.setFocus()
    lib.cards[ARCH].btn_remove.click()
    assert ARCH not in lib.cards and focus(ws) is lib.scroll, "it was on the next one's Remove"


def test_a_failed_download_offers_the_keyboard_to_try_again(ws):
    from src.core.definitions import registry
    lib = ws.library
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    task = new_task(ws, filename="t.iso", key="tails", name="Tails")
    lib._on_ready_slot("tails::standard", lib._download_tokens["tails::standard"], task)
    row = lib.download_cards["tails::standard"]
    row.btn_pause.setFocus()
    lib._on_complete_slot("tails::standard", False, "The mirror stopped responding.")
    assert focus(ws) is row.btn_start

    row.btn_start.click()
    assert focus(ws) is lib.scroll, "the row is a new one, and its first button is Cancel"


@pytest.mark.parametrize("key", ["arch", "debian"])         # without editions, and with
def test_a_second_press_in_the_catalog_does_not_call_the_download_off(ws, key):
    ws.go_to("catalog")
    row = ws.catalog.rows[key]
    if row.combo is not None:
        row.combo.setCurrentIndex(row.combo.count() - 1)
    ws.library.inventory_mgr.items.clear()
    ws.catalog.refresh_installed()
    row.btn.setFocus()
    space = Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier
    press(ws, *space)
    assert row.is_downloading(row.current_flavor()) and row.btn.text() == "Cancel"
    press(ws, *space)
    assert ws.library.active_tasks, "it was on Cancel"

    # From where it is now, Tab leads to what this row has.
    while focus(ws) is not row.btn:
        press(ws, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier)
        assert row.isAncestorOf(focus(ws))
    press(ws, *space)
    assert not ws.library.active_tasks


def test_a_search_field_leaves_the_windows_keys_to_the_window(ws, monkeypatch):
    """Ctrl+U clears a line edit on Linux, so there it never reached Update
    All. A key that a line edit claims everywhere stands for it."""
    def claims(key):
        event = QKeyEvent(QEvent.Type.ShortcutOverride, key, CTRL)
        event.ignore()
        QApplication.sendEvent(ws.catalog.search, event)
        return event.isAccepted()
    assert not claims(Qt.Key.Key_U) and claims(Qt.Key.Key_A)
    assert SearchField.FOR_THE_WINDOW == (QKeySequence("Ctrl+U"),)
    monkeypatch.setattr(SearchField, "FOR_THE_WINDOW", (QKeySequence("Ctrl+A"),))
    assert not claims(Qt.Key.Key_A)
