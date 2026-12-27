"""The order of the library's list, the filter, and the way from the drive map to a row."""
import pytest

pytest.importorskip("PySide6")

from src.core import settings
from src.core.definitions import registry
from src.core.inventory import InventoryManager
from src.ui import arranging
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, DEBIAN, asked, installed, land, new_task, open_workspace, press_update, told)

TAILS = "tails::standard"
FEDORA = "fedora::kde"
MANY = [("tails", "standard", "Tails", "7.0", 3000), ("arch", "standard", "Arch Linux", "2026", 1000),
        ("fedora", "kde", "Fedora KDE Plasma", "43", 5000),
        ("debian", "netinst", "Debian Net Install", "13.1.0", 2000)]


def fill(tmp_path, editions):
    folder = tmp_path / "Managed_ISOs"
    folder.mkdir()
    manager = InventoryManager(str(tmp_path))
    for key, flavor, name, version, size in editions:
        filename = f"{key}-{flavor}-{version}.iso"
        (folder / filename).write_bytes(b"x" * size)
        manager.add_or_update(key, flavor, name, version, filename, size,
                              url="https://example.invalid/x.iso")


@pytest.fixture
def four(open_workspace, tmp_path):
    fill(tmp_path, MANY)
    return open_workspace()


def rows(ws):
    """The rows on screen, top to bottom."""
    layout = ws.library.installed_layout
    cards = [layout.itemAt(i).widget() for i in range(layout.count())]
    return [ws.library._key_of(card) for card in cards if card.isVisible()]


def blocks(ws):
    return [iso[0] for iso in ws.library.drive_map._isos]


def sort_by(ws, text):
    [action] = [a for a in ws.library.btn_sort.menu().actions() if a.text() == text]
    action.trigger()


# --------------------------------------------------------------------- sorting

def test_by_name_whatever_the_order_they_came_in(four):
    assert rows(four) == [ARCH, DEBIAN, FEDORA, TAILS]
    assert four.library.btn_sort.text() == "Sort: Name"


def test_by_size_with_the_map_in_the_same_order(four, open_workspace):
    sort_by(four, "Size")
    assert rows(four) == blocks(four) == [FEDORA, TAILS, DEBIAN, ARCH]
    assert four.library.btn_sort.text() == "Sort: Size"

    assert settings.get("sort") == "size"
    assert rows(open_workspace(four.drive_path)) == [FEDORA, TAILS, DEBIAN, ARCH]


def test_a_sort_from_another_time_is_no_crash(open_workspace, tmp_path):
    settings.set("sort", "by colour")
    fill(tmp_path, MANY)
    assert rows(open_workspace()) == [ARCH, DEBIAN, FEDORA, TAILS]


def test_updates_come_first_once_all_were_checked(four):
    lib = four.library
    sort_by(four, "Updates First")
    assert rows(four) == [ARCH, DEBIAN, FEDORA, TAILS]
    lib._handle_check_all()
    for ck, version in ((TAILS, "7.1"), (ARCH, "2026"), (DEBIAN, "13.1.0")):
        lib._on_check_slot(ck, version)
        assert rows(four) == [ARCH, DEBIAN, FEDORA, TAILS], "rows jump while answers come in"
    lib._on_check_slot(FEDORA, "44")
    assert rows(four) == blocks(four) == [FEDORA, TAILS, ARCH, DEBIAN]


def test_a_row_does_not_jump_from_under_the_pointer(four, tmp_path):
    lib = four.library
    lib.cards[TAILS].set_status_result("7.1")
    sort_by(four, "Updates First")
    assert rows(four)[0] == TAILS

    lib.cards[ARCH].btn_check.click()
    lib._on_check_slot(ARCH, "2027")
    assert rows(four) == [TAILS, ARCH, DEBIAN, FEDORA], "it went to the top when checked"

    press_update(four, TAILS, latest="7.1")
    task = new_task(four, filename="tails-7.1.iso", version="7.1", key="tails", name="Tails")
    lib._on_ready_slot(TAILS, lib._download_tokens[TAILS], task)
    land(four, TAILS, task)
    assert rows(four)[0] == TAILS, "it went down as soon as it was updated"
    lib.refresh()
    assert rows(four)[0] == TAILS, "the click that brings VEIM to the front would miss it"
    lib.refresh_by_hand()
    assert rows(four) == [ARCH, DEBIAN, FEDORA, TAILS]


def test_an_iso_kept_at_its_version_is_not_among_the_updates(four):
    lib = four.library
    lib.inventory_mgr.set_held(TAILS, True)
    lib.refresh_installed_list()
    lib.cards[TAILS].set_status_result("7.1")
    sort_by(four, "Updates First")
    assert rows(four) == [ARCH, DEBIAN, FEDORA, TAILS]


def test_tab_goes_through_the_rows_as_they_stand(four):
    lib = four.library
    sort_by(four, "Size")
    lib.chain_tabs()                    # as Tab does first
    chain, widget = [], lib.btn_sort.nextInFocusChain()
    while widget is not lib.btn_sort:
        chain.append(widget)
        widget = widget.nextInFocusChain()
    order = [ck for button in chain for ck, card in lib.cards.items() if button is card.btn_remove]
    assert order == [FEDORA, TAILS, DEBIAN, ARCH]


# ------------------------------------------------------------------- filtering

