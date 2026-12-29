"""What an update may replace, and when."""
import os
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from src.core import downloader
from src.core.definitions import registry
from src.core.recipe_base import DownloadInfo, ScrapeError
from src.ui.transfers import Transfers
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, ARCH_NAME, DEBIAN, DEBIAN_ISO, NEW_ARCH_ISO, asked, found_again, installed,
    land, new_task, open_workspace, press_update, run_update, told)

# Before the fixture that keeps it from running.
WORKER = Transfers._worker_fetch_and_start_download
NEW_DEBIAN_ISO = "debian-13.4.0-amd64-netinst.iso"


@pytest.fixture
def space(monkeypatch):
    """The free bytes on the drive before what running transfers have claimed."""
    import src.ui.transfers as transfers
    space = SimpleNamespace(free=800)
    monkeypatch.setattr(transfers, "free_for_download",
                        lambda folder: space.free - downloader.reserved_bytes())
    return space


def _ask_for_room(ws, ck, task, needed=1500):
    from src.ui.transfers import SpacePlan
    lib = ws.library
    task.needed_bytes = needed
    lib._on_space_slot(ck, lib._download_tokens[ck], task, SpacePlan(needed, 0, "", 0))
    if ck in lib._agreed:
        found_again(ws, ck, task)


def test_going_back_to_the_window_keeps_the_row_of_an_update_without_its_old_iso(
        installed, asked, space, tmp_path):
    """Regression: the row, its progress and its Cancel vanished, because the
    inventory was read again and the file was not there."""
    from PySide6.QtCore import Qt
    lib = installed.library
    asked.answer = True
    card, task = press_update(installed), new_task(installed)
    _ask_for_room(installed, ARCH, task)
    assert not (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()

    lib._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert lib.cards[ARCH] is card and card.is_downloading
    assert [(iso[0], iso[3]) for iso in lib.drive_map._isos] == [(ARCH, 0), (DEBIAN, 1000)], \
        "the map still draws the ISO that was deleted"

    land(installed, ARCH, task)
    assert lib.cards[ARCH].item.version == "2026.10.01"
    assert lib._reclaimed == set() and lib.inventory_mgr.awaiting == set()


def test_the_second_old_iso_stays_when_the_first_update_took_the_room(
        installed, asked, space, tmp_path):
    """Regression: both plans were made before either transfer had claimed
    its bytes, and both old ISOs were deleted for one update that fitted."""
    asked.answer = True
    space.free = 900
    for ck, task in ((ARCH, new_task(installed)),
                     (DEBIAN, new_task(installed, NEW_DEBIAN_ISO, "13.4.0", "debian", "netinst"))):
        press_update(installed, ck, "13.4.0" if ck == DEBIAN else "2026.10.01")
        _ask_for_room(installed, ck, task, needed=1900)
        space.free += 1000 if not (tmp_path / "Managed_ISOs" / ARCH_ISO).exists() else 0

    assert len(asked) == 1, "asked about room that is not there"
    assert (tmp_path / "Managed_ISOs" / DEBIAN_ISO).exists()
    assert "Not enough space" in installed.library.cards[DEBIAN].meta.text()
    assert installed.library.cards[ARCH].is_downloading


def test_nothing_is_deleted_when_the_room_went_while_the_question_stood(
        installed, monkeypatch, space, tmp_path):
    lib = installed.library

    def answer(item, plan):
        space.free = 100            # somebody copied a file onto the drive
        return True
    monkeypatch.setattr(lib, "_ask_reclaim", answer)
    press_update(installed)
    _ask_for_room(installed, ARCH, new_task(installed))
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()
    assert "Not enough space" in lib.cards[ARCH].meta.text()


def test_nothing_is_deleted_when_the_room_came_while_the_question_stood(
        installed, monkeypatch, space, tmp_path):
    lib = installed.library

    def answer(item, plan):
        space.free = 9000
        return True
    monkeypatch.setattr(lib, "_ask_reclaim", answer)
    press_update(installed)
    _ask_for_room(installed, ARCH, new_task(installed))
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()
    assert lib.cards[ARCH].is_downloading


@pytest.mark.parametrize("ended", ["cancelled", "left"])
def test_nothing_is_deleted_for_a_transfer_that_ended_while_the_question_stood(
        installed, monkeypatch, space, tmp_path, ended):
    lib = installed.library
    task = new_task(installed)

    def answer(item, plan):
        if ended == "left":
            lib.shutdown()              # the session ends under the question
        else:
            lib._cancel_download(ARCH)
        return True
    monkeypatch.setattr(lib, "_ask_reclaim", answer)
    press_update(installed)
    _ask_for_room(installed, ARCH, task)
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()
    assert not hasattr(task, "callbacks")


def test_what_waited_behind_a_question_is_not_asked_once_the_drive_is_left(
        installed):
    lib = installed.library

    def shut_down():
        lib._ask_in_turn(lambda: pytest.fail("asked for a view nobody sees"))
        lib.shutdown()
    lib._ask_in_turn(shut_down)


@pytest.mark.parametrize("no", ["", "Keep It"])
def test_escape_is_the_harmless_answer(qtbot, monkeypatch, no):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox, QWidget
    from src.ui import questions
    seen = []

    def escape(box):
        box.show()
        seen.append(box.escapeButton().text().replace("&", ""))
        QTest.keyClick(box, Qt.Key.Key_Escape)
        # macOS shows the button being pressed first.
        qtbot.waitUntil(lambda: not box.isVisible())
    monkeypatch.setattr(QMessageBox, "exec", escape)
    parent = QWidget()
    assert questions.ask(parent, "Title", "Delete it?", "", "Delete", no) is False
    assert seen == [no or "Cancel"]


def test_one_question_about_space_at_a_time(installed, monkeypatch, space):
    lib = installed.library
    space.free = 600
    open_now, most, names = [], [], []
    press_update(installed)
    press_update(installed, DEBIAN, "13.4.0")
    second = new_task(installed, NEW_DEBIAN_ISO, "13.4.0", "debian", "netinst")

    def answer(item, plan):
        open_now.append(item)
        most.append(len(open_now))
        names.append(item.display_name)
        if len(names) == 1:
            _ask_for_room(installed, DEBIAN, second)    # arrives meanwhile
        open_now.pop()
        return False
    monkeypatch.setattr(lib, "_ask_reclaim", answer)
    _ask_for_room(installed, ARCH, new_task(installed))
    assert names == [ARCH_NAME, "Debian Net Install"]
    assert most == [1, 1]


def test_an_accepted_transfer_claims_its_room_at_once(installed, space):
    space.free = 5000
    press_update(installed)
    task = new_task(installed)
    task.needed_bytes = 1500
    installed.library._on_ready_slot(ARCH, installed.library._download_tokens[ARCH], task)
    assert downloader.reserved_bytes() == 1500
    assert installed.library.free_bytes() == 3500


def test_a_transfer_planned_before_another_took_the_room_is_planned_again(installed, asked, space):
    space.free = 100
    press_update(installed)
    task = new_task(installed)
    task.needed_bytes = 1050
    installed.library._on_ready_slot(ARCH, installed.library._download_tokens[ARCH], task)
    assert len(asked) == 1 and "Delete Old ISO and Download" in asked[0]


def test_an_old_iso_that_cannot_be_deleted_stops_the_update(installed, asked, space, monkeypatch):
    lib = installed.library
    asked.answer = True
    monkeypatch.setattr(lib.inventory_mgr, "make_room", lambda ck: "Could not delete it: in use.")
    press_update(installed)
    task = new_task(installed)
    _ask_for_room(installed, ARCH, task)
    assert lib.cards[ARCH].meta.text() == "Could not delete it: in use."
    assert not hasattr(task, "callbacks") and lib._reclaimed == set()


def test_no_room_is_offered_for_what_the_drive_cannot_hold(installed, monkeypatch, space):
    import src.ui.transfers as transfers
    monkeypatch.setattr(transfers, "probe_size", lambda url, session=None: 5 * 1024 ** 3)
    monkeypatch.setattr(transfers, "too_large_for", lambda folder, size: "FAT32 cannot hold it.")
    assert installed.library._space_plan(ARCH, new_task(installed)) == "FAT32 cannot hold it."


# ------------------------------------------------------- what is replaced

def test_only_the_file_there_at_the_start_is_replaced(open_workspace, told, tmp_path):
    """Regression: an older ISO adopted while the new one was downloading was
    taken for the one it replaces, and deleted."""
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir()
    ws = open_workspace()
    lib = ws.library
    lib._on_catalog_install_request(registry().get_recipe("arch"), "standard")
    task = new_task(ws)
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)

    (managed / ARCH_ISO).write_bytes(b"old")
    lib.refresh_installed_list()
    lib.unmanaged_rows[f"/Managed_ISOs/{ARCH_ISO}"].btn_adopt.click()
    [(title, text)] = told
    assert title == "Could not adopt" and f"download of {ARCH_NAME} is not finished" in text
    assert lib.cards == {}

    # However it got into the list all the same.
    [image] = [i for i in lib.listing.images if i.filename == ARCH_ISO]
    assert lib.inventory_mgr.adopt(image, "Arch Linux") == ""
    land(ws, ARCH, task)
    assert (managed / ARCH_ISO).exists()
    assert {c.item.version for c in lib.cards.values()} == {"2026.09.01", "2026.10.01"}


