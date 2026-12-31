"""Update All: every update, one press, and at most one question."""
import os

import pytest

pytest.importorskip("PySide6")

from src.core import downloader, settings
from src.core.inventory import InventoryManager
from src.ui.transfers import SpacePlan
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, ARCH_NAME, DEBIAN, asked, land, new_task, open_workspace, told)

FEDORA, MINT = "fedora::workstation", "mint::cinnamon"
OLD = {ARCH: (ARCH_NAME, "2026.09.01", ARCH_ISO),
       DEBIAN: ("Debian Net Install", "13.1.0", "debian-13.1.0-amd64-netinst.iso"),
       FEDORA: ("Fedora Workstation", "43", "Fedora-Workstation-Live-43-1.6.x86_64.iso"),
       MINT: ("Linux Mint Cinnamon", "22.1", "linuxmint-22.1-cinnamon-64bit.iso")}
NEW = {ARCH: "2026.10.01", DEBIAN: "13.4.0", FEDORA: "44", MINT: "22.2"}


@pytest.fixture
def drive(open_workspace, tmp_path, monkeypatch):
    """Four ISOs of 1000 bytes with an update each, on a drive where `free`
    bytes are free less what is reserved. Every new release has `size` bytes."""
    import src.ui.transfers as transfers
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir()
    manager = InventoryManager(str(tmp_path))
    for ck, (name, version, filename) in OLD.items():
        (managed / filename).write_bytes(b"x" * 1000)
        manager.add_or_update(*ck.split("::"), name, version, filename, 1000,
                              url="https://example.invalid/x.iso")
    ws = open_workspace()
    ws.capacity = 1_000_000

    def free(_folder):
        used = sum(f.stat().st_size for f in managed.iterdir() if f.suffix == ".iso")
        return ws.capacity - used - downloader.reserved_bytes()
    monkeypatch.setattr(transfers, "free_for_download", free)
    for ck, version in NEW.items():
        ws.library._on_check_slot(ck, version, "")
    return ws


def ready(ws, ck, size=1000):
    """The worker of `ck` has found the release. Returns the transfer."""
    lib = ws.library
    key, flavor = ck.split("::")
    task = new_task(ws, f"{key}-new.iso", NEW[ck], key, flavor, OLD[ck][0])
    task.needed_bytes, task.size = size, size
    lib._on_ready_slot(ck, lib._download_tokens[ck], task)
    return task


def finish(ws, ck, task):
    downloader._reservations.pop(task, None)
    land(ws, ck, task, b"n" * task.size)


def running(ws):
    return ws.library.running_downloads()


def is_there(ws, ck):
    return os.path.exists(os.path.join(ws.library.inventory_mgr.managed_dir, OLD[ck][2]))


def test_the_drive_is_looked_at_once_for_all_of_them(drive, monkeypatch):
    """Regression: once more for each, seconds in all on a slow stick."""
    from src.ui import unfinished
    looks, real = [], unfinished.find_partials
    monkeypatch.setattr(unfinished, "find_partials",
                        lambda folder: looks.append(folder) or real(folder))
    drive.library.cards[ARCH].btn_update.click()
    one = len(looks)
    drive.library._cancel_download(ARCH)
    del looks[:]
    drive.library.btn_update_all.click()
    assert len(running(drive)) == 2 and len(drive.library.active_tasks) == 4
    assert len(looks) <= 2 * one
    assert drive.library.cards[FEDORA].meta.text() == "Waiting, next in line"


def test_a_change_to_one_iso_looks_at_no_other_file(drive, monkeypatch):
    lib = drive.library
    looked, real = [], lib.inventory_mgr.size_problem
    monkeypatch.setattr(lib.inventory_mgr, "size_problem",
                        lambda item: looked.append(item.key) or real(item))
    lib._hold(ARCH, True)
    assert looked == ["arch"]
    (drive.library.cards[DEBIAN])._size_problem = "The file is 3 bytes."
    lib._hold(ARCH, False)
    assert lib.cards[DEBIAN].size_problem, "what was found before is not forgotten"
    lib._refresh_rows()
    assert set(looked) == {"arch", "debian", "fedora", "mint"} and not lib.cards[
        DEBIAN].size_problem


