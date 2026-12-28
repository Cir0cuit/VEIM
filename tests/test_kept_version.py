"""Fetching a kept or skipped ISO again, when the catalog has only another version."""
import pytest

pytest.importorskip("PySide6")

from src.core.definitions import registry
from src.core.recipe_base import DownloadInfo
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, ARCH_NAME, NEW_ARCH_ISO, asked, found_again, installed, new_task,
    open_workspace, told)
from tests.test_round_of_downloads import WORKER, mirror  # noqa: F401 - fixture
from tests.test_verifying import on_drive, record, until


def changed(ws, tmp_path, **values):
    """Its file is not the one that was recorded. That is no proof of damage."""
    (tmp_path / "Managed_ISOs" / ARCH_ISO).write_bytes(b"x" * 1500)
    return record(ws, ARCH, **values)


def found(ws, version="2026.10.01", filename=NEW_ARCH_ISO, needed=0):
    """The release was looked up. Returns the transfer."""
    lib, task = ws.library, new_task(ws, filename, version)
    task.needed_bytes = needed
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    return task


@pytest.mark.parametrize("replace", [False, True])
def test_a_kept_iso_is_not_replaced_without_asking(installed, qapp, monkeypatch, mirror,
                                                   tmp_path, asked, replace):
    lib, folder = installed.library, tmp_path / "Managed_ISOs"
    monkeypatch.setattr(type(lib), "_worker_fetch_and_start_download", WORKER)
    monkeypatch.setattr(registry().get_recipe("arch"), "fetch_download_info",
                        lambda flavor: DownloadInfo(version="2026.10.01", filename=NEW_ARCH_ISO,
                                                    url=f"{mirror}/arch.iso"), raising=False)
    asked.answer = replace
    card = changed(installed, tmp_path, held=True)
    assert card.btn_update.text() == "Download Again" and "asks first" in card.btn_update.toolTip()
    card.btn_update.click()
    until(qapp, lambda: not lib.active_tasks and not lib._threads, 30)

    [question] = asked
    assert f"{ARCH_NAME} is kept at 2026.09.01. Replace it with 2026.10.01?" in question
    assert ARCH_ISO in question and "[Replace with 2026.10.01] [Cancel]" in question
    assert (folder / ARCH_ISO).exists() is not replace
    assert (folder / NEW_ARCH_ISO).exists() is replace
    if not replace:
        assert on_drive(installed, ARCH).held and not lib.download_cards
        assert card.btn_update.text() == "Download Again" and not card.error


def test_a_skipped_version_is_named_as_that(installed, tmp_path, asked):
    changed(installed, tmp_path, skipped_version="2026.10.01").btn_update.click()
    task = found(installed)
    assert f"You skipped 2026.10.01 of {ARCH_NAME}" in asked[0] and not hasattr(task, "callbacks")
    assert installed.library.active_tasks == {}


@pytest.mark.parametrize("values, version, filename", [
    (dict(held=True), "2026.09.01", ARCH_ISO),
    (dict(skipped_version="2026.10.01"), "2026.11.01", "archlinux-2026.11.01-x86_64.iso")])
def test_nothing_is_asked_about_what_the_user_has_not_ruled_out(
        installed, tmp_path, asked, values, version, filename):
    changed(installed, tmp_path, **values).btn_update.click()
    assert hasattr(found(installed, version, filename), "callbacks") and asked == []


def test_it_is_asked_once_though_the_release_is_looked_up_twice(installed, tmp_path, asked,
                                                                monkeypatch):
    from src.ui import transfers
    asked.answer = True
    monkeypatch.setattr(transfers, "free_for_download", lambda path: 100)
    changed(installed, tmp_path, held=True).btn_update.click()
    task = found(installed, needed=900)
    assert len(asked) == 2 and "Delete Old ISO and Download" in asked[1]
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()
    found_again(installed, ARCH, task)
    assert len(asked) == 2 and hasattr(task, "callbacks")
