"""The catalog page, the adoption dialog and the widgets they share."""
import threading
import time
from types import SimpleNamespace

import pytest
import requests

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from src.core.downloader import DownloadTask
from src.core.inventory import UnmanagedImage
from src.core.recipe_base import DownloadInfo, IsoIdentity, ScrapeError
from src.ui import catalog_view
from src.ui.adopt_dialog import AdoptDialog
from src.ui.catalog_view import ON_DRIVE, CatalogView, Release
from src.ui.components import (
    CapacityBar, DriveMap, Row, StatusLine, make_button, show_progress)
from src.ui.theme import THEMES, generate_stylesheet, theme_manager

GIB = 1024 ** 3
LONG = ("Couldn't find a current release - the mirror lists no image for this edition, and "
        "https://mirror.example.org/a/very/long/path/without/any/break/in/it answered HTTP 503")


@pytest.fixture(autouse=True)
def theme(qapp):
    theme_manager.set_theme("Dark Modern")
    return theme_manager


def _spin(times=5):
    for _ in range(times):
        QApplication.processEvents()


def _wait(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it never happened"
        QApplication.processEvents()
        time.sleep(0.005)


@pytest.fixture
def make_view(qapp):
    """A shown catalog, as wide as the page is in the smallest window."""
    from src.core.branding import load_fonts
    load_fonts()
    views = []

    def make(width=688, **kw):
        view = CatalogView(on_install=kw.pop("on_install", lambda r, f: None), **kw)
        view.setStyleSheet(generate_stylesheet(theme_manager.current))
        view.resize(width, 620)
        view.show()
        _spin()
        views.append(view)
        return view

    yield make
    for view in views:
        view.close()


def _shown(view):
    return {key for key, row in view.rows.items() if not row.isHidden()}


def _task(**kw):
    task = DownloadTask("https://example.invalid/x.iso", "x.iso")
    for name, value in kw.items():
        setattr(task, name, value)
    return task


# ----------------------------------------------------------------- search

@pytest.mark.parametrize("query, key", [
    ("fedora kde", "fedora"), ("mint xfce", "mint"), ("debian live", "debian"),
    ("KDE  Fedora", "fedora")])
def test_every_word_has_to_occur_but_not_side_by_side(make_view, query, key):
    view = make_view()
    view.search.setText(query)
    assert key in _shown(view)
    assert len(_shown(view)) < 12


def test_punctuation_and_spaces_are_ignored_only_when_nothing_else_matches(make_view):
    view = make_view()
    view.search.setText("popos")
    assert _shown(view) == {"popos"}
    view.search.setText("debian netinst")
    assert "debian" in _shown(view)

    view.search.setText("tor")
    for key in _shown(view):
        row = view.rows[key]
        text = " ".join([row.recipe.name, key, row.recipe.category, row.recipe.description,
                         *(f.name for f in row.flavors)]).lower()
        assert "tor" in text, f"{key} matched across a gap between words"

    view.search.setText("!!")
    assert not _shown(view)


def test_the_search_selects_the_edition_it_names(make_view):
    view = make_view()
    row = view.rows["ubuntu"]
    row.combo.setCurrentIndex(1)
    view.search.setText("kubuntu")
    assert row.combo.currentText() == "Kubuntu"
    view.search.setText("ubuntu studio")
    assert row.combo.currentText() == "Ubuntu Studio"
    view.search.setText("")
    assert row.combo.currentIndex() == 1, "the earlier choice comes back"


def test_the_edition_most_words_name_wins(make_view):
    view = make_view()
    view.search.setText("debian live xfce")
    assert view.rows["debian"].combo.currentText() == "Live Xfce"


def test_the_distributions_own_name_asks_for_no_edition(make_view):
    view = make_view()
    row = view.rows["kali"]
    view.search.setText("kali")
    assert row.combo.currentIndex() == 0
    view.search.setText("kali purple")
    assert row.combo.currentText() == "Kali Purple"


def test_an_edition_picked_by_hand_survives_the_search(make_view):
    view = make_view()
    row = view.rows["ubuntu"]
    view.search.setText("kubuntu")
    index = row.combo.findText("Xubuntu")
    row.combo.setCurrentIndex(index)
    row.combo.activated.emit(index)
    view.search.setText("kubunt")
    assert row.combo.currentText() == "Xubuntu"
    view.search.setText("")
    assert row.combo.currentText() == "Xubuntu"
    view.search.setText("lubuntu")
    assert row.combo.currentText() == "Lubuntu", "a new search is a new question"


@pytest.mark.parametrize("act", ["button", "menu"])
def test_an_edition_started_from_a_search_stays_on_its_row(make_view, act):
    started = []

    def install(recipe, flavor):
        started.append(flavor)
        view.on_download_started(recipe.key, flavor)

    view = make_view(on_install=install, on_adopt=lambda r, f: None)
    row = view.rows["ubuntu"]
    if act == "menu":       # Download is there beside an Adopt button
        view.on_drive_lookup = lambda k: {"kubuntu": "k.iso"} if k == "ubuntu" else {}
        view.refresh_installed()
    view.search.setText("kubuntu")
    if act == "menu":
        next(a for a in row.build_menu().actions() if a.text() == "Download").trigger()
    else:
        row.btn.click()
    assert started == ["kubuntu"]

    view.search.setText("lubuntu")
    assert row.combo.currentText() == "Lubuntu", "the search still selects"
    view.search.setText("")
    assert row.combo.currentText() == "Kubuntu" and row.btn.text() == "Cancel"
    view.on_download_ended("ubuntu", "kubuntu", False, "The mirror stopped responding.")
    assert row.note.text() == "The mirror stopped responding."


def test_a_category_that_hides_every_match_says_so(make_view):
    view = make_view()
    view._set_category("Lightweight")
    view.search.setText("silverblue")
    assert not _shown(view)
    assert view.empty.title.text() == "No matches in Lightweight"
    assert "1 match" in view.empty.body.text()

    view.empty.btn.click()
    assert _shown(view) == {"fedora_atomic"}
    assert view._chips["All"].isChecked()

    view.search.setText("zzzz")
    assert view.empty.btn.isHidden(), "there is nowhere else to look"


def test_the_page_stays_put_when_nothing_matches(make_view):
    view = make_view()
    before = view.search.mapTo(view, QPoint(0, 0)).y()
    view.search.setText("zzzz")
    _spin()
    assert abs(view.search.mapTo(view, QPoint(0, 0)).y() - before) <= 2


def test_the_search_field_drives_the_list(make_view):
    view = make_view()
    bar = view.scroll.verticalScrollBar()
    QTest.keyClick(view.search, Qt.Key.Key_Down)
    one = bar.value()
    assert one > 0
    assert not view.scroll.focusPolicy() & Qt.FocusPolicy.TabFocus, "no second stop for it"
    QTest.keyClick(view.search, Qt.Key.Key_PageDown)
    assert bar.value() > one + 100
    QTest.keyClick(view.search, Qt.Key.Key_PageUp)
    QTest.keyClick(view.search, Qt.Key.Key_Up)
    assert bar.value() == 0

    bar.setValue(500)
    view.search.setText("a")
    assert bar.value() == 0, "a new query starts at the top"
    QTest.keyClick(view.search, Qt.Key.Key_Escape)
    assert view.search.text() == ""


# ---------------------------------------------------------- the row's line

def test_neither_an_error_nor_progress_widens_the_list(make_view):
    view = make_view()
    failed, running = view.rows["almalinux"], view.rows["alpine"]
    failed.clear_downloading(failed.current_flavor(), LONG)
    running.set_downloading(running.current_flavor(),
                            _task(downloaded_bytes=GIB, total_bytes=6 * GIB, note=LONG))
    _spin()

    assert failed.note.wordWrap() and QLabel.text(failed.note) == LONG
    assert QLabel.text(running.note) != LONG, "progress is one line, cut to fit"
    assert running.note.height() < 2 * running.note.fontMetrics().height()
    viewport = view.scroll.viewport()
    for row in view.rows.values():
        for btn in row.findChildren(QPushButton):
            if btn.isVisible():
                assert btn.mapTo(viewport, btn.rect().topRight()).x() < viewport.width()


def test_a_cut_line_is_whole_in_its_tooltip(qapp):
    line = StatusLine()
    line.hint = "a hint"
    line.resize(80, 20)
    line.setText("x" * 200)
    assert line.text() == line.accessibleName() == "x" * 200
    assert line.toolTip() == "x" * 200 + "\na hint"
    line.setText("x")
    assert line.toolTip() == "a hint"


def test_a_phase_has_its_own_note_and_bar(qapp):
    bar, line = QProgressBar(), StatusLine()
    task = _task(downloaded_bytes=6 * GIB, total_bytes=6 * GIB, speed_mbps=30.0,
                 phase="verifying", phase_fraction=0.42, note="Verifying checksum")
    show_progress(bar, line, task)
    assert bar.value() == 42 and bar.maximum() == 100
    assert line.text() == "Verifying checksum  ·  42%"

    task.note = "Verifying checksum 42%"
    show_progress(bar, line, task)
    assert line.text() == "Verifying checksum 42%"

    task.phase, task.phase_fraction, task.note = "flushing", None, ""
    show_progress(bar, line, task)
    assert bar.maximum() == 0
    assert line.text() == "Finishing writing to the drive"


# ------------------------------------------------------- version and size

@pytest.fixture
def lookups(monkeypatch):
    """Recipes that answer from here, and which ones were asked."""
    asked = []
    answers = SimpleNamespace(asked=asked, info=DownloadInfo("44", "https://x.invalid/a.iso"),
                              size=int(2.6 * GIB), error=None, gate=threading.Event())
    answers.gate.set()

    def fetch(recipe, flavor_id):
        answers.gate.wait(5)
        asked.append((recipe.key, flavor_id, threading.current_thread()))
        if answers.error:
            raise answers.error
        return answers.info

    from src.core.definitions import registry
    for recipe in registry().get_all_recipes():
        monkeypatch.setattr(recipe, "fetch_download_info",
                            lambda f, r=recipe: fetch(r, f), raising=False)
    monkeypatch.setattr(catalog_view, "probe_size", lambda url: answers.size)
    return answers


def _click_text(row):
    QTest.mouseClick(row.desc, Qt.MouseButton.LeftButton)


def test_clicking_a_rows_text_looks_its_release_up(make_view, lookups):
    view = make_view(free_bytes=lambda: int(37.3 * GIB))
    row = view.rows["fedora"]
    view.search.setText("fedora")
    _spin()
    assert not lookups.asked, "nothing is looked up unasked"

    lookups.gate.clear()
    _click_text(row)
    assert row.note.text() == "Looking up the current release…"
    lookups.gate.set()
    _wait(lambda: row.note.text() == "Version 44  ·  2.6 GB  ·  fits, 37.3 GB free")
    assert row.desc.toolTip().startswith("Click")

    _click_text(row)
    _spin()
    assert len(lookups.asked) == 1, "the answer is kept"

    row.combo.setCurrentIndex((row.combo.currentIndex() + 1) % row.combo.count())
    assert "Version" not in row.note.text(), "it was about another edition"


def test_a_click_beside_the_text_looks_nothing_up(make_view, lookups):
    view = make_view()
    row = view.rows["arch"]
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(3, 10))
    _spin()
    assert view.lookup.get("arch", row.current_flavor()) is None