def test_the_digest_and_what_it_is_are_recorded(installed):
    _, task = run_update(installed)
    task.digest = "a" * 64
    land(installed, ARCH, task)
    assert installed.library.inventory_mgr.items[ARCH].digest == "a" * 64


def test_an_image_that_cannot_be_recorded_is_not_called_updated(installed, monkeypatch):
    lib = installed.library
    card, task = run_update(installed)
    monkeypatch.setattr(lib.inventory_mgr, "add_or_update", lambda **kw: "The drive is gone.")
    land(installed, ARCH, task)
    assert card.meta.text() == "The drive is gone." and not card.is_downloading


def test_a_cancel_that_comes_too_late_is_an_update(installed, tmp_path):
    lib = installed.library
    card, task = run_update(installed)
    task._placed = True
    card.btn_cancel.click()
    assert card.is_downloading, "given up although the image is there"
    land(installed, ARCH, task)
    assert card.item.version == "2026.10.01" and lib.active_tasks == {}


def _ends(task, success=True, data=b"new"):
    """The transfer's thread reports its end."""
    if success:
        with open(task.dest_path, "wb") as f:
            f.write(data)
    task.callbacks["completion_callback"](success, "Success" if success else "Cancelled by user")


def test_an_image_that_landed_after_its_cancel_is_recorded(installed, tmp_path):
    """Regression: a cancel during the final rename dropped the row, and the
    new ISO stayed on the drive beside the old one, unknown to VEIM."""
    lib = installed.library
    card, task = run_update(installed)
    task.digest = "a" * 64
    card.btn_cancel.click()
    assert not card.is_downloading
    _ends(task)
    item = lib.inventory_mgr.items[ARCH]
    assert (item.filename, item.digest) == (NEW_ARCH_ISO, "a" * 64)
    assert card.item is item and card.is_up_to_date
    assert not (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()


@pytest.mark.parametrize("started", [False, True])
def test_a_second_attempt_ends_with_what_the_first_one_brought(installed, started):
    """Regression: the row said "Updated" for the old ISO."""
    lib = installed.library
    card, first = run_update(installed)
    card.btn_cancel.click()
    card.btn_update.click()
    token, second = lib._download_tokens[ARCH], new_task(installed)
    if started:
        lib._on_ready_slot(ARCH, token, second)
    _ends(first)
    assert card.item.version == "2026.10.01" and "Updated" in card.meta.text()
    assert lib.active_tasks == {} and not card.is_downloading
    if started:
        assert second.is_cancelled
        _ends(second, success=False)
    else:
        lib._on_ready_slot(ARCH, token, second)
        assert not hasattr(second, "callbacks"), "fetched again"
    assert "Updated" in card.meta.text() and lib._threads == {}


def test_the_end_of_a_cancelled_transfer_is_not_that_of_the_next(installed):
    lib = installed.library
    card, first = run_update(installed)
    card.btn_cancel.click()
    _, second = run_update(installed)
    _ends(first, success=False)
    assert card.is_downloading and lib.active_tasks == {ARCH: second}


def test_a_late_image_that_cannot_be_recorded_is_said(installed, monkeypatch):
    manager = installed.library.inventory_mgr
    card, task = run_update(installed)
    card.btn_cancel.click()
    monkeypatch.setattr(manager, "add_or_update", lambda **kw: manager._note("It is locked."))
    _ends(task)
    assert installed.library.notices.text("problem") == "It is locked."


def test_an_update_of_an_iso_that_is_gone_is_a_download(installed, tmp_path):
    lib = installed.library
    os.remove(tmp_path / "Managed_ISOs" / ARCH_ISO)
    press_update(installed)
    assert ARCH not in lib.cards and ARCH in lib.download_cards
    lib._refresh_rows()
    assert ARCH in lib.download_cards


# ------------------------------------------------------- the worker

class _Recipe:
    key, name = "arch", "Arch Linux"

    def __init__(self, version="2026.10.01", error=None):
        self.version, self.error = version, error

    def fetch_download_info(self, flavor_id):
        if self.error:
            raise self.error
        return DownloadInfo(version=self.version, url="https://example.invalid/new.iso",
                            filename=NEW_ARCH_ISO, sha256="")


@pytest.fixture
def work(installed, monkeypatch, qapp):
    """Runs the real worker, on this thread, for the update of Arch."""
    import src.ui.transfers as transfers
    monkeypatch.setattr(transfers, "probe_size", lambda url, session=None: 0)
    monkeypatch.setattr(transfers.DownloadTask, "start_async", lambda self, **kw: None)
    worker = WORKER.__get__(installed.library)

    def run(recipe):
        card = press_update(installed)
        worker(recipe, "standard", "Standard", "Arch Linux", ARCH,
               installed.library._download_tokens[ARCH])
        qapp.processEvents()
        return card
    return run


@pytest.mark.parametrize("version, says", [
    ("2026.08.01", "older than the 2026.09.01 on the drive"),
    ("2026.09.01", "on the drive already"),
])
def test_an_update_never_installs_what_is_not_newer(work, installed, version, says):
    """The check was answered by one mirror, the download by one behind it."""
    card = work(_Recipe(version))
    assert says in card.meta.text()
    assert installed.library.active_tasks == {}


def test_a_file_veim_does_not_manage_is_in_the_way(installed, tmp_path):
    """Regression: a customised image under the official name was replaced
    without a word."""
    theirs = tmp_path / "Managed_ISOs" / NEW_ARCH_ISO
    theirs.write_bytes(b"theirs")
    card, task = run_update(installed)
    assert not card.is_downloading and not hasattr(task, "callbacks")
    assert NEW_ARCH_ISO in card.meta.text() and "not replaced" in card.meta.text()
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists() and theirs.read_bytes() == b"theirs"


@pytest.mark.parametrize("filename, may", [(NEW_ARCH_ISO, False), (ARCH_ISO, True)])
def test_only_what_veim_manages_is_written_over(installed, filename, may):
    installed.library._again.add(ARCH)
    _, task = run_update(installed, filename=filename)
    assert task.overwrites is may


def test_the_partial_file_can_be_named(work, installed, tmp_path):
    work(_Recipe())
    task = installed.library.active_tasks[ARCH]
    assert task.about == {"key": "arch", "flavor_id": "standard", "display_name": "Arch Linux",
                          "version": "2026.10.01", "replaces": ARCH_ISO}


def test_nothing_is_created_on_the_drive_before_the_transfer(work, installed, monkeypatch,
                                                             tmp_path):
    real = os.makedirs

    def makedirs(path, *a, **kw):
        assert not str(path).startswith(str(tmp_path)), "created a folder"
        real(path, *a, **kw)
    monkeypatch.setattr(os, "makedirs", makedirs)
    work(_Recipe())


@pytest.mark.parametrize("error, says", [
    (ScrapeError("arch", "the page lists no image"), "the page lists no image"),
    (KeyError("version"), "Could not read the project's download page."),
])
def test_why_a_release_was_not_found_is_said_in_words(work, error, says):
    text = work(_Recipe(error=error)).meta.text()
    assert says in text and "KeyError" not in text
    assert text.count("Couldn't find a current release") <= 1


# ----------------------------------------------- gone from the catalog

def test_an_edition_the_catalog_dropped_is_left_as_it_is(installed, monkeypatch, tmp_path):
    lib = installed.library
    card = lib.cards[DEBIAN]
    card.set_status_result("13.4.0", "")
    recipe = registry().get_recipe("debian")
    monkeypatch.setattr(type(recipe), "get_flavors",
                        lambda self: [f for f in FLAVORS if f.id != "netinst"])
    lib._refresh_rows()

    assert "No longer in the catalog" in card.meta.text()
    assert card.meta.objectName() == "rowMeta" and card.status.isHidden()
    assert card.btn_check.isHidden() and card.btn_update.isHidden()
    lib._handle_single_download(card.item, card)
    assert lib.active_tasks == {}, "its recipe would answer with another edition"


FLAVORS = registry().get_recipe("debian").get_flavors()
