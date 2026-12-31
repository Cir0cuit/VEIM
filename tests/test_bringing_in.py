"""Files from this computer onto the drive: dropped, or picked with Add File."""
import json
import os
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent

from src.core import downloader
from src.core.definitions import registry
from src.core.inventory import InventoryManager
from src.ui import bringing_in
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, ARCH_NAME, asked, installed, land, new_task, open_workspace, run_update, told)

FEDORA_ISO = "Fedora-Workstation-Live-44-1.7.x86_64.iso"
FEDORA = "fedora::workstation"
WINDOWS_ISO = "Win7_Pro_SP1_English_x64.iso"


IMAGE = b"\0" * 32769 + b"CD001" + b"image " * 5000


@pytest.fixture
def here(tmp_path_factory):
    """A folder on this computer, and make(name) for a file in it."""
    folder = tmp_path_factory.mktemp("Downloads")

    def make(name, data=IMAGE):
        (folder / name).write_bytes(data)
        return str(folder / name)
    return make


def until_quiet(qapp, lib):
    deadline = time.monotonic() + 20
    while (lib.active_tasks or lib._threads) and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    assert not lib.active_tasks and not lib._threads
    while lib.listing._scan is not None and time.monotonic() < deadline:
        qapp.processEvents()


def held_copies(monkeypatch):
    """Copies that start and get nowhere."""
    monkeypatch.setattr(downloader.CopyTask, "start_async", lambda self, **kw: self.done.set())


def drop(ws, paths, actions=Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, wanted=None,
         keys=Qt.KeyboardModifier.NoModifier):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
    ws.dragged = mime           # the events point to it for as long as they are looked at
    button = Qt.MouseButton.LeftButton
    enter = QDragEnterEvent(QPoint(400, 300), actions, mime, button, keys)
    ws.dragEnterEvent(enter)
    shown = ws._drop_page.isVisible()
    event = QDropEvent(QPointF(400, 300), actions, mime, button, keys)
    event.setDropAction(wanted or Qt.DropAction.MoveAction)
    ws.dropEvent(event)
    return enter, shown, event


# ------------------------------------------------------------- onto the drive

def test_an_official_iso_is_copied_into_the_list(installed, here, qapp, tmp_path, told):
    ws, lib = installed, installed.library
    source = here(FEDORA_ISO)
    lib.add_files([source])
    card = lib.download_cards[next(iter(lib.active_tasks))]
    assert card.title.fullText().startswith("Fedora Workstation") and card.btn_pause.isHidden()
    until_quiet(qapp, lib)

    item = InventoryManager(str(tmp_path)).items[FEDORA]
    assert (item.filename, item.version) == (FEDORA_ISO, "44")
    assert item.digest == downloader.sha256_of(source) and not item.sha256 and not item.url
    copied = tmp_path / "Managed_ISOs" / FEDORA_ISO
    assert copied.read_bytes() == open(source, "rb").read()
    assert lib.cards[FEDORA].isVisible() and not lib.download_cards
    assert lib.subtitle.text() == "1 file copied to the drive"
    assert told == [] and "Downloaded" in ws.catalog.rows["fedora"].badge.text()


def test_that_it_was_copied_says_nothing_about_updates(installed, here, qapp):
    lib = installed.library
    lib.add_files([here(FEDORA_ISO)])
    until_quiet(qapp, lib)
    assert (("fedora", "workstation") not in lib._found
            and not lib.cards[FEDORA].is_up_to_date), "an old file passed for the newest release"


def test_anything_else_goes_to_the_drive_root(installed, here, qapp, tmp_path, told):
    lib = installed.library
    lib.add_files([here(WINDOWS_ISO), here("memtest.EFI")])
    until_quiet(qapp, lib)
    assert (tmp_path / WINDOWS_ISO).exists() and (tmp_path / "memtest.EFI").exists()
    assert set(lib.unmanaged_rows) == {f"/{WINDOWS_ISO}", "/memtest.EFI"}
    assert len(lib.inventory_mgr.items) == 2 and told == []
    assert lib.subtitle.text() == "2 files copied to the drive"


def test_an_older_release_beside_the_one_there_replaces_nothing(installed, here, qapp, tmp_path):
    lib = installed.library
    older = ARCH_ISO.replace("2026.09.01", "2026.07.01")
    lib.add_files([here(older)])
    until_quiet(qapp, lib)
    assert {i.filename for i in lib.inventory_mgr.items.values()} >= {ARCH_ISO, older}
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()


