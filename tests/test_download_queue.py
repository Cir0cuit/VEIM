"""Whose turn it is to download, and what is said meanwhile."""
import os
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from src.core import settings
from src.core.definitions import registry
from src.ui.components import time_left
from src.ui import download_queue
from src.ui.download_queue import DONE, FAILED, GONE, DownloadQueue, waiting_text
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, DEBIAN, asked, installed, land, new_task, open_workspace, press_update, told)

MB = 1024 ** 2
SHIPPED_DEFAULT = download_queue.PARALLEL_DEFAULT       # before conftest.py sets its own


def task(done, total, network=0.0, stick=0.0):
    """`network` and `stick` in MB/s, as this download gets them now."""
    return SimpleNamespace(downloaded_bytes=done * MB, total_bytes=total * MB, pace=(
        1 / network / MB, 1 / stick / MB if stick else 0.0) if network else None)


@pytest.fixture
def queue(qapp):
    """A queue whose downloads only note that they were started."""
    queue = DownloadQueue(ready=lambda: queue.is_ready)
    queue.is_ready = True
    queue.started, queue.rounds = [], []
    queue.finished.connect(lambda *counts: queue.rounds.append(counts))
    queue.put = lambda name, **kw: queue.add(name, lambda: queue.started.append(name), **kw)
    return queue


def test_two_run_and_the_next_starts_when_one_ends(queue):
    for name in "abcd":
        queue.put(name)
    assert queue.started == ["a", "b"] and queue.waiting == ["c", "d"]
    assert queue.running == 2 and queue.is_waiting("c") and not queue.is_waiting("a")

    queue.end("b", DONE)
    assert queue.started == ["a", "b", "c"]
    queue.end("d", GONE)            # called off before its turn
    queue.end("a", FAILED)
    assert queue.started == ["a", "b", "c"] and queue.rounds == []
    queue.end("c", DONE)
    assert queue.rounds == [(2, 1)]


def test_one_runs_at_a_time_unless_the_user_chose_more(queue, monkeypatch):
    monkeypatch.setattr(download_queue, "PARALLEL_DEFAULT", SHIPPED_DEFAULT)
    queue.put("a")
    queue.put("b")
    assert queue.started == ["a"]
    queue.end("a", DONE)
    assert queue.started == ["a", "b"]


def test_several_go_in_line_together(queue):
    told = []
    queue.turns_changed.connect(lambda: told.append(queue.waiting))
    with queue.several():
        for name in "abcd":
            queue.put(name)
        assert queue.started == [] and told == []
    assert queue.started == ["a", "b"] and told == [["c", "d"]]
    assert queue.is_unattended("c") and not queue.is_unattended("a")


@pytest.mark.parametrize("chosen, runs", [(1, 1), (4, 4), (99, 4), (0, 1), ("3", 2)])
def test_the_user_chooses_how_many_run(queue, chosen, runs):
    settings.set("parallel_downloads", chosen)
    for name in "abcdef":
        queue.put(name)
    assert len(queue.started) == runs


def test_one_that_ends_at_once_does_not_hold_up_the_others(queue):
    settings.set("parallel_downloads", 1)
    queue.put("a")
    queue.add("b", lambda: queue.end("b", FAILED))
    queue.put("c")
    queue.end("a", DONE)
    assert queue.started == ["a", "c"]


def test_without_a_drive_they_go_on_waiting(queue):
    queue.is_ready = False
    queue.put("a")
    assert queue.started == [] and queue.waiting == ["a"]
    queue.is_ready = True
    queue.advance()
    assert queue.started == ["a"]


def test_the_counts_are_those_of_one_round(queue):
    queue.put("a")
    queue.end("a", DONE)
    queue.advance()                 # the drive came back: nothing has ended
    assert queue.rounds == [(1, 0)] and queue.done == 1
    queue.put("b")
    assert (queue.done, queue.total) == (0, 1)


def test_what_is_set_aside_comes_last_and_runs_alone(queue):
    left = []
    queue.only_aside.connect(lambda: left.append(1))
    for name in "abc":
        queue.put(name)
    queue.set_aside("a")
    assert queue.started == ["a", "b", "c"], "it kept its place among those that run"
    queue.end("b", DONE)
    assert left == []
    queue.end("c", DONE)
    assert left == [1] and queue.rounds == [] and queue.is_only_aside

    queue.take_back("a", lambda: queue.started.append("a again"))
    queue.put("d")
    assert queue.started[-1] == "a again", "something ran beside it"
    queue.end("a", DONE)
    assert queue.started[-1] == "d"