def test_an_answer_is_asked_for_again_after_ten_minutes(make_view, monkeypatch):
    view = make_view()
    view.lookup._keep("arch", "standard", Release("1", 5))
    assert view.lookup.get("arch", "standard")
    now = time.monotonic()
    monkeypatch.setattr(catalog_view.time, "monotonic", lambda: now + 601)
    assert view.lookup.get("arch", "standard") is None


def test_lookups_share_one_worker(make_view, lookups):
    view = make_view()
    lookups.gate.clear()
    for key in ("arch", "debian", "fedora"):
        view.rows[key].look_up()
    lookups.gate.set()
    _wait(lambda: all(not view.lookup.get(k, view.rows[k].current_flavor()).pending
                      for k in ("arch", "debian", "fedora")))
    assert [key for key, _, _ in lookups.asked] == ["arch", "debian", "fedora"]
    assert len({thread for _, _, thread in lookups.asked}) == 1


def test_a_release_that_does_not_fit_stands_out(make_view, lookups):
    view = make_view(free_bytes=lambda: GIB)
    row = view.rows["arch"]
    row.look_up()
    _wait(lambda: "does not fit, 1.0 GB free" in row.note.text())
    assert row.note.objectName() == "rowWarn"


def test_a_release_the_file_system_cannot_hold_does_not_fit(make_view, lookups):
    view = make_view(free_bytes=lambda: 40 * GIB, too_large=lambda size: size > GIB)
    row = view.rows["arch"]
    row.look_up()
    _wait(lambda: "too large for this drive" in row.note.text())
    assert "free" not in row.note.text() and row.note.objectName() == "rowWarn"