def test_the_button_counts_what_it_would_update(drive):
    lib = drive.library
    assert lib.btn_update_all.text() == "Update All (4)" and lib.btn_update_all.isVisible()
    assert "4 updates available" in lib.subtitle.text()
    lib.inventory_mgr.set_held(ARCH, True)
    lib.inventory_mgr.skip_version(DEBIAN, "13.4.0")
    lib._refresh_rows()
    assert lib.btn_update_all.text() == "Update All (2)"
    assert "2 updates available" in lib.subtitle.text()

    lib.btn_update_all.click()
    assert set(lib.active_tasks) == {FEDORA, MINT}
    assert lib.btn_update_all.isHidden(), "it would do nothing more"


def test_no_button_without_updates(drive):
    lib = drive.library
    for ck, (_name, version, _file) in OLD.items():
        lib._on_check_slot(ck, version, "")
    assert lib.btn_update_all.isHidden()


def test_updates_that_fit_run_two_at_a_time_and_ask_nothing(drive, asked):
    lib = drive.library
    lib.btn_update_all.click()
    order = list(lib.active_tasks)
    assert running(drive) == order[:2] and len(order) == 4
    for ck in order:
        assert ck in running(drive)
        finish(drive, ck, ready(drive, ck))
    assert asked == [] and lib.active_tasks == {}
    assert not any(is_there(drive, ck) for ck in OLD)


@pytest.fixture
def tight(drive):
    """No two of the new releases fit beside all the old ones, and not one."""
    drive.capacity = 4000 + 500
    drive.library.btn_update_all.click()
    drive.order = list(drive.library.active_tasks)
    return drive


def test_what_does_not_fit_is_asked_about_once_when_the_rest_is_done(tight, asked):
    lib = tight.library
    asked.answer = True
    for ck in tight.order[:3]:
        ready(tight, ck)
    assert asked == [] and running(tight) == [tight.order[3]]
    assert lib.cards[tight.order[0]].meta.text().startswith("Waiting for the others")
    assert all(is_there(tight, ck) for ck in OLD)
    ready(tight, tight.order[3])

    [question] = asked
    assert question.startswith("4 updates fit only once the ISO they replace is deleted.")
    assert f"{ARCH_NAME}: {ARCH_ISO} (0.00 GB)" in question
    assert all(filename in question for _name, _version, filename in OLD.values())
    assert "[Delete Old ISOs and Download] [Cancel]" in question

    for index, ck in enumerate(tight.order):
        assert is_there(tight, ck), "deleted before the mirror was asked again"
        # One at a time: the others keep their old ISO until their turn.
        task = ready(tight, ck)
        assert running(tight) == [ck] and hasattr(task, "callbacks")
        assert [is_there(tight, other) for other in tight.order] == \
            [False] * (index + 1) + [True] * (3 - index)
        finish(tight, ck, task)
    assert len(asked) == 1 and lib.active_tasks == {}
    assert {c.item.version for c in lib.cards.values()} == set(NEW.values())


def test_no_leaves_every_old_iso(tight, asked, monkeypatch):
    from src.ui import making_room
    alerts = []
    monkeypatch.setattr(making_room.QApplication, "alert", staticmethod(alerts.append))
    for ck in tight.order:
        ready(tight, ck)
    assert len(asked) == 1 and tight.library.active_tasks == {}
    assert alerts == [tight.window()], "nobody may be looking"
    assert all(is_there(tight, ck) for ck in OLD)
    assert all("Not enough space for the new release" in c.meta.text()
               for c in tight.library.cards.values())