def test_only_who_had_to_wait_is_not_expected_to_be_there(queue):
    queue.put("a")
    queue.put("b", unattended=True)
    queue.put("c")
    assert [queue.is_unattended(n) for n in "abc"] == [False, True, True]


def test_how_far_all_of_it_is(queue):
    assert queue.fraction is None
    for name in "abcd":
        queue.put(name)
    assert queue.fraction is None, "nothing is known of any of them"
    queue.attach("a", task(50, 100))
    assert queue.fraction == pytest.approx(0.125)
    queue.end("a", DONE)
    assert queue.fraction == 0.25
    queue.attach("b", task(100, 100))
    assert queue.fraction < 0.5, "counted as done while it is still being checked"
    queue.end("b", FAILED)
    assert queue.fraction == pytest.approx(1 / 3), "one that failed is no part of what is left"


def test_the_time_left_counts_those_that_wait(queue):
    queue.put("a")
    queue.put("b")
    queue.put("c", expected=300 * MB)
    queue.put("d")
    assert queue.seconds_left is None
    queue.attach("a", task(100, 200, 5))
    queue.attach("b", task(0, 400, 5))
    queue._on_tick()
    # 100 + 400 of the running ones, 300, and the average of what is known,
    # through a connection of 10 MB/s; the last one has it for itself.
    assert queue.seconds_left == pytest.approx((100 + 400 + 300 + 300) / 10)


def test_downloads_to_one_stick_speed_up_when_others_end(queue):
    queue.put("a")
    queue.put("b")
    queue.attach("a", task(0, 1000, 1e6, stick=5))
    queue.attach("b", task(0, 6000, 1e6, stick=5))
    queue._on_tick()
    assert queue.seconds_left == pytest.approx(7000 / 10, rel=0.01)


def test_a_slow_mirror_stays_slow_when_others_end(queue):
    """Regression: all bytes by all speeds promised the end long before it."""
    queue.put("a")
    queue.put("b")
    queue.attach("a", task(0, 4000, 1))
    queue.attach("b", task(0, 100, 10))
    queue._on_tick()
    assert queue.seconds_left == pytest.approx(4000)


def test_the_time_left_waits_until_the_drive_is_known_and_then_stays(queue):
    """Regression: minutes, from the speed of the network alone, for a quarter
    of an hour; and again with every file of the round."""
    queue.put("a")
    queue.attach("a", task(0, 1000))
    queue._on_tick()
    assert queue.seconds_left is None
    queue.attach("a", task(500, 1000, 20, stick=5))
    queue.put("b", expected=1000 * MB)
    queue._on_tick()
    assert queue.seconds_left is not None
    queue.end("a", DONE)
    queue.attach("b", task(0, 1000))
    queue._on_tick()
    assert queue.seconds_left is not None, "nothing is told while the next one starts"


def test_one_that_is_being_verified_keeps_its_place(queue):
    for name in "abc":
        queue.put(name, expected=100 * MB)
    queue.attach("a", task(100, 100))
    queue.attach("b", task(0, 100, 10))
    queue._on_tick()
    assert queue.seconds_left == pytest.approx(20), "both through a connection of 10 MB/s"


@pytest.mark.parametrize("seconds, says", [
    (None, ""), (5, "less than a minute left"), (60, "1 min left"), (700, "12 min left"),
    (3600, "1 h left"), (3601, "1 h 1 min left"), (3599, "1 h left")])
def test_the_time_left_in_words(seconds, says):
    assert time_left(seconds) == says


@pytest.mark.parametrize("position, says", [
    (1, "Waiting, next in line"), (2, "Waiting, 2nd in line"), (3, "Waiting, 3rd in line"),
    (4, "Waiting, 4th in line"), (11, "Waiting, 11th in line"), (22, "Waiting, 22nd in line")])
def test_the_place_in_line_in_words(position, says):
    assert waiting_text(position) == says


# --------------------------------------------------------- in the library

@pytest.fixture
def full(installed):
    """Two downloads running, and three editions in line: Arch, which is an
    update, then two new ones."""
    lib = installed.library
    for key, flavor in (("ubuntu", "desktop"), ("mint", "cinnamon")):
        lib._on_catalog_install_request(registry().get_recipe(key), flavor)
    press_update(installed)
    for key, flavor in (("fedora", "workstation"), ("tails", "standard")):
        lib._on_catalog_install_request(registry().get_recipe(key), flavor)
    return installed


