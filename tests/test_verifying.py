"""Reading ISOs back from the drive: what is compared, and what its row says."""
import hashlib
import os
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from src.core import readback
from src.core.definitions import registry
from src.core.inventory import InventoryManager
from src.core.readback import Unreadable
from src.core.recipe_base import DownloadInfo, ScrapeError
from src.ui import verdicts, verifier
from src.ui.verifier import Job, Verdict, checksum, look_up     # before the suite's own
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, DEBIAN, DEBIAN_ISO, asked, installed, land, new_task, open_workspace,
    press_update, run_update, told)
from tests.test_bringing_in import (  # noqa: F401 - fixture
    FEDORA, FEDORA_ISO, IMAGE, here, until_quiet)
from tests.test_round_of_downloads import WORKER, mirror  # noqa: F401 - fixture

CONTENT = b"x" * 1000       # what `installed` puts into both
DIGEST = hashlib.sha256(CONTENT).hexdigest()


def until(qapp, condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.002)
    assert condition()


def record(ws, ck, **values):
    """Change what the inventory knows about one of them."""
    ws.library.inventory_mgr._change(ck, **values)
    ws.library.refresh_installed_list()
    return ws.library.cards[ck]


def verify(ws, qapp, ck):
    ws.library._verify([ck])
    until(qapp, lambda: not ws.library.verifier.is_busy)
    return ws.library.cards[ck]


def on_drive(ws, ck):
    return InventoryManager(ws.library.drive_path).items[ck]


@pytest.fixture
def gate(monkeypatch):
    """Holds each reading, half way through, until it is let through."""
    gate = SimpleNamespace(open=threading.Event(), reading=threading.Event(), paths=[])

    def slowly(self, size, on_progress):
        gate.paths.append(os.path.basename(self.path))
        on_progress(0.5)
        gate.reading.set()
        while not gate.open.wait(0.01):
            self._go_on()
        return DIGEST
    monkeypatch.setattr(readback.ReadBack, "_digest", slowly)
    monkeypatch.setattr(verifier, "REPORT_SECONDS", 0)
    yield gate
    gate.open.set()


# -------------------------------------------------------------- what is compared

def test_an_iso_as_it_was_downloaded_is_intact(installed, qapp):
    record(installed, ARCH, digest=DIGEST)
    card = verify(installed, qapp, ARCH)

    assert "Intact, verified today" in card.meta.text() and card.status.isHidden()
    assert on_drive(installed, ARCH).verified_at
    assert not card.progress.isVisible() and card.btn_check.isVisible()


def test_changed_bytes_are_damage_and_stay_so(installed, qapp, tmp_path):
    record(installed, ARCH, digest=DIGEST, verified_at="2026-01-01 00:00:00")
    (tmp_path / "Managed_ISOs" / ARCH_ISO).write_bytes(b"x" * 999 + b"y")
    card = verify(installed, qapp, ARCH)

    assert card.status.text() == "Damaged" and card.status.isVisible()
    assert card.btn_update.isVisible() and card.btn_update.text() == "Download Again"
    assert on_drive(installed, ARCH).damaged and not on_drive(installed, ARCH).verified_at


def test_the_published_checksum_will_do_without_an_own_one(installed, qapp):
    record(installed, ARCH, sha256=DIGEST.upper())
    assert "Intact" in verify(installed, qapp, ARCH).meta.text()

    record(installed, DEBIAN, sha256="0" * 64)
    assert verify(installed, qapp, DEBIAN).damaged


def test_the_checksum_of_an_archive_is_not_the_images(installed, qapp):
    """Memtest86+ comes in a .zip, and its record holds the zip's checksum."""
    card = record(installed, ARCH, sha256="0" * 64, url="https://e.invalid/arch.iso.zip")
    verify(installed, qapp, ARCH)
    assert not card.damaged
    assert on_drive(installed, ARCH).digest == DIGEST
    assert "can only tell whether it has changed" in card.meta.hint