def test_more_reserved_than_free_is_no_room_not_less_than_none(make_view, lookups):
    view = make_view(free_bytes=lambda: -600 * 1024 ** 2)
    row = view.rows["arch"]
    row.look_up()
    _wait(lambda: row.note.text().endswith("does not fit, 0 MB free"))


def test_the_answer_does_without_the_free_space_of_a_drive_that_is_gone(make_view, lookups):
    def free():
        raise OSError("no such device")

    view = make_view(free_bytes=free)
    row = view.rows["arch"]
    row.look_up()
    _wait(lambda: row.note.text() == "Version 44  ·  2.6 GB")


def test_the_answer_takes_the_place_of_an_old_download_error(make_view, lookups):
    view = make_view()
    row = view.rows["arch"]
    row.clear_downloading(row.current_flavor(), "The mirror stopped responding.")
    row.look_up()
    _wait(lambda: row.note.text() == "Version 44  ·  2.6 GB")


UNREADABLE = "Could not read the project's download page."


@pytest.mark.parametrize("error, says", [
    (requests.exceptions.ConnectionError("HTTPSConnectionPool(host='x')"), "Could not reach"),
    (requests.exceptions.ChunkedEncodingError("Connection broken"), "Could not reach"),
    (TimeoutError("timed out"), "Could not reach"),
    (KeyError("x86"), UNREADABLE),
    (AttributeError("'NoneType' object has no attribute 'group'"), UNREADABLE),
    (requests.exceptions.JSONDecodeError("Expecting value", "", 0), UNREADABLE),
    (ScrapeError("Arch Linux", "the index lists no release"), "the index lists no release")])