def test_a_row_says_its_place_and_moves_up(full):
    lib = full.library
    card = lib.cards[ARCH]
    assert card.meta.text() == "Waiting, next in line"
    assert not card.btn_cancel.isHidden() and card.progress.maximum() == 100
    assert lib.download_cards["fedora::workstation"].meta.text() == "Waiting, 2nd in line"
    assert full.catalog.rows["fedora"].note.text() == "Waiting, 2nd in line"
    assert lib.download_cards["ubuntu::desktop"].meta.text() == "Starting…"
    assert len(lib.active_tasks) == 5, "tidying has to leave their editions alone"
    assert ("arch", "standard") in lib._busy_editions()

    lib._cancel_download("ubuntu::desktop")
    assert card.meta.text() == "Starting…" and card.progress.maximum() == 0
    assert lib.download_cards["fedora::workstation"].meta.text() == "Waiting, next in line"
    lib._on_error_slot("mint::cinnamon", "mirror timed out")
    assert full.catalog.rows["fedora"].note.text() == "Starting…"


def test_the_release_is_looked_up_when_its_turn_comes(installed, monkeypatch):
    from src.ui.dashboard import DashboardView
    looked_up = []
    monkeypatch.setattr(DashboardView, "_worker_fetch_and_start_download",
                        lambda self, recipe, *a: looked_up.append(recipe.key))
    settings.set("parallel_downloads", 1)
    lib = installed.library
    for key, flavor in (("ubuntu", "desktop"), ("mint", "cinnamon")):
        lib._on_catalog_install_request(registry().get_recipe(key), flavor)
    _until(lambda: looked_up)
    assert looked_up == ["ubuntu"]
    lib._cancel_download("ubuntu::desktop")
    _until(lambda: len(looked_up) == 2)
    assert looked_up == ["ubuntu", "mint"]


def _until(condition):
    deadline = time.monotonic() + 5
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)


def test_an_update_stays_in_reach_when_its_old_iso_goes(full, tmp_path):
    """Regression: the row went with the file, and the transfer ran on with no
    way to follow or stop it."""
    lib = full.library
    os.remove(tmp_path / "Managed_ISOs" / ARCH_ISO)
    lib.refresh()
    assert ARCH not in lib.cards
    card = lib.download_cards[ARCH]
    assert card.meta.text() == "Waiting, next in line"
    lib._cancel_download("ubuntu::desktop")
    assert card.meta.text() == "Starting…"
    card.btn_action.click()
    assert ARCH not in lib.active_tasks and ARCH not in lib.download_cards


def test_one_called_off_in_line_leaves_an_earlier_partial_file(full, tmp_path):
    part = tmp_path / "Managed_ISOs" / "archlinux-2026.10.01-x86_64.iso.part"
    part.write_bytes(b"half")
    full.library.cards[ARCH].btn_cancel.click()
    assert part.exists() and not full.library.cards[ARCH].is_downloading
    assert ARCH not in full.library.active_tasks
    assert full.library.download_cards["fedora::workstation"].meta.text() == \
        "Waiting, next in line"


def test_leaving_counts_what_runs_and_names_what_waits(full, asked):
    full.sidebar.btn_change.click()
    [question] = asked
    assert question.startswith("2 downloads are running.\n")
    assert "3 more are waiting and will not start." in question


def test_what_waits_starts_when_the_drive_is_back(full, monkeypatch):
    lib = full.library
    with monkeypatch.context() as patch:
        patch.setattr(lib.inventory_mgr, "present", lambda: False)
        lib._on_error_slot("ubuntu::desktop", "The drive was disconnected.")
        lib._on_error_slot("mint::cinnamon", "The drive was disconnected.")
        assert lib.away and lib.running_downloads() == []
        assert lib.cards[ARCH].meta.text() == "Waiting, next in line"

    full.refresh_drive()
    assert lib.running_downloads() == [ARCH, "fedora::workstation"]


def test_a_finished_update_lets_the_next_one_start(installed):
    settings.set("parallel_downloads", 1)
    lib = installed.library
    press_update(installed)
    press_update(installed, DEBIAN, "13.4.0")
    task = new_task(installed)
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    assert lib.queue.is_waiting(DEBIAN)
    land(installed, ARCH, task)
    assert lib.cards[DEBIAN].meta.text() == "Starting…"