def test_the_first_reading_is_what_the_next_is_compared_with(installed, qapp, tmp_path,
                                                             monkeypatch):
    monkeypatch.setattr(verifier, "look_up", lambda job: Verdict(none_published=True))
    card = verify(installed, qapp, ARCH)
    assert "No checksum published; recorded for next time" in card.meta.text()

    card = verify(installed, qapp, ARCH)
    assert "Unchanged since it was first read" in card.meta.text()
    assert "intact" not in (card.meta.text() + card.meta.hint).lower(), "nobody has said so"
    (tmp_path / "Managed_ISOs" / ARCH_ISO).write_bytes(b"y" * 1000)
    assert verify(installed, qapp, ARCH).damaged


def test_without_an_answer_it_does_not_claim_that_none_is_published(installed, qapp):
    card = verify(installed, qapp, ARCH)
    assert "No checksum to compare it with; recorded" in card.meta.text()


def test_the_catalogs_checksum_is_used_and_kept(installed, qapp, monkeypatch):
    monkeypatch.setattr(verifier, "look_up", lambda job: Verdict(published=DIGEST))
    assert "Intact" in verify(installed, qapp, ARCH).meta.text()
    assert on_drive(installed, ARCH).sha256 == DIGEST

    monkeypatch.setattr(verifier, "look_up", lambda job: Verdict(published="0" * 64))
    assert verify(installed, qapp, DEBIAN).damaged


@pytest.mark.parametrize("published, says", [
    (DIGEST, "Intact"), ("0" * 64, "is not intact"), ("", "Unchanged since it was first read")])
def test_the_projects_word_counts_for_more_than_a_first_reading(
        installed, qapp, monkeypatch, published, says):
    """The first time there was no connection, and what the file had by then
    is all that is known."""
    verify(installed, qapp, ARCH)
    monkeypatch.setattr(verifier, "look_up", lambda job: Verdict(published=published))
    card = verify(installed, qapp, ARCH)
    assert says in card.meta.text() and on_drive(installed, ARCH).sha256 == (
        DIGEST if published == DIGEST else "")
    monkeypatch.setattr(verifier, "look_up", lambda job: pytest.fail("asked for nothing"))
    if published == DIGEST:
        assert "Intact" in verify(installed, qapp, ARCH).meta.text()


def test_a_file_that_was_wrong_before_it_was_copied_is_found_out(installed, here, qapp,
                                                                monkeypatch):
    """Its checksum is the source's, which proves only that it was copied well."""
    lib = installed.library
    lib.add_files([here(FEDORA_ISO, IMAGE + b"cut off")])
    until_quiet(qapp, lib)
    recipe = registry().get_recipe("fedora")
    monkeypatch.setattr(verifier, "look_up", look_up)
    monkeypatch.setattr(recipe, "fetch_download_info", lambda flavor: DownloadInfo(
        "44", "https://e.invalid/x.iso", hashlib.sha256(IMAGE).hexdigest(), FEDORA_ISO),
        raising=False)
    card = verify(installed, qapp, FEDORA)
    assert card.status.text() == "Damaged" and on_drive(installed, FEDORA).damaged


def test_verified_today_is_not_said_tomorrow(installed, qapp):
    record(installed, ARCH, digest=DIGEST)
    card = verify(installed, qapp, ARCH)
    assert "Intact, verified today" in card.meta.text()
    card.item.verified_at = "2026-12-20 10:00:00"       # as if the window had stayed open
    installed.library._age_later.timeout.emit()
    assert "Intact, verified on 20 December 2026" in card.meta.text()


def _job(info, version="44", filename="x.iso"):
    def fetch(flavor):
        assert flavor == "kde"
        if isinstance(info, Exception):
            raise info
        return info
    return Job("ck", "", filename, version, "", SimpleNamespace(fetch_download_info=fetch), "kde")


def test_the_catalog_is_believed_only_about_this_very_file():
    info = DownloadInfo(version="44", url="u", sha256=" " + DIGEST.upper(), filename="x.iso")
    assert look_up(_job(info)) == Verdict(published=DIGEST)
    assert look_up(_job(info, version="43")) == Verdict()
    assert look_up(_job(info, filename="y.iso")) == Verdict()
    assert look_up(_job(ScrapeError("x", "no page"))) == Verdict()
    assert look_up(_job(DownloadInfo("44", "u", "", "x.iso"))) == Verdict(none_published=True)
    zipped = DownloadInfo("44", "u", DIGEST, "x.iso", archive="zip")
    assert look_up(_job(zipped)) == Verdict(), "there is one, only not of the image"