def test_a_failed_lookup_says_why_and_can_be_repeated(make_view, lookups, error, says):
    view = make_view()
    row = view.rows["arch"]
    lookups.error = error
    row.look_up()
    _wait(lambda: says in row.note.text())
    assert "HTTPSConnectionPool" not in row.note.text()
    assert "drive" not in row.note.text()
    assert row.note.objectName() == "errorText"

    lookups.error, lookups.size = None, 0
    row.look_up()
    _wait(lambda: row.note.text() == "Version 44  ·  size unknown")


def test_the_context_menu_offers_the_lookup(make_view, lookups):
    view = make_view()
    row = view.rows["arch"]
    menu = row.build_menu()
    assert [a.text() for a in menu.actions()] == ["Look Up Version and Size"]
    menu.actions()[0].trigger()
    _wait(lambda: row.note.text().startswith("Version 44"))

    row.set_downloading(row.current_flavor())
    assert not row.build_menu().actions()[0].isEnabled()


# --------------------------------------------------------- on this drive

def test_a_copy_on_the_drive_is_adopted_instead_of_downloaded(make_view):
    adopted, installed = [], []
    view = make_view(
        on_install=lambda r, f: installed.append((r.key, f)),
        on_drive_lookup=lambda k: {"standard": "ISOs/arch.iso"} if k == "arch" else {},
        on_adopt=lambda r, f: adopted.append((r.key, f)))
    row = view.rows["arch"]
    assert row.btn.text() == "Adopt"
    assert row.note.text() == "On this drive: ISOs/arch.iso"

    row.btn.click()
    assert adopted == [("arch", "standard")] and not installed
    menu = row.build_menu()
    next(a for a in menu.actions() if a.text() == "Download").trigger()
    assert installed == [("arch", "standard")]

    view.installed_lookup = lambda k: {"standard"} if k == "arch" else set()
    view.refresh_installed()
    assert not row.badge.isHidden() and row.btn.isHidden()
    assert not row.btn.toolTip()


