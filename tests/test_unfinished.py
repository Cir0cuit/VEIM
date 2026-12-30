"""Downloads that stopped part of the way, and how they go on."""
import hashlib
import json
import os
import threading
import time

import pytest

pytest.importorskip("PySide6")

from src.core.definitions import registry
from src.core.downloader import DownloadTask
from src.ui.unfinished import amount, how_far
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, DEBIAN, NEW_ARCH_ISO, asked, installed, land, new_task, open_workspace,
    press_update, run_update, told)
from tests.test_leaving import slow_mirror  # noqa: F401 - fixture

MB, GB = 1024 ** 2, 1024 ** 3
TAILS = "tails::standard"
TAILS_ISO = "tails-amd64-7.1.iso"


def leave_part(folder, name, size=1000, total=0, age=3600, **about):
    """A partial file as VEIM leaves it, with its sidecar when `about` is given."""
    os.makedirs(folder, exist_ok=True)
    part = os.path.join(folder, name + ".part")
    with open(part, "wb") as f:
        f.write(b"p" * size)
    os.utime(part, (time.time() - age,) * 2)
    if about:
        with open(os.path.join(folder, name + ".meta.part"), "w") as f:
            json.dump({"url": "https://example.invalid/x.iso", "total": total, **about}, f)
    return part


def shown(ws):
    return {os.path.basename(path): row for path, row in ws.library.leftovers.rows.items()}


@pytest.mark.parametrize("done, total, says", [
    (3.1 * GB, 4.9 * GB, "3.1 of 4.9 GB"), (100 * MB, 2 * GB, "0.1 of 2.0 GB"),
    (12 * MB, 700 * MB, "12 of 700 MB"), (3.1 * GB, 0, "3.1 GB"), (12 * MB, 0, "12 MB")])
def test_amounts_share_one_unit(done, total, says):
    assert amount(int(done), int(total)) == says


def test_how_far_without_a_size():
    assert how_far("Paused", int(3.1 * GB), int(4.9 * GB)) == "Paused at 63%  ·  3.1 of 4.9 GB"
    assert how_far("Paused", 5 * MB, 0) == "Paused  ·  5 MB"


# ------------------------------------------------------------------ pausing

def test_an_update_is_paused_and_goes_on(installed, tmp_path):
    lib = installed.library
    card = press_update(installed)
    assert card.btn_pause.isHidden(), "there is no transfer to pause yet"
    task = new_task(installed)
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    assert not card.btn_pause.isHidden()
    task.downloaded_bytes, task.total_bytes = 630 * MB, 1000 * MB
    leave_part(tmp_path / "Managed_ISOs", NEW_ARCH_ISO, 630, 1000, key="arch",
               flavor_id="standard")

    card.btn_pause.click()
    assert task.is_stopped and not task.is_cancelled
    assert card.meta.text() == "Paused at 63%  ·  630 of 1000 MB"
    assert card.progress.value() == 63 and not card.progress.isHidden()
    assert card.btn_update.text() == "Resume" and not card.btn_update.isHidden()
    assert card.btn_pause.isHidden() and card.btn_check.isHidden() and card.btn_remove.isHidden()
    assert lib.active_tasks == {} and not installed.catalog.rows["arch"].is_downloading("standard")
    assert shown(installed) == {}, "said twice"

    lib._refresh_rows()
    assert card.meta.text() == "Paused at 63%  ·  630 of 1000 MB"
    assert lib.btn_update_all.isHidden(), "the user has just stopped it"
    card.btn_update.click()
    assert card.is_downloading and card.meta.text() == "Starting…"
    assert lib._replaces[ARCH] == ARCH_ISO and lib._paused == {}


def test_a_new_download_is_paused_and_goes_on(installed):
    lib = installed.library
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    card = lib.download_cards[TAILS]
    assert card.btn_pause.isHidden()
    lib._on_ready_slot(TAILS, lib._download_tokens[TAILS],
                       new_task(installed, TAILS_ISO, "7.1", "tails", "standard", "Tails"))
    card.btn_pause.click()
    assert card.meta.text().startswith("Paused") and card.btn_start.text() == "Resume"
    card.btn_start.click()
    assert lib.download_cards[TAILS].meta.text() == "Starting…"