@pytest.mark.parametrize("text, is_one", [(DIGEST, True), ("abc", False), ("", False),
                                          ("d41d8cd98f00b204e9800998ecf8427e", False)])
def test_only_a_sha256_is_compared_with(text, is_one):
    assert bool(checksum(text)) is is_one


def test_a_drive_that_does_not_give_it_back_is_damage(installed, qapp, monkeypatch):
    def broken(self, on_progress=None):
        raise Unreadable("a bad sector")
    monkeypatch.setattr(readback.ReadBack, "read", broken)
    assert verify(installed, qapp, ARCH).damaged


def test_a_file_in_use_is_no_damage(installed, qapp, monkeypatch):
    def locked(self, on_progress=None):
        raise PermissionError(13, "It is used by another program")
    monkeypatch.setattr(readback.ReadBack, "read", locked)
    card = verify(installed, qapp, ARCH)

    assert card.status.text() == "Not verified" and not card.damaged
    assert "used by another program" in card.meta.text()
    card.start_check()
    assert card.status.isHidden()


def test_damage_that_cannot_be_written_down_is_shown_all_the_same(installed, qapp, monkeypatch):
    record(installed, ARCH, digest="0" * 64)
    monkeypatch.setattr(InventoryManager, "_write", lambda self: "Read-only.")
    assert verify(installed, qapp, ARCH).status.text() == "Damaged"


# --------------------------------------------------------- a size that is not right

def test_another_size_is_said_without_being_asked(installed, tmp_path):
    (tmp_path / "Managed_ISOs" / ARCH_ISO).write_bytes(b"x" * 400)
    installed.library.refresh_installed_list()
    card = installed.library.cards[ARCH]

    assert card.status.text() == "File changed", "it is not known to be damaged"
    assert "400 bytes, but was 1000 bytes" in card.meta.text()
    assert card.btn_update.text() == "Download Again"
    assert installed.library.cards[DEBIAN].status.isHidden()


def test_a_file_a_download_is_writing_is_not_measured(installed, tmp_path):
    lib = installed.library
    _card, task = run_update(installed, filename=ARCH_ISO)
    (tmp_path / "Managed_ISOs" / ARCH_ISO).write_bytes(b"new")
    lib._refresh_rows()
    lib.cards[ARCH].end_download(False)
    assert not lib.cards[ARCH].wants_replacement


def test_found_intact_the_new_size_is_the_right_one(installed, qapp):
    card = record(installed, ARCH, size_bytes=5, digest=DIGEST)
    assert card.status.text() == "File changed"
    verify(installed, qapp, ARCH)
    assert card.status.isHidden() and on_drive(installed, ARCH).size_bytes == 1000


def test_another_file_is_not_recorded_as_the_right_one(installed, qapp):
    record(installed, ARCH, size_bytes=5)
    card = verify(installed, qapp, ARCH)
    assert card.status.text() == "File changed"
    assert not on_drive(installed, ARCH).digest


# --------------------------------------------------------------- while it is read

def test_the_row_shows_how_far_it_is_and_can_be_called_off(installed, qapp, gate):
    lib = installed.library
    record(installed, ARCH, digest=DIGEST)
    lib._verify([ARCH])
    card = lib.cards[ARCH]
    until(qapp, lambda: card.is_verifying and "50%" in card.meta.text())

    assert card.progress.value() == 50 and card.btn_cancel.isVisible()
    assert not (card.btn_remove.isVisible() or card.btn_check.isVisible()
                or card.btn_update.isVisible())
    card.btn_cancel.click()

    assert not card.is_verifying and card.btn_remove.isVisible()
    assert "Intact" not in card.meta.text() and "Verifying" not in card.meta.text()
    until(qapp, lambda: all(r.idle.is_set() for r in lib.verifier._readings))
    qapp.processEvents()
    assert not on_drive(installed, ARCH).verified_at