def test_they_wait_their_turn_among_the_downloads(installed, here, monkeypatch):
    held_copies(monkeypatch)
    lib = installed.library
    lib.add_files([here(name) for name in ("a.iso", "b.iso", "c.iso")])
    running, waiting = lib.running_downloads(), lib.queue.waiting
    assert len(running) == 2 and len(waiting) == 1
    assert lib.download_cards[waiting[0]].meta.text() == "Waiting, next in line"
    assert "Copying" in lib.download_cards[running[0]].meta.text() or \
        lib.download_cards[running[0]].meta.text() == "Starting…"
    lib._cancel_download(waiting[0])
    lib._cancel_download(running[0])
    assert len(lib.active_tasks) == len(lib.download_cards) == 1 == len(lib._incoming)


def test_the_row_says_that_it_is_copying(installed, here, monkeypatch):
    held_copies(monkeypatch)
    lib = installed.library
    lib.add_files([here(WINDOWS_ISO)])
    [(ck, task)] = lib.active_tasks.items()
    task.total_bytes, task.downloaded_bytes = 4000, 1000
    lib._on_progress_slot(ck, task)
    assert lib.download_cards[ck].meta.text().startswith("Copying  ·  25%")
    assert installed.sidebar.downloads.isVisible()
    task.total_bytes = 0
    lib.queue.progressed.emit()
    assert installed.sidebar.downloads.label.text() == "Copying"


# --------------------------------------------------------------- what is not

def test_what_cannot_be_copied_is_said_together(installed, here, told, tmp_path):
    lib = installed.library
    os.mkdir(here("x.txt") + ".d")
    lib.add_files([here("notes.txt"), here("x.txt") + ".d", here("empty.iso", b""),
                   str(tmp_path / "Managed_ISOs" / ARCH_ISO), here(ARCH_ISO),
                   str(tmp_path / "gone" / "..") + "/../nowhere.iso"])
    [(title, text)] = told
    lines = text.split("\n")
    assert title == "Not copied to the drive" and len(lines) == 6
    assert "notes.txt is not an image Ventoy boots" in lines[0]
    assert "is a folder" in lines[1] and "is empty" in lines[2]
    assert lines[3] == f"{ARCH_ISO} is on this drive already."
    assert f"has a file named {ARCH_ISO} already" in lines[4]
    assert "Could not read nowhere.iso" in lines[5]
    assert not lib.active_tasks and not lib.download_cards
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).read_bytes() == b"x" * 1000


def test_what_only_has_the_name_of_an_official_iso_is_refused(installed, here, told):
    lib, page = installed.library, b"<html>please log in</html>"
    lib.add_files([here(FEDORA_ISO, page), here(WINDOWS_ISO, page)])
    assert told == [("Not copied to the drive",
                     f"{FEDORA_ISO} is not an ISO image, although its name says so.")]
    # Of the other VEIM claims nothing, and Ventoy may know better.
    assert [i.filename for i in lib._incoming.values()] == [WINDOWS_ISO]


def test_the_same_drive_under_another_path_is_this_drive(tmp_path, monkeypatch):
    (tmp_path / "drive").mkdir()
    (tmp_path / "elsewhere.iso").write_bytes(b"x")
    drive, path = str(tmp_path / "drive"), str(tmp_path / "elsewhere.iso")
    assert not bringing_in.is_on(drive, path)
    monkeypatch.setattr(bringing_in.os.path, "ismount", lambda p: True)
    assert bringing_in.is_on(drive, path), "one volume, mounted twice"


def test_a_name_that_came_onto_the_drive_while_it_waited_is_left_alone(
        installed, here, monkeypatch, tmp_path):
    held_copies(monkeypatch)
    lib = installed.library
    lib.add_files([here(name) for name in ("a.iso", "b.iso", "c.iso")])
    (tmp_path / "c.iso").write_bytes(b"theirs")
    third = lib.queue.waiting[0]
    lib._cancel_download(lib.running_downloads()[0])
    card = lib.download_cards[third]
    assert third not in lib.active_tasks and "not replaced" in card.meta.text()
    assert (tmp_path / "c.iso").read_bytes() == b"theirs"

    (tmp_path / "c.iso").unlink()
    card.btn_start.click()
    assert third in lib.active_tasks and lib.download_cards[third] is not card