def test_a_pause_lets_the_next_one_in_line_start(installed):
    from src.core import settings
    settings.set("parallel_downloads", 1)
    _, task = run_update(installed)
    press_update(installed, DEBIAN, "13.4.0")
    installed.library._pause_download(ARCH)
    assert installed.library.running_downloads() == [DEBIAN]


def test_cancelling_a_paused_one_discards_it(installed, tmp_path):
    part = leave_part(tmp_path / "Managed_ISOs", NEW_ARCH_ISO)
    card, task = run_update(installed)
    card.btn_pause.click()
    card.btn_cancel.click()
    assert not os.path.exists(part)
    assert not card.is_paused and card.btn_update.text() == "Update to 2026.10.01"
    assert shown(installed) == {}


def test_a_pause_that_comes_too_late_is_an_update(installed):
    card, task = run_update(installed)
    task._placed = True
    card.btn_pause.click()
    assert card.is_downloading
    land(installed, ARCH, task)
    assert card.item.version == "2026.10.01"


def test_an_image_that_lands_after_the_pause_ends_it(installed, tmp_path):
    """The rename was under way when the transfer was told to stop."""
    lib = installed.library
    card, task = run_update(installed)
    card.btn_pause.click()
    (tmp_path / "Managed_ISOs" / NEW_ARCH_ISO).write_bytes(b"new")
    task.callbacks["completion_callback"](True, "Success")
    assert card.item.version == "2026.10.01" and not card.is_paused
    assert lib._paused == {} and card.btn_check.isVisible()


def test_only_what_deletes_something_is_red(installed):
    lib = installed.library
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    new = lib.download_cards[TAILS].btn_action
    update = press_update(installed).btn_cancel
    press_update(installed, DEBIAN, "13.4.0")
    waits = lib.cards[DEBIAN].btn_cancel

    def looks(button):
        return button.text(), button.objectName() == "quietDanger"
    assert looks(new) == looks(update) == ("Cancel", True) and looks(waits) == ("Cancel", False)
    for ck, button in ((TAILS, new), (ARCH, update)):
        name, version = (TAILS_ISO, "7.1") if ck == TAILS else (NEW_ARCH_ISO, "2026.10.01")
        lib._on_ready_slot(ck, lib._download_tokens[ck], new_task(
            installed, name, version, *ck.split("::")))
        lib._pause_download(ck)
        assert looks(button) == ("Discard", True)
    lib.download_cards[TAILS].show_error("The mirror stopped responding.")
    assert looks(new) == ("Dismiss", False) and "stays on the drive" in new.toolTip()
    lib.cards[ARCH].end_download(False)
    lib.cards[ARCH].show_verify(0.5)
    assert looks(update) == ("Cancel", False)


def test_what_has_arrived_counts_as_downloads_also_when_it_waits(installed, tmp_path):
    lib, gb = installed.library, 1024 ** 3
    managed = tmp_path / "Managed_ISOs"
    leave_part(managed, TAILS_ISO, 3000, 10000, key="tails", flavor_id="standard", version="7.1")
    lib.refresh_installed_list()
    assert lib.written_gb() * gb == pytest.approx(3000)
    card, task = run_update(installed)
    task.downloaded_bytes = 500
    assert lib.written_gb() * gb == pytest.approx(3500)
    leave_part(managed, NEW_ARCH_ISO, 600, 1000, key="arch", flavor_id="standard")
    card.btn_pause.click()
    assert lib.written_gb() * gb == pytest.approx(3600)


def test_the_keyboard_does_not_go_from_pause_to_cancel(installed, qapp):
    card, _ = run_update(installed)
    installed.activateWindow()
    card.btn_pause.setFocus()
    card.btn_pause.click()
    qapp.processEvents()
    assert card.btn_update.hasFocus()