def test_one_after_the_other_in_the_order_of_the_list(installed, qapp, gate):
    lib = installed.library
    for ck in (ARCH, DEBIAN):
        record(installed, ck, digest=DIGEST)
    lib._verify_all()
    until(qapp, lambda: lib.cards[ARCH].is_verifying)

    assert gate.paths == [ARCH_ISO]
    assert "Waiting to be verified" in lib.cards[DEBIAN].meta.text()
    assert lib.subtitle.text() == "Verifying 1 of 2"
    gate.open.set()
    until(qapp, lambda: not lib.verifier.is_busy)
    assert gate.paths == [ARCH_ISO, DEBIAN_ISO]
    assert lib.subtitle.text() == "2 ISOs verified, all intact"
    lib.cards[ARCH].start_check()
    assert lib.subtitle.text() != "2 ISOs verified, all intact", "that was read"


def test_a_file_that_goes_while_it_is_read_leaves_no_row_stuck(installed, qapp, monkeypatch,
                                                              tmp_path):
    lib, real = installed.library, readback.ReadBack._digest
    record(installed, ARCH, digest=DIGEST)

    def then_gone(self, size, on_progress):
        digest = real(self, size, on_progress)
        os.remove(self.path)
        return digest
    monkeypatch.setattr(readback.ReadBack, "_digest", then_gone)
    card = lib.cards[ARCH]
    lib._verify([ARCH])
    until(qapp, lambda: not lib.verifier.is_busy)
    assert ARCH not in lib.cards and not card.is_verifying


def test_cancel_works_on_a_row_the_reading_has_lost(installed):
    card = installed.library.cards[ARCH]
    card.show_verify(0.5)
    card.btn_cancel.click()
    assert not card.is_verifying and not card.btn_remove.isHidden()


def test_the_end_of_many_says_what_is_wrong():
    assert verdicts.of_many({"intact": 1}) == "1 ISO verified, all intact"
    assert verdicts.of_many({"intact": 1, "unchanged": 1}) == (
        "2 ISOs verified  ·  1 intact  ·  1 unchanged")
    assert verdicts.of_many({"intact": 9, "damaged": 2, "unknown": 1}) == (
        "12 ISOs verified  ·  2 damaged  ·  9 intact  ·  1 without a checksum to compare with")


def test_all_of_it_can_be_stopped(installed, qapp, gate):
    lib = installed.library
    lib._verify_all()
    until(qapp, lambda: lib.cards[ARCH].is_verifying)
    stop = next(a for a in lib._page_menu().actions() if a.text() == "Stop Verifying")
    stop.trigger()

    assert not lib.verifier.is_busy and gate.paths == [ARCH_ISO]
    assert not any("erif" in card.meta.text() for card in lib.cards.values())
    assert "erif" not in lib.subtitle.text()
    assert "Verify All" in [a.text() for a in lib._page_menu().actions()]


def test_calling_one_off_goes_on_with_the_next(installed, qapp, gate):
    lib = installed.library
    lib._verify_all()
    until(qapp, lambda: lib.cards[ARCH].is_verifying)
    lib.cards[ARCH].btn_cancel.click()
    until(qapp, lambda: lib.cards[DEBIAN].is_verifying)
    gate.open.set()
    until(qapp, lambda: not lib.verifier.is_busy)
    assert on_drive(installed, DEBIAN).verified_at and not on_drive(installed, ARCH).verified_at


def test_the_computer_stays_awake_for_it(installed, qapp, gate, awake):
    installed.library._verify([ARCH])
    assert awake[-1] is True
    gate.open.set()
    until(qapp, lambda: not installed.library.verifier.is_busy)
    assert awake[-1] is False


# ------------------------------------------------------------ and what gets in its way

def test_a_row_being_downloaded_is_not_verified(installed, qapp, gate):
    lib = installed.library
    card, _task = run_update(installed)
    lib._verify([ARCH])
    assert not lib.verifier.is_busy and ARCH not in lib._verifiable()
    assert "Verify" not in [a.text() for a in lib._card_menu(card).actions()]

    card.btn_pause.click()
    assert ARCH not in lib._verifiable(), "its row shows how far the download is"


def test_nor_a_file_another_row_is_downloading(installed):
    """Two ISOs of one distribution update to the same file."""
    lib = installed.library
    run_update(installed, ck=ARCH, filename=DEBIAN_ISO)
    assert lib._verifiable() == []


