"""The drive unplugged while it is open, and plugged in again."""
import time
import pytest

pytest.importorskip("PySide6")

from src.core.definitions import registry
from src.ui.transfers import Transfers
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, DEBIAN, asked, installed, new_task, open_workspace, press_update, run_update,
    told)

# Before the fixture that keeps it from running.
WORKER = Transfers._worker_fetch_and_start_download


@pytest.fixture
def plug(installed, tmp_path):
    """Pulls the drive out, and puts it back."""
    away = tmp_path.parent / (tmp_path.name + "-unplugged")

    class Plug:
        def out(self):
            tmp_path.rename(away)

        def back(self):
            away.rename(tmp_path)
    return Plug()


def test_a_drive_that_is_gone_is_not_shown_as_empty(installed, plug):
    from src.ui import workspace as wsmod
    ws = installed
    ws.library.cards[ARCH].set_status_result("2026.10.01", "")
    card = ws.library.cards[ARCH]
    ws.go_to("catalog")

    plug.out()
    ws._poll.timeout.emit()
    assert ws.stack.currentWidget() is ws.gone
    assert ws.gone_panel.title.text() == "Drive not connected"
    assert ws.gone_panel.btn.text() == "Change Drive"
    assert ws.sidebar.lbl_space.text() == "Not connected"
    assert ws._poll.interval() == wsmod.POLL_BUSY_MS
    ws.sidebar._buttons["library"].click()
    assert ws.stack.currentWidget() is ws.gone

    plug.back()
    ws.go_to("catalog")
    ws._poll.timeout.emit()
    assert ws.stack.currentWidget() is ws.catalog, "back to another page than the one left"
    assert ws.library.cards[ARCH] is card and card.update_available
    assert set(ws.library.cards) == {ARCH, DEBIAN}
    assert ws._poll.interval() == wsmod.POLL_IDLE_MS


@pytest.mark.parametrize("downloading", [True, False])
def test_what_has_to_be_started_again_is_said(installed, qapp, plug, downloading):
    if downloading:
        run_update(installed)
    plug.out()
    installed._poll.timeout.emit()
    until = time.monotonic() + 5
    while not installed.library.away and time.monotonic() < until:
        qapp.processEvents()        # with a download running, a thread looks
    assert ("Try Again" in installed.gone_panel.body.text()) is downloading
    plug.back()


def test_coming_back_to_the_window_notices_it_both_ways(installed, plug):
    from PySide6.QtCore import Qt
    lib = installed.library
    plug.out()
    lib._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert installed.stack.currentWidget() is installed.gone
    assert set(lib.cards) == {ARCH, DEBIAN}

    plug.back()
    lib._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert installed.stack.currentWidget() is lib


@pytest.mark.parametrize("action", ["download", "remove", "rename", "delete", "adopt", "new list"])
def test_nothing_is_written_to_a_drive_that_is_gone(installed, plug, told, asked, monkeypatch,
                                                    tmp_path, action):
    lib = installed.library
    (tmp_path / "mine.iso").write_bytes(b"iso")
    (tmp_path / "debian-13.4.0-amd64-netinst.iso").write_bytes(b"iso")
    lib.refresh_installed_list()
    asked.answer = True
    monkeypatch.setattr(lib, "_ask_removal", lambda item: "delete")
    monkeypatch.setattr(lib, "_ask_name", lambda current: "Mine")
    row = lib.unmanaged_rows["/mine.iso"]
    plug.out()
    {"download": lambda: lib._on_catalog_install_request(registry().get_recipe("mint"), "xfce"),
     "remove": lib.cards[ARCH].btn_remove.click,
     "rename": row.btn_rename.click,
     "delete": row.btn_delete.click,
     "adopt": lib.unmanaged_rows["/debian-13.4.0-amd64-netinst.iso"].btn_adopt.click,
     "new list": lib._start_new_list}[action]()

    assert installed.stack.currentWidget() is installed.gone
    assert told == [], "the page says it already"
    assert lib.active_tasks == {} and set(lib.cards) == {ARCH, DEBIAN}
    assert not tmp_path.exists(), "written where the drive was"


def test_a_release_found_after_the_drive_went_is_not_fetched(installed, plug):
    lib = installed.library
    card = press_update(installed)
    plug.out()
    task = new_task(installed)
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    assert not hasattr(task, "callbacks")
    assert "disconnected" in card.meta.text()


def test_an_update_that_lost_its_old_iso_and_the_drive_leaves_no_row(installed, plug, told):
    lib = installed.library
    card, task = run_update(installed)
    lib.inventory_mgr.make_room(ARCH)
    lib._reclaimed.add(ARCH)
    plug.out()
    lib._on_complete_slot(ARCH, False, "The drive was disconnected.")
    assert ARCH in lib.cards, "nothing could be written down yet"

    plug.back()
    installed.refresh_drive()
    assert set(lib.cards) == {DEBIAN} and lib._reclaimed == set()
    text = lib.download_cards[ARCH].meta.text()
    assert "The drive was disconnected." in text and "no longer on the drive" in text
    assert told == []


def test_leaving_a_drive_that_is_gone_asks_nothing(installed, plug, asked):
    run_update(installed)
    plug.out()
    installed.refresh_drive()
    installed.gone_panel.btn.click()
    assert asked == [] and installed.left == [""]


def test_a_drive_missing_from_the_start_can_still_come(open_workspace, tmp_path):
    late = tmp_path / "stick"
    ws = open_workspace(late)
    assert ws.stack.currentWidget() is ws.gone
    (late / "Managed_ISOs").mkdir(parents=True)
    (late / "mine.iso").write_bytes(b"iso")
    ws._poll.timeout.emit()
    assert ws.stack.currentWidget() is ws.library
    assert list(ws.library.unmanaged_rows) == ["/mine.iso"]


def test_another_drive_at_the_same_place_is_named_as_such(installed, monkeypatch):
    from src.ui import workspace as wsmod
    monkeypatch.setattr(installed.library.inventory_mgr, "present", lambda: False)
    monkeypatch.setattr(wsmod.os.path, "ismount", lambda path: True)
    installed.refresh_drive()
    assert installed.gone_panel.body.text().startswith("Another drive is at ")

    monkeypatch.setattr(wsmod.os.path, "isdir", lambda path: False)     # a bare drive letter
    installed.refresh_drive()
    assert installed.gone_panel.body.text().startswith("Plug ")


def test_a_drive_that_comes_back_can_be_ejected(installed, plug, monkeypatch):
    looks = []
    monkeypatch.setattr(installed._ejector, "look", lambda: looks.append(1))
    plug.out()
    installed.refresh_drive()
    assert looks == [] and installed.sidebar.btn_eject.isHidden()
    plug.back()
    installed.refresh_drive()
    assert looks == [1]


def test_a_drive_lost_while_the_space_is_looked_up_is_named_as_the_reason(installed, plug, qapp,
                                                                          monkeypatch):
    from types import SimpleNamespace
    from src.core.recipe_base import DownloadInfo
    from src.ui import transfers
    lib = installed.library
    monkeypatch.setattr(transfers, "probe_size", lambda url, session=None: 1000)
    card = press_update(installed)

    def fetch(flavor_id):
        plug.out()
        return DownloadInfo(version="2026.10.01", url="https://example.invalid/new.iso",
                            filename="new.iso", sha256="")
    WORKER(lib, SimpleNamespace(key="arch", name="Arch Linux", fetch_download_info=fetch),
           "standard", "", "Arch Linux", ARCH, lib._download_tokens[ARCH])
    qapp.processEvents()
    assert card.meta.text() == transfers.DISCONNECTED