def test_a_paused_update_without_its_old_iso_keeps_its_row(installed, asked):
    from PySide6.QtCore import Qt
    lib = installed.library
    card, task = run_update(installed)
    lib.inventory_mgr.make_room(ARCH)
    lib._reclaimed.add(ARCH)
    card.btn_pause.click()
    lib._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert lib.cards[ARCH] is card and card.is_paused
    card.btn_update.click()
    assert card.is_downloading and lib._replaces[ARCH] == ARCH_ISO
    lib._on_error_slot(ARCH, "mirror timed out")
    assert ARCH not in lib.cards and ARCH in lib.download_cards


def test_a_paused_update_without_its_old_iso_outlives_a_missing_drive(installed, monkeypatch):
    lib = installed.library
    card, _ = run_update(installed)
    lib.inventory_mgr.make_room(ARCH)
    lib._reclaimed.add(ARCH)
    card.btn_pause.click()
    with monkeypatch.context() as patch:
        patch.setattr(lib.inventory_mgr, "present", lambda: False)
        installed.refresh_drive()
        assert lib.away
    installed.refresh_drive()
    assert lib.cards.get(ARCH) is card and card.is_paused


def test_nothing_is_asked_about_a_paused_one(installed, asked):
    card, _ = run_update(installed)
    card.btn_pause.click()
    installed.sidebar.btn_change.click()
    assert asked == [] and installed.left == [""]


def test_pause_and_resume_on_a_real_transfer(installed, slow_mirror, qapp, tmp_path):  # noqa: F811
    lib = installed.library
    about = dict(key="arch", flavor_id="standard", display_name="Arch Linux",
                 version="2026.10.01")

    def start():
        task = DownloadTask(slow_mirror, str(tmp_path / "Managed_ISOs" / NEW_ARCH_ISO),
                            about=about,
                            sha256=hashlib.sha256(b"\0" * 4 * MB).hexdigest())
        lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
        return task

    def wait_for(condition):
        deadline = time.monotonic() + 15
        while not condition() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert condition()
    card = press_update(installed)
    first = start()
    wait_for(lambda: first.downloaded_bytes >= MB)
    card.btn_pause.click()
    wait_for(lambda: first not in lib._threads)
    assert card.is_paused, "its end was taken for a failure"
    had = os.path.getsize(tmp_path / "Managed_ISOs" / (NEW_ARCH_ISO + ".part"))
    assert had >= MB

    card.btn_update.click()
    second = start()
    wait_for(lambda: second.total_bytes and second.downloaded_bytes >= had)
    assert second._started_at == had, "it began again"
    lib._cancel_download(ARCH)


# ------------------------------------------------------------------ failing

def test_a_failed_download_says_what_is_kept_and_tries_again(installed, tmp_path):
    lib = installed.library
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    lib._on_ready_slot(TAILS, lib._download_tokens[TAILS],
                       new_task(installed, TAILS_ISO, "7.1", "tails", "standard", "Tails"))
    part = leave_part(tmp_path / "Managed_ISOs", TAILS_ISO, 3 * MB, 5 * MB, key="tails",
                      flavor_id="standard", version="7.1")
    lib._on_complete_slot(TAILS, False, "The mirror stopped responding.")

    card = lib.download_cards[TAILS]
    assert card.meta.text() == "The mirror stopped responding. 3 of 5 MB kept."
    assert card.btn_start.text() == "Try Again" and card.btn_action.text() == "Dismiss"
    assert installed.catalog.rows["tails"].note.text() == "The mirror stopped responding."
    assert shown(installed) == {}, "said twice"

    card.btn_start.click()
    assert lib.download_cards[TAILS].meta.text() == "Starting…"
    lib._on_error_slot(TAILS, "no connection")          # found no release this time
    assert "3 of 5 MB kept" in lib.download_cards[TAILS].meta.text()
    lib.download_cards[TAILS].btn_action.click()
    assert lib.download_cards == {} and shown(installed) == {}
    assert os.path.exists(part), "dismissed is not discarded"
    assert lib.lbl_downloads.isHidden()


