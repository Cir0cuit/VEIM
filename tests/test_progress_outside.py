"""What says how far the downloads are while nobody looks at their rows."""
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint

from src.core import settings
from src.core.definitions import registry
from src.ui import window_progress
from src.ui.window_progress import WINDOW_TITLE
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, DEBIAN, asked, installed, land, new_task, open_workspace, press_update, run_update, told)

MB = 1024 ** 2
NEW_DEBIAN = dict(filename="debian-13.4.0-amd64-netinst.iso", version="13.4.0", key="debian",
                  flavor="netinst", name="Debian Net Install")


class Outside:
    """What the taskbar button was told, and how often it was made to flash."""

    def __init__(self):
        self.bar, self.alerts = [], []


@pytest.fixture
def outside(monkeypatch):
    seen = Outside()
    monkeypatch.setattr(window_progress.taskbar, "set_progress",
                        lambda window, fraction, state="normal": seen.bar.append((fraction, state)))
    monkeypatch.setattr(window_progress.QApplication, "alert",
                        staticmethod(lambda window, *a: seen.alerts.append(window)))
    return seen


@pytest.fixture
def behind(installed, monkeypatch):
    """The window is not the active one."""
    monkeypatch.setattr(type(installed.window()), "isActiveWindow", lambda self: False)
    return installed


def moved_on(task, done, total, speed=10.0):
    task.downloaded_bytes, task.total_bytes = done * MB, total * MB
    task.speed_mbps, task.pace = speed, (1 / speed / MB, 0.0)


def test_the_title_and_the_taskbar_follow(installed, outside, awake):
    lib = installed.library
    press_update(installed)
    assert installed.windowTitle() == WINDOW_TITLE and outside.bar[-1] == (None, "busy")
    assert awake[-1] is True
    task = new_task(installed)
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    moved_on(task, 43, 100)
    lib.queue._tick.timeout.emit()
    assert installed.windowTitle() == f"43%  ·  {WINDOW_TITLE}"
    assert outside.bar[-1] == (pytest.approx(0.43), "normal")

    land(installed, ARCH, task)
    assert installed.windowTitle() == WINDOW_TITLE and outside.bar[-1] == (None, "normal")
    assert awake[-1] is False


def test_a_silent_mirror_is_said(installed, monkeypatch):
    """Regression: the last speed stood on the row for as long as nothing came."""
    lib = installed.library
    card, task = run_update(installed)
    moved_on(task, 40, 100)
    lib._on_progress_slot(ARCH, task)
    assert "10.0 MB/s" in card.meta.text() and lib.queue._estimate() == pytest.approx(6)

    silence = 4
    monkeypatch.setattr(type(task), "stalled_seconds", property(lambda self: silence))
    lib.queue._tick.timeout.emit()
    assert "10.0 MB/s" in card.meta.text()
    silence = 6
    lib.queue._tick.timeout.emit()
    assert card.meta.text() == "Waiting for the mirror…  ·  40 of 100 MB"
    assert installed.catalog.rows["arch"]._downloading["standard"] is task
    assert lib.queue._estimate() is None, "estimated from a speed that is no more"
    silence = 0
    lib._on_progress_slot(ARCH, task)
    assert "10.0 MB/s" in card.meta.text()


def test_a_small_window_cuts_the_speed_off_and_not_the_time(installed):
    card, task = run_update(installed)
    moved_on(task, 40, 100)
    task.eta_seconds = 200
    installed.library._on_progress_slot(ARCH, task)
    text = card.meta.text()
    assert text.index("min left") < text.index("of 100 MB") < text.index("MB/s")


def test_a_paused_download_lets_the_computer_sleep(installed, awake):
    card, _ = run_update(installed)
    card.btn_pause.click()
    assert awake[-1] is False


@pytest.mark.parametrize("ended", ["left", "done"])
def test_nothing_stays_behind_on_leaving(installed, awake, asked, outside, ended):
    asked.answer = True
    _, task = run_update(installed)
    if ended == "done":
        land(installed, ARCH, task)
    installed.sidebar.btn_change.click()
    assert awake[-1] is False and outside.bar[-1][0] is None
    assert installed.windowTitle() == WINDOW_TITLE


def test_the_sidebar_counts_them_and_leads_to_them(installed, qapp):
    lib, summary = installed.library, installed.sidebar.downloads
    assert summary.isHidden()
    settings.set("parallel_downloads", 1)
    _, task = run_update(installed)
    moved_on(task, 40, 100)
    lib.queue._tick.timeout.emit()
    assert summary.isVisible() and summary.accessibleName() == "40% done  ·  less than a minute left"

    press_update(installed, DEBIAN, "13.4.0")
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    installed.go_to("catalog")
    land(installed, ARCH, task)
    assert summary.accessibleName() == "1 of 3 done  ·  less than a minute left" and summary.bar.value() == 33
    lib._on_error_slot(DEBIAN, "mirror timed out")
    assert summary.accessibleName() == "1 of 3 done  ·  1 failed  ·  less than a minute left"
    assert summary.label.text().replace("\u00a0", " ").replace("\n", "  ·  ") == summary.accessibleName()

    summary.click()
    assert installed.stack.currentWidget() is lib
    lib._on_error_slot("tails::standard", "mirror timed out")
    assert summary.isHidden()