def test_the_same_file_twice_is_copied_once(installed, here, monkeypatch, told):
    held_copies(monkeypatch)
    lib = installed.library
    lib.add_files([here("a.iso"), here("a.iso")])
    assert len(lib.active_tasks) == 1 and "being copied already" in told[0][1]


def test_an_edition_on_its_way_is_not_copied_beside_it(installed, here, told):
    lib = installed.library
    newer = ARCH_ISO.replace("2026.09.01", "2026.12.01")
    run_update(installed)
    lib.add_files([here(newer)])
    assert f"{ARCH_NAME} is being downloaded" in told[-1][1] and len(lib.active_tasks) == 1
    lib._pause_download(ARCH)
    lib.add_files([here(newer)])
    assert len(told) == 2 and not lib.active_tasks


def test_too_large_for_the_drive(installed, here, monkeypatch):
    lib = installed.library
    monkeypatch.setattr("src.ui.transfers.free_for_download", lambda path: 100)
    lib.add_files([here(WINDOWS_ISO)])
    [card] = lib.download_cards.values()
    assert "Not enough space" in card.meta.text() and "kept" not in card.meta.text()
    assert not card.btn_start.isHidden() and not lib.active_tasks


def test_the_drive_is_not_ejected_under_a_copy(installed, here, monkeypatch):
    held_copies(monkeypatch)
    installed._can_eject = True
    installed.refresh_drive()
    button, lib = installed.sidebar.btn_eject, installed.library
    lib.add_files([here(WINDOWS_ISO)])
    assert not button.isEnabled()
    lib._on_error_slot(next(iter(lib.active_tasks)), "It broke.")
    assert button.isEnabled()


def test_a_failed_copy_does_not_speak_for_the_download_beside_it(installed, here, monkeypatch,
                                                                 tmp_path):
    held_copies(monkeypatch)
    lib = installed.library
    part = tmp_path / "Managed_ISOs" / f"{FEDORA_ISO}.part"
    part.write_bytes(b"x" * 100)
    os.utime(part, (1.7e9, 1.7e9))
    lib.add_files([here(FEDORA_ISO)])
    [ck] = lib.active_tasks
    lib._on_error_slot(ck, "It broke.")
    assert lib.download_cards[ck].meta.text() == "It broke."


def test_nothing_is_added_to_a_drive_whose_list_cannot_be_read(installed, here, told, tmp_path):
    (tmp_path / "Managed_ISOs" / "veim_inventory.json").write_text("{", encoding="utf-8")
    installed.library.add_files([here(FEDORA_ISO)])
    assert "could not be read" in told[0][1] and not installed.library.active_tasks


# ------------------------------------------------------- where Ventoy looks

def settings(tmp_path, data):
    (tmp_path / "ventoy").mkdir(exist_ok=True)
    (tmp_path / "ventoy" / "ventoy.json").write_text(json.dumps(data), encoding="utf-8")


def test_a_drive_whose_isos_are_in_a_folder_of_the_users(open_workspace, here, qapp, tmp_path,
                                                        told):
    (tmp_path / "ISO").mkdir()
    settings(tmp_path, {"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}]})
    lib = open_workspace().library
    lib.add_files([here(FEDORA_ISO), here(WINDOWS_ISO)])
    until_quiet(qapp, lib)
    assert {p.name for p in (tmp_path / "ISO").iterdir()} == {FEDORA_ISO, WINDOWS_ISO}
    assert set(lib.unmanaged_rows) == {f"/ISO/{FEDORA_ISO}", f"/ISO/{WINDOWS_ISO}"}


@pytest.mark.parametrize("control, managed", [
    ({"control_uefi": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}]}, True),
    ({"control": [{"VTOY_MAX_SEARCH_LEVEL": "0"}]}, False)])
def test_an_iso_is_kept_up_to_date_unless_it_boots_only_elsewhere(
        open_workspace, here, qapp, tmp_path, control, managed):
    """With a folder set for UEFI alone it is in no menu from the root either."""
    (tmp_path / "ISO").mkdir()
    settings(tmp_path, control)
    lib = open_workspace().library
    lib.add_files([here(FEDORA_ISO)])
    until_quiet(qapp, lib)
    assert (FEDORA in lib.cards) is managed
    assert (tmp_path / FEDORA_ISO).exists() is not managed