def test_nothing_is_said_to_be_kept_when_nothing_is(installed):
    card, _ = run_update(installed)
    installed.library._on_complete_slot(ARCH, False, "Checksum mismatch.")
    assert card.meta.text() == "Checksum mismatch."


def test_an_update_without_a_check_behind_it_can_be_tried_again(installed):
    """Gone on with after a restart, when no check has been made yet."""
    lib = installed.library
    lib._on_catalog_install_request(registry().get_recipe("arch"), "standard", ck=ARCH)
    lib._on_error_slot(ARCH, "mirror timed out")
    card = lib.cards[ARCH]
    assert card.btn_update.text() == "Try Again" and not card.btn_update.isHidden()
    card.btn_update.click()
    assert card.is_downloading


# -------------------------------------------------- found on the drive

@pytest.fixture
def found(open_workspace, tmp_path):
    """A drive with three partial files on it, opened."""
    managed = tmp_path / "Managed_ISOs"
    leave_part(managed, TAILS_ISO, 630, 1000, key="tails", flavor_id="standard",
               display_name="Tails", version="7.1")
    leave_part(managed, "debian-13.1.0-amd64-netinst.iso")      # by an older VEIM
    leave_part(managed, "Win7_Pro_SP1_English_x64.iso")
    leave_part(managed, "mine-just-now.iso", age=5)             # a browser at work
    return open_workspace()


def test_interrupted_downloads_are_listed(found):
    rows = shown(found)
    assert set(rows) == {TAILS_ISO + ".part", "debian-13.1.0-amd64-netinst.iso.part",
                         "Win7_Pro_SP1_English_x64.iso.part"}
    tails = rows[TAILS_ISO + ".part"]
    assert tails.meta.text() == "Interrupted at 63%  ·  0 of 0 MB  ·  Version 7.1"
    assert tails.progress.value() == 63 and tails.btn_resume.isVisible()
    debian = rows["debian-13.1.0-amd64-netinst.iso.part"]
    assert debian.title.fullText().startswith("Debian") and debian.btn_resume.isVisible()
    assert debian.meta.text() == "Interrupted  ·  0 MB" and debian.progress.isHidden()
    unknown = rows["Win7_Pro_SP1_English_x64.iso.part"]
    assert unknown.title.fullText() == "Win7_Pro_SP1_English_x64.iso"
    assert unknown.btn_resume.isHidden() and unknown.btn_discard.isVisible()
    assert found.library.lbl_downloads.isVisible() and found.library.empty_container.isHidden()


def test_resume_takes_it_up_again(found):
    lib = found.library
    shown(found)[TAILS_ISO + ".part"].btn_resume.click()
    assert lib.running_downloads() == [TAILS]
    assert TAILS_ISO + ".part" not in shown(found)
    # Called off before a transfer began: still there to go on with.
    lib._cancel_download(TAILS)
    assert TAILS_ISO + ".part" in shown(found)


def test_an_interrupted_update_goes_on_on_its_row(installed, tmp_path):
    lib = installed.library
    leave_part(tmp_path / "Managed_ISOs", NEW_ARCH_ISO, key="arch", flavor_id="standard",
               version="2026.10.01")
    lib.refresh_installed_list()
    shown(installed)[NEW_ARCH_ISO + ".part"].btn_resume.click()
    assert lib.cards[ARCH].is_downloading and lib.download_cards == {}
    assert lib._replaces[ARCH] == ARCH_ISO


def test_an_edition_that_moved_in_the_catalog_can_still_be_gone_on_with(
        open_workspace, tmp_path, monkeypatch):
    from src.core import definitions
    managed, used = tmp_path / "Managed_ISOs", definitions.get()
    monkeypatch.setitem(used.moved_flavors, ("tails_old", "standard"), "tails")
    leave_part(managed, TAILS_ISO, key="tails_old", flavor_id="standard", version="7.1")
    ws = open_workspace()
    [row] = shown(ws).values()
    assert row.btn_resume.isVisible() and row.title.fullText() == "Tails"
    row.btn_resume.click()
    assert ws.library.running_downloads() == [TAILS]
    task = new_task(ws, "tails-amd64-7.2.iso", "7.2", "tails", "standard", "Tails")
    ws.library._on_ready_slot(TAILS, ws.library._download_tokens[TAILS], task)
    land(ws, TAILS, task)
    assert not (managed / (TAILS_ISO + ".part")).exists(), "older than what has arrived"