def test_the_sidebar_leads_to_a_row_far_down_a_filtered_list(installed, qapp):
    lib = installed.library
    installed.resize(920, 260)
    qapp.processEvents()
    run_update(installed, DEBIAN, **NEW_DEBIAN)
    lib.filter.setText("arch")
    assert lib.cards[DEBIAN].isHidden()
    installed.sidebar.downloads.click()
    qapp.processEvents()
    card, view = lib.cards[DEBIAN], lib.scroll.viewport()
    assert view.rect().contains(card.geometry().translated(
        card.parentWidget().mapTo(view, QPoint(0, 0))))
    lib._cancel_download(DEBIAN)
    qapp.processEvents()
    lib.scroll.verticalScrollBar().setValue(0)
    lib.show_downloads()                    # nothing to show, nothing moves
    assert lib.scroll.verticalScrollBar().value() == 0


def test_the_sidebar_is_quiet_about_them_without_the_drive(installed, monkeypatch):
    lib, summary = installed.library, installed.sidebar.downloads
    run_update(installed)
    assert summary.isVisible()
    monkeypatch.setattr(lib.inventory_mgr, "present", lambda: False)
    installed.refresh_drive()
    lib.queue._tick.timeout.emit()
    assert lib.away and summary.isHidden()


def test_the_window_asks_for_attention_when_the_last_one_ends(behind, outside):
    settings.set("parallel_downloads", 1)
    lib = behind.library
    _, first = run_update(behind)
    press_update(behind, DEBIAN, "13.4.0")
    land(behind, ARCH, first)
    assert outside.alerts == [], "there is more to come"
    second = new_task(behind, **NEW_DEBIAN)
    lib._on_ready_slot(DEBIAN, lib._download_tokens[DEBIAN], second)
    land(behind, DEBIAN, second)
    assert outside.alerts == [behind]


def test_the_window_asks_for_attention_when_one_fails(behind, outside, qapp):
    from PySide6.QtCore import Qt
    lib = behind.library
    run_update(behind)
    press_update(behind, DEBIAN, "13.4.0")
    lib._on_error_slot(ARCH, "mirror timed out")
    assert len(outside.alerts) == 1 and outside.bar[-1][1] != "error", "another one runs"
    lib._on_error_slot(DEBIAN, "mirror timed out")
    assert outside.bar[-1] == (1.0, "error"), "red until it is looked at"
    qapp.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    assert outside.bar[-1] == (None, "normal")


def test_nothing_flashes_in_front_of_the_user(installed, outside, monkeypatch):
    monkeypatch.setattr(type(installed), "isActiveWindow", lambda self: True)
    run_update(installed)
    installed.library._on_error_slot(ARCH, "mirror timed out")
    assert outside.alerts == []


def test_one_called_off_needs_no_attention(behind, outside):
    card, _ = run_update(behind)
    card.btn_cancel.click()
    assert outside.alerts == [] and "finished" not in behind.library.subtitle.text()


# ------------------------------------------------------- "written to the drive"

def finish_both(ws):
    """Two updates, both running at once, and the first one landed."""
    lib = ws.library
    _, first = run_update(ws)
    _, second = run_update(ws, DEBIAN, **NEW_DEBIAN)
    land(ws, ARCH, first)
    return lib, second


def test_it_is_said_once_all_are_on_the_drive_and_until_the_next_action(installed):
    from PySide6.QtCore import Qt
    lib, second = finish_both(installed)
    assert "finished" not in lib.subtitle.text()
    land(installed, DEBIAN, second)
    assert lib.subtitle.text() == "2 downloads finished and written to the drive"
    lib._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert "written to the drive" in lib.subtitle.text(), "gone before it could be read"
    lib._handle_check_all()
    assert "written" not in lib.subtitle.text()


def test_one_that_failed_is_not_counted_with_them(installed):
    lib, second = finish_both(installed)
    lib._on_complete_slot(DEBIAN, False, "mirror timed out", second)
    assert lib.subtitle.text() == "1 download finished and written to the drive  ·  1 failed"


def test_it_is_not_said_when_the_drive_does_not_know_of_them(installed, monkeypatch):
    from src.core import inventory
    lib, second = finish_both(installed)

    def refuse(path, data):
        raise PermissionError(13, "locked")
    monkeypatch.setattr(inventory, "write_whole", refuse)
    land(installed, DEBIAN, second)
    assert lib.inventory_mgr.unrecorded and lib.active_tasks == {}
    assert "written to the drive" not in lib.subtitle.text()


def test_it_waits_for_one_that_still_holds_its_file(installed):
    """Cancelled, but its thread is not done with the drive yet."""
    lib = installed.library
    settings.set("parallel_downloads", 3)
    lib, second = finish_both(installed)
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    third = new_task(installed, "tails.iso", "7.1", "tails", "standard", "Tails")
    lib._on_ready_slot("tails::standard", lib._download_tokens["tails::standard"], third)
    lib._cancel_download("tails::standard")
    land(installed, DEBIAN, second)
    assert "written" not in lib.subtitle.text()
    third.callbacks["completion_callback"](False, "Cancelled by user")
    assert lib.subtitle.text() == "2 downloads finished and written to the drive"
