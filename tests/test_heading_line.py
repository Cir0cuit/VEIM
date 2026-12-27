"""The line under the library's heading, when several things happen at once."""
import threading

import pytest

pytest.importorskip("PySide6")

from src.core import downloader
from src.core.definitions import registry
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, DEBIAN, asked, installed, land, new_task, open_workspace, press_update, run_update, told)
from tests.test_bringing_in import WINDOWS_ISO, held_copies, here, until_quiet  # noqa: F401
from tests.test_verifying import gate, until  # noqa: F401 - fixture

WRITTEN = "1 download finished and written to the drive"
OFFLINE = ("Failed", "No internet connection.", True)


def test_nothing_is_called_written_once_something_new_runs(installed):
    """It is what tells that the drive can be unplugged."""
    lib = installed.library
    _, task = run_update(installed)
    land(installed, ARCH, task)
    assert lib.subtitle.text() == WRITTEN
    lib._on_catalog_install_request(registry().get_recipe("tails"), "standard")
    assert "written" not in lib.subtitle.text()


@pytest.mark.parametrize("shown_by", ["speed", "end"])
def test_a_download_shows_that_there_is_a_connection(installed, shown_by):
    lib = installed.library
    lib._on_check_slot(DEBIAN, *OFFLINE)
    assert "No internet connection" in lib.subtitle.text()
    _, task = run_update(installed)
    task.downloaded_bytes, task.total_bytes = 5000, 10_000      # found on the drive
    lib._on_progress_slot(ARCH, task)
    assert "No internet connection" in lib.subtitle.text()
    if shown_by == "speed":
        task.speed_mbps = 2.0
        lib._on_progress_slot(ARCH, task)
    else:
        land(installed, ARCH, task)
        lib._next_action()
        lib._refresh_subtitle()
    assert "No internet connection" not in lib.subtitle.text()


def test_verifying_that_ends_during_a_check_does_not_hide_it(installed, qapp, gate):
    lib = installed.library
    lib._verify_all()
    until(qapp, gate.reading.is_set)
    lib._handle_check_all()
    gate.open.set()
    until(qapp, lambda: not lib.verifier.is_busy)
    assert lib.subtitle.text() == "Checked 0 of 2"
    lib._on_check_slot(ARCH, "2026.10.01")
    lib._on_check_slot(DEBIAN, "13.1.0")
    assert lib.subtitle.text().startswith("2 ISOs verified")
    assert lib.subtitle.text().endswith("  ·  1 update available")


def test_a_check_without_a_connection_is_told_with_it(installed):
    lib = installed.library
    _, task = run_update(installed)
    lib._handle_check_all()
    land(installed, ARCH, task)
    assert lib.subtitle.text() == "Checked 0 of 1"
    lib._on_check_slot(DEBIAN, *OFFLINE)
    assert lib.subtitle.text() == f"{WRITTEN}  ·  No internet connection"


def test_a_saved_list_is_confirmed_whatever_runs(installed, here, monkeypatch, tmp_path_factory):
    held_copies(monkeypatch)
    lib, path = installed.library, str(tmp_path_factory.mktemp("lists") / "mine.json")
    monkeypatch.setattr(type(lib), "_ask_save_path", lambda self: path)
    lib.add_files([here(WINDOWS_ISO)])
    lib._save_list()
    assert lib.subtitle.text() == f"List of 2 distributions saved as {path}"
    _, task = run_update(installed)
    assert "saved" not in lib.subtitle.text()


def test_a_copy_cancelled_too_late_is_not_counted_with_the_next_round(
        installed, here, qapp, monkeypatch, tmp_path):
    lib = installed.library
    renaming, go, real = threading.Event(), threading.Event(), downloader.os.replace

    def replace(source, dest):
        if str(dest).endswith(WINDOWS_ISO):
            renaming.set()
            go.wait(10)
        return real(source, dest)
    monkeypatch.setattr(downloader.os, "replace", replace)
    lib.add_files([here(WINDOWS_ISO)])
    [ck] = lib.active_tasks
    assert renaming.wait(10)
    lib._cancel_download(ck)
    go.set()
    until_quiet(qapp, lib)
    assert (tmp_path / WINDOWS_ISO).exists()

    _, task = run_update(installed)
    land(installed, ARCH, task)
    assert lib.subtitle.text() == WRITTEN