def test_discard_deletes_it(found, tmp_path):
    shown(found)[TAILS_ISO + ".part"].btn_discard.click()
    left = os.listdir(tmp_path / "Managed_ISOs")
    assert not any(name.startswith("tails") for name in left), "with its sidecar"
    assert TAILS_ISO + ".part" not in shown(found)


def test_what_cannot_be_discarded_is_said(found, told, monkeypatch):
    from src.ui import unfinished
    monkeypatch.setattr(unfinished, "discard_partial", lambda partial: "It is in use.")
    shown(found)[TAILS_ISO + ".part"].btn_discard.click()
    assert told == [("Could not discard", "It is in use.")]
    assert TAILS_ISO + ".part" in shown(found)


def test_a_partial_file_of_a_running_transfer_is_not_listed(installed, tmp_path):
    run_update(installed)
    leave_part(tmp_path / "Managed_ISOs", NEW_ARCH_ISO, key="arch", flavor_id="standard")
    installed.library.refresh_installed_list()
    assert shown(installed) == {}


def test_a_new_release_takes_the_partial_files_of_older_ones_along(installed, tmp_path):
    managed = tmp_path / "Managed_ISOs"
    older = leave_part(managed, "archlinux-2026.08.01-x86_64.iso", key="arch",
                       flavor_id="standard", version="2026.08.01")
    newer = leave_part(managed, "archlinux-2026.12.01-x86_64.iso", key="arch",
                       flavor_id="standard", version="2026.12.01")
    other = leave_part(managed, TAILS_ISO, key="tails", flavor_id="standard", version="7.1")
    unknown = leave_part(managed, "archlinux-2026.07.01-x86_64.iso")
    _, task = run_update(installed)
    land(installed, ARCH, task)
    assert not os.path.exists(older)
    assert all(os.path.exists(path) for path in (newer, other, unknown)), \
        "deleted what is not older, not of this edition, or perhaps not VEIM's"


def test_a_new_release_leaves_what_a_paused_row_goes_on_with(installed, tmp_path):
    """Two ISOs of one edition have a row each."""
    lib = installed.library
    older = leave_part(tmp_path / "Managed_ISOs", "archlinux-2026.08.01-x86_64.iso", key="arch",
                       flavor_id="standard", version="2026.08.01")
    lib._paused["the other row"] = DownloadTask("https://example.invalid/x.iso",
                                                older[:-len(".part")])
    _, task = run_update(installed)
    land(installed, ARCH, task)
    assert os.path.exists(older)


def test_a_drive_without_downloads_is_no_problem(tmp_path, monkeypatch):
    from src.ui import unfinished
    monkeypatch.setattr(unfinished, "find_partials", lambda folder: pytest.fail("a log entry"))
    assert unfinished.find_leftovers(str(tmp_path / "Managed_ISOs")) == []


def test_a_report_on_its_way_does_not_take_the_word_paused_away(installed, qapp):
    lib = installed.library
    task = start_tails(installed)
    task.downloaded_bytes, task.total_bytes, task.speed_mbps = 630 * MB, 1000 * MB, 31.0
    reporting = threading.Thread(target=lambda: lib.bridge.progress_signal.emit(TAILS, task))
    reporting.start()
    reporting.join()
    lib.download_cards[TAILS].btn_pause.click()
    qapp.processEvents()
    assert lib.download_cards[TAILS].meta.text() == "Paused at 63%  ·  630 of 1000 MB"
    assert not installed.catalog.rows["tails"].is_downloading("standard")


# --------------------------------------------- how much is there, told anew