def test_one_alone_is_asked_about_by_name(drive, asked):
    drive.capacity = 4000 + 500
    for ck in (DEBIAN, FEDORA, MINT):
        drive.library.inventory_mgr.set_held(ck, True)
    drive.library._refresh_rows()
    drive.library.btn_update_all.click()
    ready(drive, ARCH)
    [question] = asked
    assert f"download the new {ARCH_NAME} beside the current one" in question


def test_room_made_by_the_others_needs_no_question(drive, asked):
    """An old ISO goes when its update lands, and leaves its room."""
    drive.capacity = 4000 + 1200
    lib = drive.library
    lib.btn_update_all.click()
    order = list(lib.active_tasks)
    first = ready(drive, order[0], size=100)
    for ck in order[1:]:
        ready(drive, ck, size=1200)
    assert running(drive) == [order[0]] and asked == []
    finish(drive, order[0], first)
    # 2100 free now: one after the other, and each leaves 200 less.
    for ck in order[1:]:
        task = ready(drive, ck, size=1200)
        assert running(drive) == [ck] and is_there(drive, ck)
        finish(drive, ck, task)
    assert asked == [] and lib.active_tasks == {}


def test_what_fits_nowhere_fails_without_a_question(drive, asked):
    drive.capacity = 4000 + 500
    drive.library.btn_update_all.click()
    order = list(drive.library.active_tasks)
    for ck in order:
        ready(drive, ck, size=9000)
    assert asked == [] and drive.library.active_tasks == {}
    assert all("Not enough space on the drive" in c.meta.text()
               for c in drive.library.cards.values())


def test_the_worker_leaves_what_may_fit_later_to_the_library(drive, monkeypatch):
    """Only what no waiting can help ends there and then."""
    import src.ui.transfers as transfers
    monkeypatch.setattr(transfers, "probe_size", lambda url, session=None: 9000)
    drive.capacity = 4000 + 500
    lib = drive.library
    plan = lib._space_plan(ARCH, new_task(drive))
    assert isinstance(plan, transfers.NoRoom)
    new_one = lib._space_plan("tails::standard", new_task(drive))
    assert isinstance(new_one, str) and not isinstance(new_one, transfers.NoRoom)


def test_failures_after_the_question_open_no_window(tight, asked, told):
    asked.answer = True
    for ck in tight.order:
        ready(tight, ck)
    lib = tight.library
    for ck in tight.order:
        ready(tight, ck)
        lib._on_complete_slot(ck, False, "The mirror stopped responding.")
    assert len(asked) == 1 and told == []
    assert set(lib.download_cards) == set(OLD) and lib.cards == {}
    assert all("no longer on the drive" in c.meta.text() for c in lib.download_cards.values())


def test_one_set_aside_can_be_called_off(tight, asked, tmp_path):
    lib = tight.library
    ck = tight.order[0]
    task = ready(tight, ck)
    part = tmp_path / "Managed_ISOs" / (os.path.basename(task.dest_path) + ".part")
    part.write_bytes(b"half")
    lib.cards[ck].btn_cancel.click()
    assert ck not in lib.active_tasks and ck not in lib._aside
    assert part.exists() and is_there(tight, ck)


def test_a_download_started_meanwhile_goes_first(tight, asked):
    from src.core.definitions import registry
    lib = tight.library
    for ck in tight.order[:3]:
        ready(tight, ck)
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    ready(tight, tight.order[3])
    assert asked == [] and running(tight) == ["tails::standard"]
    lib._on_error_slot("tails::standard", "mirror timed out")
    assert len(asked) == 1


def test_a_download_started_while_the_question_had_to_wait_goes_first(tight, asked):
    from src.core.definitions import registry
    lib = tight.library
    lib._asking = True              # the one about leaving stands
    for ck in tight.order:
        ready(tight, ck)
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    lib._asking = False
    lib._ask_next()
    assert asked == [] and running(tight) == ["tails::standard"]
    lib._on_error_slot("tails::standard", "mirror timed out")
    assert len(asked) == 1