def test_a_lookup_leaves_the_copy_on_the_drive_in_sight(make_view, lookups):
    path = "/".join(["a-folder-with-a-long-name"] * 6) + "/arch.iso"
    view = make_view(on_drive_lookup=lambda k: {"standard": path} if k == "arch" else {},
                     on_adopt=lambda r, f: None, free_bytes=lambda: 0)
    row = view.rows["arch"]
    assert QLabel.text(row.note).endswith("arch.iso"), "a path is cut in its middle"
    row.look_up()
    _wait(lambda: row.note.text()
          == f"Current version 44  ·  2.6 GB\nOn this drive: {path}")
    answer, copy = QLabel.text(row.note).split("\n")
    assert answer == "Current version 44  ·  2.6 GB"
    assert copy.startswith("On this drive: ") and copy.endswith("arch.iso") and "…" in copy
    assert row.note.objectName() == "rowMeta", "adopting needs no room"
    assert path in row.btn.toolTip(), "also while the line says something else"
    row.set_downloading("standard")
    assert not row.btn.toolTip(), "the button is Cancel now"


def test_an_edition_adopted_from_a_search_stays_on_its_row(make_view):
    view = make_view(on_drive_lookup=lambda k: {"kubuntu": "k.iso"} if k == "ubuntu" else {},
                     on_adopt=lambda r, f: None)
    row = view.rows["ubuntu"]
    view.search.setText("kubuntu")
    row.btn.click()
    view.search.setText("")
    assert row.combo.currentText() == "Kubuntu"


def test_a_copy_nothing_can_adopt_leaves_download(make_view):
    view = make_view(on_drive_lookup=lambda k: {"standard": "arch.iso"} if k == "arch" else {})
    assert view.rows["arch"].btn.text() == "Download"


def test_installed_editions_are_marked_and_counted(make_view):
    view = make_view()
    row = view.rows["debian"]
    second, third = row.flavors[1].id, row.flavors[2].id
    view.installed_lookup = lambda k: {second, third} if k == "debian" else set()
    view.refresh_installed()
    assert row.note.text() == f"2 of {len(row.flavors)} editions downloaded"

    def marked(i):
        image = row.combo.itemIcon(i).pixmap(14, 14).toImage()
        return any(image.pixelColor(x, y).alpha() for x in range(image.width())
                   for y in range(image.height()))
    assert [marked(i) for i in range(4)] == [False, True, True, False]


def test_the_mark_is_in_the_list_not_in_the_closed_selector(make_view):
    combo = make_view().rows["debian"].combo
    combo.resize(300, combo.height())
    before = combo.grab().toImage()
    combo.set_installed({combo.itemData(0)})
    combo.resize(300, combo.height())
    assert combo.grab().toImage() == before


def test_the_marks_take_the_new_themes_colour(make_view):
    view = make_view()
    combo = view.rows["debian"].combo
    combo.set_installed({combo.itemData(0)})
    theme_manager.set_theme("Clean Light")
    view.setStyleSheet(generate_stylesheet(theme_manager.current))
    _spin()
    assert combo._mark_colour == THEMES["Clean Light"].success_fg