def start_tails(ws, name=TAILS_ISO):
    lib = ws.library
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    task = new_task(ws, name, "7.1", "tails", "standard", "Tails")
    lib._on_ready_slot(TAILS, lib._download_tokens[TAILS], task)
    return task


def test_pausing_before_the_mirror_has_answered_loses_nothing(installed, tmp_path):
    leave_part(tmp_path / "Managed_ISOs", TAILS_ISO, 6 * MB, 10 * MB, key="tails",
               flavor_id="standard", version="7.1")
    lib = installed.library
    start_tails(installed)
    card = lib.download_cards[TAILS]
    card.btn_pause.click()
    assert card.meta.text() == "Paused at 60%  ·  6 of 10 MB" and card.progress.value() == 60


def test_what_failed_with_the_drive_is_listed_once_when_it_is_back(
        installed, tmp_path, monkeypatch):
    lib, folder = installed.library, tmp_path / "Managed_ISOs"
    leave_part(folder, NEW_ARCH_ISO, 6 * MB, 10 * MB, key="arch", flavor_id="standard",
               version="2026.10.01")
    leave_part(folder, TAILS_ISO, 3 * MB, 10 * MB, key="tails", flavor_id="standard",
               version="7.1")
    card, update = run_update(installed)
    new_one = start_tails(installed)
    there = [False]
    monkeypatch.setattr(lib.inventory_mgr, "present", lambda: there[0])
    for ck, task in ((ARCH, update), (TAILS, new_one)):
        lib._on_complete_slot(ck, False, "The drive was disconnected.", task)
    assert lib.away
    there[0] = True
    installed.refresh_drive()
    assert not lib.away and shown(installed) == {}
    assert card.meta.text() == "The drive was disconnected. 6 of 10 MB kept."
    assert lib.download_cards[TAILS].meta.text() == "The drive was disconnected. 3 of 10 MB kept."


@pytest.mark.parametrize("sidecar", [True, False])
def test_what_is_no_newer_than_the_iso_there_can_only_be_discarded(installed, tmp_path, sidecar):
    lib, older = installed.library, ARCH_ISO.replace("2026.09.01", "2026.08.01")
    part = leave_part(tmp_path / "Managed_ISOs", older, 6 * MB, **(dict(
        total=10 * MB, key="arch", flavor_id="standard", version="2026.08.01") if sidecar else {}))
    lib.refresh_installed_list()
    [row] = shown(installed).values()
    assert row.btn_resume.isHidden() and not row.btn_discard.isHidden()

    # Nor does an update that got nowhere speak for it.
    press_update(installed)
    lib._on_error_slot(ARCH, lib._not_newer(ARCH, "2026.09.01"))
    assert "kept" not in lib.cards[ARCH].meta.text() and len(shown(installed)) == 1
    list(shown(installed).values())[0].btn_discard.click()
    assert not os.path.exists(part)


def test_the_release_of_a_damaged_iso_can_be_gone_on_with(installed, tmp_path):
    lib = installed.library
    leave_part(tmp_path / "Managed_ISOs", ARCH_ISO, 600, 1000, key="arch", flavor_id="standard",
               version="2026.09.01")
    lib.refresh_installed_list()
    assert list(shown(installed).values())[0].btn_resume.isHidden()
    leave_part(tmp_path / "Managed_ISOs", ARCH_ISO.replace("09.01", "08.01"), 600, 1000,
               key="arch", flavor_id="standard", version="2026.08.01")
    lib.inventory_mgr.set_damaged(ARCH)
    lib.refresh_installed_list()
    assert {row.leftover.version: row.btn_resume.isHidden()
            for row in shown(installed).values()} == {"2026.08.01": True, "2026.09.01": False}


# --------------------------------------------- what it is to take the place of

NEWEST = "archlinux-2026.12.01-x86_64.iso"
SECOND = f"{ARCH}::archlinux-2026.10.01-x86_64"


