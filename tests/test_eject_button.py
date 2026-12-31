"""Ejecting the drive from the sidebar."""
import threading

import pytest

pytest.importorskip("PySide6")

from src.core import eject
from src.ui import drive_eject
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, asked, installed, open_workspace, run_update, told)

# Before the fixture that keeps every test from ejecting anything.
REAL_START, REAL_LOOK = drive_eject.Ejector.start, drive_eject.Ejector.look


@pytest.fixture
def ejectable(installed):
    installed._ejector.offered.emit(True)
    return installed


def test_eject_is_offered_only_where_it_works(installed):
    button = installed.sidebar.btn_eject
    assert button.isHidden()
    installed._ejector.offered.emit(False)
    assert button.isHidden()
    installed._ejector.offered.emit(True)
    assert not button.isHidden() and button.isEnabled()


def test_eject_waits_for_the_downloads(ejectable):
    button = ejectable.sidebar.btn_eject
    run_update(ejectable)
    assert not button.isEnabled() and "being written to it" in button.toolTip()
    ejectable.library._cancel_download(ARCH)
    assert button.isEnabled()


def test_an_ejected_drive_is_left_with_word_that_it_can_be_unplugged(ejectable, monkeypatch,
                                                                     tmp_path):
    ws = ejectable
    ws.sidebar.btn_eject.click()
    assert not ws._poll.isActive() and ws.library.away, "VEIM itself keeps it in use"
    assert ws.stack.currentWidget() is ws.gone
    assert ws.gone_panel.title.text().startswith("Ejecting")
    assert not ws.sidebar.btn_change.isEnabled() and not ws.sidebar.btn_eject.isEnabled()
    ws.library.refresh()                # F5, or the window coming back
    ws.refresh_drive()
    assert ws.library.away and not ws._poll.isActive()

    monkeypatch.setattr(ws.library, "drive_name", lambda: "VENTOY (K:)")
    monkeypatch.setattr(ws.library.inventory_mgr, "present", lambda: False)
    ws._ejector.ended.emit("")
    assert ws.left == ["You can unplug VENTOY (K:) now."]


def test_what_keeps_the_drive_in_use_is_said_and_all_goes_on(ejectable):
    ws = ejectable
    ws.go_to("catalog")
    ws.sidebar.btn_eject.click()
    ws._ejector.ended.emit(eject.IN_USE)
    assert ws.left == []
    assert ws.sidebar.lbl_problem.text() == eject.IN_USE and not ws.sidebar.lbl_problem.isHidden()
    assert ws.stack.currentWidget() is ws.catalog
    assert ws.sidebar.btn_eject.isEnabled() and ws.sidebar.btn_eject.text() == "Eject"
    assert ws._poll.isActive() and not ws.library.away
    ws.sidebar.btn_eject.click()
    assert ws.sidebar.lbl_problem.isHidden(), "an old reason beside a new attempt"


def test_a_drive_that_was_let_go_but_not_switched_off(ejectable, monkeypatch):
    ws = ejectable
    ws.sidebar.btn_eject.click()
    monkeypatch.setattr(ws.library.inventory_mgr, "present", lambda: False)
    ws._ejector.ended.emit(eject.NOT_SWITCHED_OFF)
    assert ws.left == [eject.NOT_SWITCHED_OFF]


def test_a_listing_under_way_is_waited_for(ejectable, monkeypatch):
    from src.core.inventory import InventoryManager
    from src.ui import image_listing
    ws, walk = ejectable, threading.Event()
    monkeypatch.setattr(image_listing, "WAIT_SECONDS", 0.01)
    monkeypatch.setattr(InventoryManager, "image_scan", lambda *a: lambda: walk.wait(10) and [])
    given = []
    monkeypatch.setattr(ws._ejector, "start", given.append)
    ws.library.refresh_installed_list()
    ws.sidebar.btn_eject.click()
    [[listed, _drive_watch]] = given
    assert not listed.is_set()
    walk.set()
    assert listed.wait(10)