def test_what_fitted_a_moment_ago_is_not_deleted_for_without_asking(tight, asked, monkeypatch):
    lib = tight.library
    real, answers = lib._plan_again, [None]
    for ck in tight.order[:3]:
        ready(tight, ck)
    monkeypatch.setattr(lib, "_plan_again",
                        lambda ck, needed, *free: answers.pop(0) if answers and lib.queue.is_only_aside
                        else real(ck, needed))
    ready(tight, tight.order[3])
    assert answers == [] and asked == [] and running(tight) == [tight.order[0]]
    ready(tight, tight.order[0])
    assert len(asked) == 1
    assert all(is_there(tight, ck) for ck in OLD)


def test_one_that_had_to_wait_in_line_is_not_asked_about_in_between(drive, asked):
    """Whoever pressed Update an hour ago is not in front of the screen."""
    settings.set("parallel_downloads", 1)
    drive.capacity = 4000 + 1500
    lib = drive.library
    lib.cards[ARCH].btn_update.click()
    lib.cards[DEBIAN].btn_update.click()
    lib.cards[FEDORA].btn_update.click()
    finish(drive, ARCH, ready(drive, ARCH))
    ready(drive, DEBIAN, size=2000)
    assert asked == [] and running(drive) == [FEDORA]
    lib._on_error_slot(FEDORA, "mirror timed out")
    assert len(asked) == 1 and "Debian Net Install" in asked[0]


def test_leaving_under_the_question_deletes_nothing(tight, monkeypatch):
    lib = tight.library
    monkeypatch.setattr(lib, "_ask_reclaim_all", lambda plans: lib.shutdown() or True)
    for ck in tight.order:
        ready(tight, ck)
    assert all(is_there(tight, ck) for ck in OLD)


def test_an_unreadable_inventory_stops_it(drive, tmp_path):
    (tmp_path / "Managed_ISOs" / "veim_inventory.json").write_text("{broken")
    drive.library.btn_update_all.click()
    assert drive.library.active_tasks == {}
    assert "could not be read" in drive.library.notices.text("inventory")


def test_the_plan_is_made_anew_for_each(tight, asked, monkeypatch):
    """The room went to something else after the answer."""
    asked.answer = True
    for ck in tight.order:
        ready(tight, ck)
    first, second = tight.order[:2]
    task = ready(tight, first)
    tight.capacity -= 900           # somebody copied a file onto the drive
    finish(tight, first, task)
    ready(tight, second)
    assert is_there(tight, second), "deleted although the update does not fit even so"
    assert "Not enough space on the drive" in tight.library.cards[second].meta.text()
    assert not isinstance(tight.library._plan_now(second, 1000), SpacePlan)


def test_two_isos_of_one_edition_fetch_its_release_once(drive, tmp_path, asked, told):
    lib, older = drive.library, "archlinux-2026.08.01-x86_64.iso"
    (tmp_path / "Managed_ISOs" / older).write_bytes(b"y" * 1000)
    second = f"{ARCH}::{older}"
    lib.inventory_mgr.add_or_update("arch", "standard", "Arch Linux", "2026.08.01", older, 1000,
                                    ck=second, replaces="")
    lib._refresh_rows()
    lib._on_check_slot(second, NEW[ARCH])
    assert lib.cards[second].wants_update and lib.btn_update_all.text() == "Update All (4)"
    assert "4 updates available" in lib.subtitle.text()

    lib.btn_update_all.click()
    assert set(lib.active_tasks) == set(OLD), "the older one as well"
    assert lib.btn_update_all.isHidden()
    for ck in list(lib.active_tasks):
        finish(drive, ck, ready(drive, ck))
    assert "failed" not in lib.subtitle.text() and lib.btn_update_all.isHidden()
    assert lib.cards[second].item.version == "2026.08.01"
    assert (tmp_path / "Managed_ISOs" / older).exists()