@pytest.fixture
def two_archs(installed, tmp_path):
    """Two releases of one edition, the older of them under the plain key."""
    (tmp_path / "Managed_ISOs" / NEW_ARCH_ISO).write_bytes(b"x" * 1000)
    old = time.time() - 3600
    os.utime(tmp_path / "Managed_ISOs" / NEW_ARCH_ISO, (old, old))
    installed.library.tidy_managed()
    assert set(installed.library.cards) == {ARCH, DEBIAN, SECOND}
    return installed


def interrupted(ws, **about):
    leave_part(ws.library.inventory_mgr.managed_dir, NEWEST, 600, 1000, **about)
    ws.library.refresh_installed_list()
    [row] = shown(ws).values()
    row.btn_resume.click()
    return ws.library._replaces


def test_an_interrupted_update_goes_on_for_the_iso_it_was_for(two_archs):
    replaces = interrupted(two_archs, key="arch", flavor_id="standard", version="2026.12.01",
                           replaces=NEW_ARCH_ISO)
    assert replaces == {SECOND: NEW_ARCH_ISO}


@pytest.mark.parametrize("kept, goes", [("", NEW_ARCH_ISO), (SECOND, ARCH_ISO)])
def test_one_that_does_not_say_replaces_the_newest_that_is_not_kept(two_archs, kept, goes):
    if kept:
        two_archs.library.inventory_mgr.set_held(kept, True)
    replaces = interrupted(two_archs, key="arch", flavor_id="standard", version="2026.12.01")
    assert list(replaces.values()) == [goes]


@pytest.mark.parametrize("replaced", ["", "archlinux-2026.11.01-x86_64.iso"])
def test_with_nothing_to_replace_it_joins_the_others(two_archs, tmp_path, replaced):
    """A new download, or one whose ISO is gone. The others are there because
    somebody wants them."""
    lib = two_archs.library
    replaces = interrupted(two_archs, key="arch", flavor_id="standard", version="2026.12.01",
                           replaces=replaced)
    [(ck, file)] = replaces.items()
    assert file == "" and ck not in lib.cards and ck in lib.download_cards
    task = new_task(two_archs, NEWEST, "2026.12.01")
    lib._on_ready_slot(ck, lib._download_tokens[ck], task)
    land(two_archs, ck, task)
    assert {i.filename for i in lib.inventory_mgr.get_all_items() if i.key == "arch"} == {
        ARCH_ISO, NEW_ARCH_ISO, NEWEST}
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()
    assert not lib.download_cards


def adopted_meanwhile(ws, tmp_path):
    older = tmp_path / "Managed_ISOs" / "tails-amd64-7.0.iso"
    older.write_bytes(b"x" * 1000)
    os.utime(older, (time.time() - 3600,) * 2)
    ws.library.tidy_managed()
    return older


def test_an_iso_that_turns_up_during_a_pause_is_not_replaced(installed, tmp_path):
    lib = installed.library
    start_tails(installed)
    lib.download_cards[TAILS].btn_pause.click()
    adopted_meanwhile(installed, tmp_path)
    assert TAILS not in lib.cards, "the download would take it for the one it replaces"
    lib.download_cards[TAILS].btn_start.click()
    assert lib._replaces == {TAILS: ""}


def test_nor_is_one_that_turns_up_after_a_failure(installed, tmp_path):
    lib = installed.library
    start_tails(installed)
    lib._on_complete_slot(TAILS, False, "The mirror stopped responding.")
    older = adopted_meanwhile(installed, tmp_path)
    assert lib.cards[TAILS].item.filename == older.name
    lib.download_cards[TAILS].btn_start.click()
    [(ck, file)] = lib._replaces.items()
    assert file == "" and list(lib.download_cards) == [ck] and not lib.cards[TAILS].is_downloading
    assert "is on the drive already" in lib._not_newer(ck, "7.0")
    task = new_task(installed, TAILS_ISO, "7.1", "tails", "standard", "Tails")
    lib._on_ready_slot(ck, lib._download_tokens[ck], task)
    land(installed, ck, task)
    assert older.exists() and lib.cards[TAILS].item.filename == older.name


def test_a_download_writes_down_what_it_replaces(installed):
    _, task = run_update(installed)
    assert task.about["replaces"] == ARCH_ISO