def many(tmp_path, count):
    fill(tmp_path, [(recipe.key, recipe.get_flavors()[0].id, recipe.name, "1.0", 100)
                    for recipe in registry().get_all_recipes()[:count]])


def test_a_short_list_has_no_filter_and_a_long_one_has(open_workspace, tmp_path):
    many(tmp_path, arranging.FILTER_FROM - 1)
    ws = open_workspace()
    assert len(ws.library.cards) == arranging.FILTER_FROM - 1
    assert ws.library.filter.isHidden()

    (tmp_path / "mine.iso").write_bytes(b"iso")
    ws.library.refresh_installed_list()
    assert ws.library.filter.isVisible(), "the unmanaged ones are looked through as well"


def test_the_filter_goes_through_both_lists(four, tmp_path):
    (tmp_path / "Fedora-Custom.iso").write_bytes(b"iso")
    (tmp_path / "other.iso").write_bytes(b"iso")
    lib = four.library
    lib.refresh_installed_list()
    lib.filter.setText("fedora")

    assert rows(four) == [FEDORA]
    assert [p for p, r in lib.unmanaged_rows.items() if r.isVisible()] == ["/Fedora-Custom.iso"]
    assert lib.lbl_nothing.isHidden() and lib.lbl_unmanaged.isVisible()

    lib.filter.setText("kde 43")
    assert rows(four) == [FEDORA] and lib.lbl_unmanaged.isHidden()
    lib.filter.setText("windows")
    assert rows(four) == [] and lib.lbl_nothing.isVisible()
    assert "windows" in lib.lbl_nothing.text() and lib.lbl_installed.isVisible(), "no way back"
    lib.filter.clear()
    assert len(rows(four)) == 4 and lib.lbl_unmanaged.isVisible() and lib.lbl_nothing.isHidden()


def test_what_is_filtered_out_stays_out_when_the_list_is_refreshed(four):
    lib = four.library
    lib.filter.setText("tails")
    lib.refresh_installed_list()
    assert rows(four) == [TAILS] and lib.filter.isVisible()
    assert blocks(four) == [ARCH, DEBIAN, FEDORA, TAILS], "the drive still holds them"


# --------------------------------------------------------------- the drive map

def test_a_block_leads_to_its_row_and_outlines_it(open_workspace, qapp, tmp_path):
    many(tmp_path, 14)
    ws = open_workspace()
    lib = ws.library
    last = rows(ws)[-1]
    card = lib.cards[last]
    view = lib.scroll.viewport()

    def in_view():
        top = card.mapTo(view, card.rect().topLeft()).y()
        return 0 <= top and top + card.height() <= view.height()
    assert not in_view()

    lib.drive_map.clicked.emit(last)
    qapp.processEvents()
    assert in_view() and card.objectName() == "rowFound"

    assert card._point_out_over.isActive()
    card._point_out_over.timeout.emit()
    assert card.objectName() == "row"


def test_it_also_leads_to_a_row_that_is_filtered_out(four):
    four.library.filter.setText("tails")
    four.library.drive_map.clicked.emit(ARCH)
    assert ARCH in rows(four) and four.library.filter.text() == ""
    four.library.show_row("not::there")


def test_the_filter_stays_in_reach_when_the_last_managed_iso_goes(open_workspace, tmp_path,
                                                                 monkeypatch, qapp):
    fill(tmp_path, MANY[3:])
    (tmp_path / "mine.iso").write_bytes(b"iso")
    ws = open_workspace()
    lib = ws.library
    ws._search()
    lib.filter.setText("debian")
    monkeypatch.setattr(lib, "_ask_removal", lambda item: "delete")
    lib.cards[DEBIAN].btn_remove.click()
    [row] = lib.unmanaged_rows.values()
    assert not lib.cards and row.isHidden()
    assert lib.filter.isVisible() and lib.lbl_nothing.isVisible()
    ws._search()
    assert ws._page is lib and ws.window().focusWidget() is lib.filter
    lib.filter.clear()
    assert row.isVisible() and lib.lbl_unmanaged.isVisible()

    run = new_task(ws)
    lib._on_catalog_install_request(registry().get_recipe("arch"), "standard")
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], run)
    land(ws, ARCH, run)
    assert lib.lbl_installed.isAncestorOf(lib.filter), "not over the list of its own ISOs again"


def test_a_filter_is_not_left_over_for_an_empty_list(four, monkeypatch):
    lib = four.library
    lib.filter.setText("tails")
    monkeypatch.setattr(lib, "_ask_removal", lambda item: "delete")
    for ck in list(lib.cards):
        lib.cards[ck].btn_remove.click()
    assert lib.empty_container.isVisible() and lib.filter.text() == ""


def test_a_long_list_of_others_has_a_filter_too(open_workspace, tmp_path):
    for n in range(arranging.FILTER_FROM):
        (tmp_path / f"image {n}.iso").write_bytes(b"iso")
    ws = open_workspace()
    lib = ws.library
    assert lib.filter.isVisible()
    ws._search()
    assert ws._page is lib
    lib.filter.setText("11")
    assert [r.isVisible() for r in lib.unmanaged_rows.values()].count(True) == 1
    lib.filter.setText("windows")
    assert lib.filter.isVisible() and lib.lbl_nothing.isVisible()