def test_the_drive_filter_lists_what_is_there(make_view):
    view = make_view(
        installed_lookup=lambda k: {"standard"} if k == "arch" else set(),
        on_drive_lookup=lambda k: {"netinst": "d.iso"} if k == "debian" else {})
    assert list(view._chips)[:2] == ["All", ON_DRIVE]
    view._chips[ON_DRIVE].click()
    assert _shown(view) == {"arch", "debian"}

    view.installed_lookup = lambda k: set()
    view.on_drive_lookup = lambda k: {}
    view.refresh_installed()
    assert not _shown(view)
    view.empty.btn.click()
    assert len(_shown(view)) == len(view.rows)


# --------------------------------------------------------------- selector

def test_the_wheel_scrolls_past_a_selector(make_view):
    view = make_view()
    combo = view.rows["almalinux"].combo
    where = QPointF(combo.rect().center())
    QApplication.sendEvent(combo, QWheelEvent(
        where, combo.mapToGlobal(where), QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    assert combo.currentIndex() == 0
    # Qt hands the focus over before the event, and then the next key typed
    # would change the edition. It does so only for the window system's events.
    assert combo.focusPolicy() == Qt.FocusPolicy.StrongFocus


# ---------------------------------------------------------- accessibility

def test_a_rows_controls_say_what_they_act_on(make_view):
    view = make_view()
    row = view.rows["debian"]
    row.combo.setCurrentIndex(row.combo.findText("Live Xfce"))
    assert row.btn.accessibleName() == "Download Debian Live Xfce"
    assert row.combo.accessibleName() == "Edition of Debian"
    row.set_downloading(row.current_flavor())
    assert row.btn.accessibleName() == "Cancel Debian Live Xfce"
    assert row.progress.accessibleName() == "Progress of Debian Live Xfce"
    assert view.search.accessibleName() == "Search the catalog"


def test_names_follow_a_new_title_and_a_new_label(qapp):
    row = Row()
    row.title.setText("Fedora")
    btn = make_button("Menu Name…", "quiet")
    row.add_action(btn)
    row.show()
    assert btn.accessibleName() == "Menu Name Fedora"
    btn.setText("Dismiss")
    row.title.setText("Arch")
    assert btn.accessibleName() == "Dismiss Arch"
    row.close()


def test_the_drive_map_and_the_capacity_bar_can_be_read(qapp):
    drive_map = DriveMap()
    drive_map.set_isos([("a", "arch", "Arch", GIB), ("b", "debian", "Debian", 2 * GIB)])
    drive_map.set_drive(58, 37.3)
    assert drive_map.accessibleDescription().startswith("3.0 GB in 2 ISOs, ")
    assert drive_map.accessibleDescription().endswith("37.3 GB free of 58 GB")
    bar = CapacityBar()
    bar.set_used_fraction(0.63, 0.05)
    assert bar.accessibleName() == "63% of the drive used, 5% reserved for downloads"


def test_return_presses_a_focused_button(qapp):
    pressed = []
    btn = make_button("Go", "ghost", lambda: pressed.append(1))
    btn.show()
    QTest.keyClick(btn, Qt.Key.Key_Return)
    assert pressed == [1]
    btn.close()


def test_holding_return_presses_a_button_once(make_view):
    """Download turns into Cancel under the finger."""
    log = []
    view = make_view(
        on_install=lambda r, f: (log.append("install"), view.on_download_started(r.key, f)),
        on_cancel=lambda r, f: log.append("cancel"))
    btn = view.rows["arch"].btn
    for repeated in (False, True, True):
        QApplication.sendEvent(btn, QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier,
            "\r", repeated))
    assert log == ["install"]


@pytest.mark.parametrize("name", list(THEMES))
def test_focus_shows_on_the_checked_chip(qapp, name):
    host = QWidget()
    layout = QVBoxLayout(host)
    other, chip = QPushButton("Other"), QPushButton("All")
    layout.addWidget(other)
    layout.addWidget(chip)
    chip.setObjectName("filterChip")
    chip.setCheckable(True)
    chip.setChecked(True)
    host.setStyleSheet(generate_stylesheet(THEMES[name]))
    host.show()

    def edge(focused):
        focused.setFocus()
        _spin()
        image = chip.grab().toImage()
        return [image.pixelColor(image.width() // 2, y).name() for y in (0, 1)]

    size = chip.sizeHint()
    assert edge(other)[1] != THEMES[name].text_primary.lower()
    assert edge(chip) == [THEMES[name].text_primary.lower()] * 2
    assert chip.sizeHint() == size, "the chips would shift"
    host.close()


# -------------------------------------------------------------- drive map

def test_pressing_an_isos_block_names_it(qapp):
    drive_map = DriveMap()
    drive_map.resize(600, drive_map.sizeHint().height())
    drive_map.set_isos([("a::", "arch", "Arch", 20 * GIB), ("b::", "debian", "Debian", 20 * GIB)])
    drive_map.set_drive(60, 10)
    drive_map.show()
    drive_map.grab()        # the blocks are where they were last painted
    clicked = []
    drive_map.clicked.connect(clicked.append)
    for x in (100, 300, 450, 590):      # both ISOs, other files, free space
        QTest.mouseClick(drive_map, Qt.MouseButton.LeftButton, pos=QPoint(x, 10))
    assert clicked == ["a::", "b::"]

    def cursor(x):
        # Not by QTest.mouseMove(), which another window left at that place
        # by an earlier test can take.
        at = QPointF(x, 10)
        QApplication.sendEvent(drive_map, QMouseEvent(
            QEvent.Type.MouseMove, at, drive_map.mapToGlobal(at), Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        return drive_map.cursor().shape()
    assert cursor(100) == Qt.CursorShape.PointingHandCursor
    assert cursor(590) == Qt.CursorShape.ArrowCursor, "free space does nothing"
    drive_map.clicked.disconnect()
    assert cursor(100) == Qt.CursorShape.ArrowCursor, "nor does a click nobody hears"
    drive_map.close()


# -------------------------------------------------------- adoption dialog

@pytest.fixture
def adoption(qapp):
    path = "/".join(["a-folder-with-a-long-name"] * 12) + "/debian-13.4.0-amd64-netinst.iso"
    image = UnmanagedImage(path, GIB, IsoIdentity("debian", "netinst", "13.4.0"), False, "")
    dialog = AdoptDialog([image], {image.ventoy_path: "Debian Net Install"})
    dialog.setStyleSheet(generate_stylesheet(theme_manager.current))
    dialog.show()
    _spin()
    yield dialog
    dialog.close()


def test_a_deep_folder_leaves_the_answers_in_reach(adoption):
    row = adoption.rows[0]
    for btn in (row.btn_adopt, row.btn_exclude):
        assert btn.mapTo(adoption, btn.rect().topRight()).x() < adoption.width()
        assert not btn.visibleRegion().isEmpty()
    assert row.meta.toolTip().endswith("debian-13.4.0-amd64-netinst.iso")
    assert row.btn_exclude.accessibleName() == "Leave alone Debian Net Install"


def test_return_applies_the_adoption_dialog(adoption):
    row = adoption.rows[0]
    assert adoption.focusWidget() is adoption.btn_apply
    row.btn_adopt.setFocus()
    QTest.keyClick(row.btn_adopt, Qt.Key.Key_Return)
    assert not row.btn_adopt.isChecked()
    assert adoption.result() == AdoptDialog.DialogCode.Accepted


def test_return_on_cancel_discards_the_answers(adoption):
    adoption.rows[0].btn_adopt.setChecked(True)
    adoption.btn_cancel.setFocus()
    QTest.keyClick(adoption.btn_cancel, Qt.Key.Key_Return)
    assert not adoption.isVisible()
    assert adoption.result() == AdoptDialog.DialogCode.Rejected


def test_return_on_adopt_all_leaves_the_dialog_open(adoption):
    adoption.btn_all.setFocus()
    QTest.keyClick(adoption.btn_all, Qt.Key.Key_Return)
    assert adoption.isVisible()
    assert adoption.rows[0].btn_adopt.isChecked()