def test_an_update_ends_the_verifying_of_its_row(installed, qapp, gate):
    lib = installed.library
    lib._verify([ARCH])
    until(qapp, lambda: gate.reading.is_set() and lib.cards[ARCH].is_verifying)
    lib.cards[ARCH].set_status_result("2026.10.01")
    lib._handle_update_all()

    assert not lib.verifier.is_busy and not lib.cards[ARCH].is_verifying
    assert lib.cards[ARCH].is_downloading


def test_a_download_onto_the_file_being_read_ends_that(installed, qapp, gate):
    lib = installed.library
    lib._verify([DEBIAN])
    until(qapp, lambda: gate.reading.is_set())
    run_update(installed, ck=ARCH, filename=DEBIAN_ISO)
    assert not lib.verifier.is_busy


def test_an_answer_about_a_file_that_was_replaced_is_dropped(installed, qapp, tmp_path):
    lib = installed.library
    job = Job(ARCH, "", "archlinux-2025.01.01-x86_64.iso", "2025.01.01", "")
    lib._on_verdict(job, Verdict(intact=False))
    assert not lib.cards[ARCH].damaged


def test_leaving_the_drive_ends_it(installed, qapp, gate):
    lib = installed.library
    lib._verify_all()
    until(qapp, lambda: gate.reading.is_set())
    [reading] = lib.verifier._readings
    lib.shutdown()
    assert reading.idle.wait(5) and gate.paths == [ARCH_ISO]


def test_ejecting_waits_until_the_file_is_closed(installed, qapp, gate):
    lib = installed.library
    lib._verify_all()
    until(qapp, lambda: gate.reading.is_set())
    [reading] = lib.verifier._readings
    installed.sidebar.set_eject(True)
    installed.refresh_drive()
    assert installed.sidebar.btn_eject.isEnabled(), "reading is no reason to wait"

    quiet = lib.let_go()
    assert reading.idle in quiet and reading.is_stopped
    assert all(event.wait(5) for event in quiet)
    assert not lib.cards[ARCH].is_verifying


def test_one_called_off_that_still_has_its_file_open_is_waited_for(installed, qapp, monkeypatch):
    """A stick that has stopped answering holds the thread in its read."""
    stuck, reading = threading.Event(), threading.Event()

    def never(self, size, on_progress):
        reading.set()
        stuck.wait(10)
        self._go_on()
    monkeypatch.setattr(readback.ReadBack, "_digest", never)
    lib = installed.library
    lib._verify([ARCH])
    until(qapp, reading.is_set)
    lib._stop_verifying(ARCH)
    quiet = lib.let_go()
    assert not all(event.is_set() for event in quiet)
    stuck.set()
    assert all(event.wait(5) for event in quiet)


def test_a_drive_that_was_pulled_out_is_not_called_damaged(installed, qapp, gate, monkeypatch):
    lib = installed.library
    lib._verify([ARCH])
    until(qapp, lambda: gate.reading.is_set())
    monkeypatch.setattr(InventoryManager, "present", lambda self: False)
    lib._on_verdict(lib.verifier._job, Verdict(intact=False))
    assert lib.away and not lib.verifier.is_busy
    monkeypatch.undo()
    assert not on_drive(installed, ARCH).damaged


# ------------------------------------------------------------------ downloading again

def test_the_same_release_again_is_what_a_damaged_iso_needs(installed):
    lib = installed.library
    assert "on the drive already" in lib._not_newer(ARCH, "2026.09.01")

    record(installed, ARCH, damaged=True).btn_update.click()
    assert lib._not_newer(ARCH, "2026.09.01") == ""
    assert lib._not_newer(ARCH, "2026.10.01") == ""
    assert "older" in lib._not_newer(ARCH, "2026.08.01"), "a mirror that is behind"

    record(installed, DEBIAN, size_bytes=5).btn_update.click()
    assert lib._not_newer(DEBIAN, "13.1.0") == ""


def test_what_the_row_offers_goes_also_when_the_damage_could_not_be_written_down(
        installed, qapp, monkeypatch):
    lib = installed.library
    record(installed, ARCH, digest="0" * 64)
    monkeypatch.setattr(InventoryManager, "_write", lambda self: "There is no room left.")
    card = verify(installed, qapp, ARCH)
    monkeypatch.undo()
    assert card.btn_update.text() == "Download Again" and not lib.inventory_mgr.items[ARCH].damaged
    monkeypatch.setattr(type(lib), "_begin", lambda *a: None)
    card.btn_update.click()
    assert lib._not_newer(ARCH, "2026.09.01") == ""