def test_a_folder_of_the_users_that_is_not_there(open_workspace, here, qapp, tmp_path):
    settings(tmp_path, {"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}]})
    lib = open_workspace().library
    lib.add_files([here(WINDOWS_ISO)])
    until_quiet(qapp, lib)
    assert (tmp_path / WINDOWS_ISO).exists() and not (tmp_path / "ISO").exists()


def test_what_goes_to_the_root_is_added_to_the_users_list_too(open_workspace, here, qapp,
                                                             tmp_path, asked):
    settings(tmp_path, {"image_list": ["/other.iso"]})
    lib = open_workspace().library
    asked.answer = True
    lib.add_files([here(WINDOWS_ISO)])
    until_quiet(qapp, lib)
    assert len(asked) == 1
    written = json.loads((tmp_path / "ventoy" / "ventoy.json").read_text(encoding="utf-8"))
    assert written["image_list"] == ["/other.iso", f"/{WINDOWS_ISO}"]


# ---------------------------------------------------------- what is left over

def test_a_copy_cut_off_by_a_crash_can_only_be_discarded(open_workspace, tmp_path):
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir()
    for folder, name in ((tmp_path, WINDOWS_ISO), (managed, FEDORA_ISO)):
        (folder / f"{name}.copy.part").write_bytes(b"x" * 500)
        (folder / f"{name}.copy.meta.part").write_text(json.dumps(
            {"total": 1000, "display_name": name}), encoding="utf-8")
    (tmp_path / "firefox.iso.part").write_bytes(b"x")       # not VEIM's to list
    rows = open_workspace().library.leftovers.rows
    assert len(rows) == 2
    for row in rows.values():
        assert row.meta.text().startswith("Copy interrupted at 50%") and row.btn_resume.isHidden()
    rows[str(tmp_path / f"{WINDOWS_ISO}.copy.part")].btn_discard.click()
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["firefox.iso.part"]
    assert len(rows) == 1


def test_a_copy_pulled_out_with_the_drive_is_listed_once(installed, here, qapp, monkeypatch, tmp_path):
    held_copies(monkeypatch)
    lib = installed.library
    lib.add_files([here(WINDOWS_ISO)])
    [ck] = lib.active_tasks
    (tmp_path / f"{WINDOWS_ISO}.copy.part").write_bytes(b"x" * 500)
    (tmp_path / f"{WINDOWS_ISO}.copy.meta.part").write_text('{"total": 1000}')
    lib._on_error_slot(ck, "The drive was disconnected.")
    lib.refresh_installed_list()
    assert list(lib.download_cards) == [ck] and not lib.leftovers.rows
    lib.download_cards[ck].btn_action.click()       # Dismiss
    until = time.monotonic() + 5
    while not lib.leftovers.rows and time.monotonic() < until:
        qapp.processEvents()        # a thread looks, as long as one is copied
    [row] = lib.leftovers.rows.values()
    assert "Copy interrupted" in row.meta.text() and not lib.download_cards


def test_a_failed_download_of_the_same_file_gives_way(installed, here, qapp, tmp_path):
    lib = installed.library
    part = tmp_path / "Managed_ISOs" / f"{FEDORA_ISO}.part"
    part.write_bytes(b"x" * 100)
    os.utime(part, (1.7e9, 1.7e9))
    lib._on_catalog_install_request(registry().get_recipe("fedora"), "workstation")
    lib._on_error_slot(FEDORA, "The mirror stopped responding.")
    assert "kept" in lib.download_cards[FEDORA].meta.text()

    lib.add_files([here(FEDORA_ISO)])
    until_quiet(qapp, lib)
    assert not lib.download_cards and not lib.leftovers.rows and FEDORA in lib.cards


def test_a_cancelled_copy_leaves_what_a_failed_download_had_kept(installed, here, qapp, tmp_path):
    lib = installed.library
    part = tmp_path / "Managed_ISOs" / f"{FEDORA_ISO}.part"
    part.write_bytes(b"x" * 3_000_000)
    os.utime(part, (1.7e9, 1.7e9))
    lib._on_catalog_install_request(registry().get_recipe("fedora"), "workstation")
    lib._on_error_slot(FEDORA, "The mirror stopped responding.")
    card = lib.download_cards[FEDORA]
    assert card.meta.text() == "The mirror stopped responding. 3 MB kept."

    lib.add_files([here(FEDORA_ISO, IMAGE + b"x" * 60_000_000)])
    [(ck, task)] = lib.active_tasks.items()
    while not task.downloaded_bytes:
        time.sleep(0.001)
    lib._cancel_download(ck)
    until_quiet(qapp, lib)
    assert part.exists() and card.meta.text() == "The mirror stopped responding. 3 MB kept."


# ------------------------------------------------------------------- leaving

@pytest.mark.parametrize("copies, downloads, said", [
    (1, 0, ["1 copy is running.", "the original stays where it is", "[Keep Copying]"]),
    (1, 1, ["1 download and 1 copy are running.", "The download resumes", "[Keep Downloading]"]),
    (2, 0, ["2 copies are running.", "the originals stay where they are"]),
])
def test_leaving_says_what_becomes_of_a_copy(installed, here, monkeypatch, asked, copies,
                                             downloads, said):
    held_copies(monkeypatch)
    if downloads:
        run_update(installed)
    installed.library.add_files([here(f"{n}.iso") for n in range(copies)])
    installed.sidebar.btn_change.click()
    assert len(asked) == 1 and all(part in asked[0] for part in said)
    if not downloads:
        assert "resume" not in asked[0]
    assert installed.left == []


def test_a_copy_that_was_left_leaves_nothing_behind(installed, here, asked, tmp_path):
    asked.answer = True
    installed.library.add_files([here(WINDOWS_ISO, b"x" * 30_000_000)])
    [task] = installed.library._threads
    installed.sidebar.btn_change.click()
    installed.library.wait_until_stopped()
    assert task.done.is_set() and installed.left == [""]
    assert not list(tmp_path.glob("*.part"))


def test_the_round_counts_both(installed, here, qapp, tmp_path):
    lib = installed.library
    _, task = run_update(installed)
    lib.add_files([here(WINDOWS_ISO)])
    while len(lib.active_tasks) > 1:
        qapp.processEvents()
    land(installed, ARCH, task)
    assert lib.subtitle.text() == "1 download and 1 copy finished and written to the drive"


# --------------------------------------------------------------- dropping them

@pytest.mark.parametrize("keys", [Qt.KeyboardModifier.NoModifier,
                                  Qt.KeyboardModifier.ShiftModifier])   # asks for a move
def test_files_dropped_on_the_window(installed, here, qapp, monkeypatch, keys):
    held_copies(monkeypatch)
    ws = installed
    ws.go_to("catalog")
    enter, shown, event = drop(ws, [here(WINDOWS_ISO)], keys=keys)
    assert enter.isAccepted() and shown and ws._drop_page.isHidden()
    # A move would have the file manager delete the original.
    assert enter.dropAction() == event.dropAction() == Qt.DropAction.CopyAction
    assert not ws.library.active_tasks, "the file manager is held up until the drop returns"
    qapp.processEvents()
    assert len(ws.library.active_tasks) == 1 and ws.stack.currentWidget() is ws.library


def test_what_may_only_be_moved_is_not_taken(installed, here, qapp):
    enter, shown, _ = drop(installed, [here(WINDOWS_ISO)], actions=Qt.DropAction.MoveAction)
    qapp.processEvents()
    assert not enter.isAccepted() and not shown and not installed.library.active_tasks


def test_nothing_is_taken_without_the_drive(installed, here, qapp):
    installed.library.set_away(True)
    enter, shown, _ = drop(installed, [here(WINDOWS_ISO)])
    qapp.processEvents()
    assert not enter.isAccepted() and not shown and not installed.library.active_tasks


def test_dragged_across_and_away_again(installed, here):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(here(WINDOWS_ISO))])
    installed.dragEnterEvent(QDragEnterEvent(
        QPoint(1, 1), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    assert installed._drop_page.isVisible()
    installed.dragLeaveEvent(QDragLeaveEvent())
    assert installed._drop_page.isHidden()
    assert not installed.library.filter.acceptDrops() and not installed.catalog.search.acceptDrops()


def test_add_file_in_the_menu(installed, here, monkeypatch):
    held_copies(monkeypatch)
    source = here(WINDOWS_ISO)
    monkeypatch.setattr(type(installed.library), "_ask_files", lambda self: [source])
    menu = installed.library._page_menu()
    next(a for a in menu.actions() if a.text() == "Add File…").trigger()
    assert len(installed.library.active_tasks) == 1