def test_a_cancelled_download_that_still_holds_its_file_is_waited_for(ejectable, monkeypatch):
    """Regression: another program was blamed for VEIM's own partial file,
    open until a read from a silent mirror timed out."""
    ws, given = ejectable, []
    monkeypatch.setattr(ws._ejector, "start", given.append)
    _, task = run_update(ws)
    task._running = True                # its thread will look at the flag
    task.done.clear()
    ws.library._cancel_download(ARCH)
    ws.sidebar.btn_eject.click()
    assert task.done in given[0]

    ws._ejector.ended.emit(eject.IN_USE)
    task.callbacks["completion_callback"](False, "Cancelled by user")
    task.done.set()
    ws.sidebar.btn_eject.click()
    assert task.done not in given[1]


def test_a_drive_that_was_ejected_is_left_though_its_letter_is_still_there(ejectable, tmp_path):
    """Regression: the library came back without a word, and began to tidy a
    drive that was about to be pulled out."""
    ws = ejectable
    ws.sidebar.btn_eject.click()
    assert tmp_path.exists() and ws.library.inventory_mgr.present()
    ws._ejector.ended.emit("")
    [message] = ws.left
    assert message.startswith("You can unplug") and message.endswith(" now.")
    assert ws.library.away and not ws.library._tidy_soon.isActive()


@pytest.mark.parametrize("label, path, name", [
    ("VENTOY", "K:\\", "VENTOY (K:)"), ("K:\\", "K:\\", "K:"),
    ("Ventoy", "/run/media/me/Ventoy", "Ventoy")])
def test_the_drive_is_named_as_the_user_knows_it(installed, label, path, name):
    from types import SimpleNamespace
    installed.library.drive_path = path
    installed.library.drive_info = SimpleNamespace(ventoy=None, label=label)
    assert installed.library.drive_name() == name


# ------------------------------------------------------------ the thread

def _answer(qapp, signal, start):
    got = []
    signal.connect(got.append)
    start()
    for _ in range(2000):
        qapp.processEvents()
        if got:
            break
        threading.Event().wait(0.005)
    return got


def test_the_drive_is_ejected_only_once_nothing_reads_it(qapp, monkeypatch):
    order = []
    quiet = threading.Event()

    def ejected(path):
        order.append(("eject", path, quiet.is_set(),
                      threading.current_thread() is threading.main_thread()))
        return ""
    monkeypatch.setattr(eject, "eject", ejected)
    ejector = drive_eject.Ejector("K:\\")
    threading.Timer(0.1, quiet.set).start()
    assert _answer(qapp, ejector.ended, lambda: REAL_START(ejector, [quiet])) == [""]
    assert order == [("eject", "K:\\", True, False)]


def test_a_thread_that_never_lets_go_is_given_up_on(qapp, monkeypatch):
    """Regression: "Ejecting…" for good, with every button disabled."""
    monkeypatch.setattr(eject, "eject", lambda path: pytest.fail("in use, by VEIM"))
    monkeypatch.setattr(drive_eject, "QUIET_SECONDS", 0.05)
    ejector = drive_eject.Ejector("K:\\")
    stuck = [threading.Event(), threading.Event()]
    assert _answer(qapp, ejector.ended, lambda: REAL_START(ejector, stuck)) == [
        drive_eject.STILL_BUSY]


def test_a_crash_while_ejecting_is_an_answer(qapp, monkeypatch):
    monkeypatch.setattr(eject, "eject", lambda path: 1 / 0)
    monkeypatch.setattr(eject, "can_eject", lambda path: 1 / 0)
    ejector = drive_eject.Ejector("K:\\")
    assert _answer(qapp, ejector.ended, lambda: REAL_START(ejector)) == [eject.CANNOT]
    assert _answer(qapp, ejector.offered, lambda: REAL_LOOK(ejector)) == [False]


def test_a_long_path_is_left_out_of_the_drives_name(ejectable):
    from types import SimpleNamespace
    lib = ejectable.library
    lib.drive_info = SimpleNamespace(ventoy=None, label="VENTOY")
    lib.drive_path = "K:\\"
    assert lib.drive_name() == "VENTOY (K:)"
    lib.drive_path = "/run/media/somebody/a-long-name/usb"
    assert lib.drive_name() == "VENTOY", "it would run out of the page about the eject"