def test_the_damaged_file_stays_until_the_new_one_is_there(installed, tmp_path):
    lib = installed.library
    record(installed, ARCH, damaged=True)
    card = lib.cards[ARCH]
    old = tmp_path / "Managed_ISOs" / ARCH_ISO
    card.btn_update.click()
    task = new_task(installed, filename=ARCH_ISO, version="2026.09.01")
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    assert card.is_downloading and old.read_bytes() == CONTENT

    lib._on_complete_slot(ARCH, False, "The mirror stopped responding.")
    assert old.exists() and card.btn_update.text() == "Try Again"

    card.btn_update.click()
    assert lib._not_newer(ARCH, "2026.09.01") == "", "trying again is refused"
    task = new_task(installed, filename=ARCH_ISO, version="2026.09.01")
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    land(installed, ARCH, task)
    assert old.read_bytes() == b"new"
    assert not lib.cards[ARCH].damaged and lib.cards[ARCH].status.isHidden()
    assert "Downloaded again" in lib.cards[ARCH].meta.text()


def test_without_room_for_both_it_asks_before_the_damaged_one_goes(installed, asked, monkeypatch,
                                                                    tmp_path):
    from src.ui import transfers
    lib = installed.library
    record(installed, ARCH, damaged=True)
    monkeypatch.setattr(transfers, "free_for_download", lambda path: 100)
    lib.cards[ARCH].btn_update.click()
    task = new_task(installed, filename=ARCH_ISO, version="2026.09.01")
    task.needed_bytes = 900
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)

    assert len(asked) == 1 and "Delete Old ISO and Download" in asked[0]
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()


def test_a_newer_release_is_offered_as_the_update_it_is(installed):
    record(installed, ARCH, damaged=True)
    card = installed.library.cards[ARCH]
    card.set_status_result("2026.10.01")
    assert card.btn_update.text() == "Update" and "2026.10.01" in card.btn_update.toolTip()

    # Kept at this version, it is no less another one.
    record(installed, ARCH, held=True)
    assert card.btn_update.text() == "Update" and "2026.10.01" in card.btn_update.toolTip()


# -------------------------------------------------------------------- the tooltip

@pytest.mark.parametrize("values, says", [
    (dict(sha256=DIGEST), "Verified with the project's checksum when it was downloaded."),
    (dict(sha256=""), "The project published no checksum"),
    (dict(sha256=DIGEST, verified_at="2026-12-05 10:00:00"), "on 5 December 2026: intact."),
    (dict(digest=DIGEST, verified_at="2026-12-05 10:00:00"), "No published checksum is known"),
    (dict(url="", sha256=""), ""), (dict(verified_at="nonsense"), ""),
    (dict(damaged=True), "Download it again")])
def test_the_tooltip_says_how_sure_that_is(installed, values, says):
    card = record(installed, ARCH, **values)
    assert says in card.meta.hint and says in card.meta.toolTip()
    assert card.icon.toolTip() == card.meta.hint


def test_a_damaged_iso_downloaded_again_for_real(installed, qapp, monkeypatch, mirror, tmp_path):
    lib = installed.library
    monkeypatch.setattr(type(lib), "_worker_fetch_and_start_download", WORKER)
    recipe = registry().get_recipe("arch")
    monkeypatch.setattr(recipe, "fetch_download_info", lambda flavor: DownloadInfo(
        version="2026.09.01", url=f"{mirror}/arch.iso", filename=ARCH_ISO), raising=False)
    record(installed, ARCH, digest="0" * 64)
    card = verify(installed, qapp, ARCH)
    assert card.btn_update.text() == "Download Again"

    card.btn_update.click()
    until(qapp, lambda: not lib.active_tasks and not lib._threads, seconds=30)

    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).stat().st_size > 1000
    assert "Downloaded again" in card.meta.text() and not on_drive(installed, ARCH).damaged
    assert "Intact" in verify(installed, qapp, ARCH).meta.text()
