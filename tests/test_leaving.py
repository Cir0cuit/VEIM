"""Leaving a drive, or VEIM, while something is being downloaded."""
import http.server
import os
import subprocess
import sys
import threading
import time

import pytest

pytest.importorskip("PySide6")

from src.core.downloader import DownloadTask
from src.core.definitions import registry
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, ARCH_ISO, ARCH_NAME, NEW_ARCH_ISO, asked, found_again, installed, new_task,
    open_workspace, press_update, run_update, told)


def test_change_drive_asks_first_and_stays(installed, asked):
    _, task = run_update(installed)
    installed.sidebar.btn_change.click()

    [question] = asked
    assert question.startswith("1 download is running.\nIt stops, and resumes")
    assert "[Stop and Change Drive] [Keep Downloading]" in question
    assert installed.left == []
    assert not task.halted and ARCH in installed.library.active_tasks


def test_change_drive_stops_what_runs_and_keeps_what_it_has(installed, asked, tmp_path):
    asked.answer = True
    _, task = run_update(installed)
    part = tmp_path / "Managed_ISOs" / (NEW_ARCH_ISO + ".part")
    part.write_bytes(b"half")
    # One whose release is still being looked up counts as well.
    installed.library._on_catalog_install_request(registry().get_recipe("ubuntu"), "desktop")
    token = installed.library._download_tokens["ubuntu::desktop"]
    installed.sidebar.btn_change.click()

    assert asked[0].startswith("2 downloads are running.\nThey stop, and resume")
    assert installed.left == [""]
    assert task.is_stopped and not task.is_cancelled
    assert part.exists(), "the partial file is what the next start resumes from"

    late = new_task(installed, "ubuntu.iso", key="ubuntu", flavor="desktop")
    installed.library._on_ready_slot("ubuntu::desktop", token, late)
    assert not hasattr(late, "callbacks"), "started for a view nobody sees"


def test_nothing_is_asked_when_nothing_runs(installed, asked):
    installed.sidebar.btn_change.click()
    assert asked == [] and installed.left == [""]
    installed.refresh_drive()           # a last signal on its way
    assert not installed._poll.isActive()


def test_the_question_names_an_update_without_its_old_iso(installed, asked):
    lib = installed.library
    run_update(installed)
    assert lib.inventory_mgr.make_room(ARCH) == ""
    lib._reclaimed.add(ARCH)
    installed.sidebar.btn_change.click()
    assert f"The old ISO of {ARCH_NAME} was deleted to make room" in asked[0]


@pytest.mark.parametrize("when", ["before", "after"])
def test_an_image_that_landed_while_leaving_is_recorded(installed, asked, tmp_path, qapp, when):
    """Too late to stop: its completion would reach a view that is gone, and
    the next look at the drive find an ISO nobody knows."""
    asked.answer = True
    _, task = run_update(installed)
    task.digest = "d" * 64

    def lands():
        task._placed = True
        (tmp_path / "Managed_ISOs" / NEW_ARCH_ISO).write_bytes(b"new")
        thread = threading.Thread(target=task.callbacks["completion_callback"],
                                  args=(True, "Success"))
        thread.start()
        thread.join()
    if when == "before":
        lands()                 # its report is still on the way
    installed.sidebar.btn_change.click()
    if when == "after":
        lands()                 # the rename was under way when it was told to stop
    qapp.processEvents()
    assert installed.left == [""]

    from src.core.inventory import InventoryManager
    item = InventoryManager(str(tmp_path)).items[ARCH]
    assert (item.version, item.filename, item.digest) == ("2026.10.01", NEW_ARCH_ISO, "d" * 64)
    assert not (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()


# ----------------------------------------------- one question at a time

@pytest.fixture
def leaving(installed, asked, monkeypatch):
    """Presses Change Drive, and does `meanwhile` while the question stands."""
    from src.ui import questions
    answer = questions.ask

    def leave(meanwhile, yes):
        def ask(parent, title, *rest, **kw):
            if title != "Downloads are running":
                return answer(parent, title, *rest, **kw)
            before = len(asked)
            meanwhile()
            assert len(asked) == before, "asked on top of the question about leaving"
            return yes
        monkeypatch.setattr(questions, "ask", ask)
        installed.sidebar.btn_change.click()
    return leave


@pytest.mark.parametrize("yes", [True, False])
def test_no_old_iso_goes_while_the_question_about_leaving_stands(
        installed, asked, leaving, monkeypatch, tmp_path, yes):
    """Regression: the question about space opened over it, and what it then
    deleted was not named by the question underneath."""
    from src.ui import transfers
    lib = installed.library
    monkeypatch.setattr(transfers, "free_for_download", lambda folder: 600)
    press_update(installed)
    task = new_task(installed)
    task.needed_bytes = 1500
    asked.answer = True
    leaving(lambda: lib.bridge.space_signal.emit(
        ARCH, lib._download_tokens[ARCH], task, transfers.SpacePlan(1500, 600, "", 1000)), yes)

    old = tmp_path / "Managed_ISOs" / ARCH_ISO
    if yes:
        assert installed.left == [""] and asked == [] and old.exists()
        assert not hasattr(task, "callbacks")
    else:
        [question] = asked
        assert "Delete Old ISO and Download" in question
        found_again(installed, ARCH, task)
        assert not old.exists() and lib.cards[ARCH].is_downloading


def test_a_failure_opens_nothing_over_the_question_about_leaving(installed, leaving, told):
    lib = installed.library
    run_update(installed)
    lib.inventory_mgr.make_room(ARCH)
    lib._reclaimed.add(ARCH)

    def fails():
        lib._on_complete_slot(ARCH, False, "The mirror is gone.")
    leaving(fails, False)
    assert told == []
    assert "The mirror is gone." in lib.download_cards[ARCH].meta.text()


def test_no_file_is_moved_unsaid_while_a_question_stands(installed, leaving, tmp_path):
    from PySide6.QtCore import Qt
    lib = installed.library
    mine = tmp_path / "Managed_ISOs" / "mine.iso"
    mine.write_bytes(b"iso")
    os.utime(mine, (1_700_000_000, 1_700_000_000))
    run_update(installed)
    leaving(lambda: lib._on_app_state(Qt.ApplicationState.ApplicationActive), False)
    assert mine.exists() and lib._tidy_later.isActive()
    lib._tidy_later.timeout.emit()
    assert not mine.exists() and (tmp_path / "mine.iso").exists()


# ------------------------------------------------------- closing the window

@pytest.fixture
def window(qapp, installed, monkeypatch):
    from src.core import app_update
    from src.ui.app import VEIMMainWindow
    monkeypatch.setattr(app_update, "check", lambda *a: None)
    window = VEIMMainWindow()
    window.setCentralWidget(installed)
    window.show()
    yield window
    installed.library.shutdown()
    window.close()


def test_closing_asks_and_can_be_called_off(window, installed, asked):
    _, task = run_update(installed)
    assert not window.close()
    assert "[Quit] [Keep Downloading]" in asked[0]
    assert window.isVisible() and not task.halted

    asked.answer = True
    assert window.close()
    assert task.is_stopped


def test_the_end_of_the_session_is_not_held_up(window, installed, asked, qapp, monkeypatch):
    from src.ui import app
    _, task = run_update(installed)
    window._on_session_ending(None)
    monkeypatch.setattr(app, "SESSION_END_SECONDS", 0)
    assert not window.close(), "logging off was called off long ago"
    monkeypatch.setattr(app, "SESSION_END_SECONDS", 60)
    del asked[:]
    waits = []
    monkeypatch.setattr(installed.library, "wait_until_stopped",
                        lambda hurry=False: waits.append(hurry))
    assert window.close()
    assert asked == [] and task.is_stopped and waits == [True]


def test_the_window_hears_that_the_session_ends(window, qapp):
    from PySide6.QtCore import SIGNAL
    assert window._session_ended is None
    assert qapp.receivers(SIGNAL("commitDataRequest(QSessionManager&)")) >= 1


def test_closing_ends_the_app(tmp_path):
    """The window is hidden before it waits for the transfers, and that must
    not leave the event loop running with no window to end it."""
    script = f"""
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from src.core import app_update, paths
paths.isolate({str(tmp_path / "user")!r})
app_update.check = lambda *a: None
app = QApplication([])
from src.ui.app import VEIMMainWindow
window = VEIMMainWindow()
window.show_workspace({str(tmp_path)!r})
window.show()
library = window.centralWidget().library
library.wait_until_stopped = lambda **kw: print("hidden", window.isHidden())
QTimer.singleShot(0, window.close)
QTimer.singleShot(20_000, lambda: app.exit(3))
sys.exit(app.exec())
"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    result = subprocess.run([sys.executable, "-c", script], cwd=root, capture_output=True,
                            text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "hidden True" in result.stdout


def test_quitting_waits_for_what_was_cancelled(installed, monkeypatch, tmp_path):
    """Regression: the process ended before the thread, blocked in a read,
    could delete the partial file it had been told to discard."""
    from src.ui import dashboard
    lib = installed.library
    monkeypatch.setattr(dashboard, "STOP_SECONDS", 0.05)
    _, task = run_update(installed)
    task._running = True
    task.done.clear()
    lib._cancel_download(ARCH)
    assert lib.active_tasks == {}
    installed.leave("Quit")

    threading.Timer(0.5, task.done.set).start()
    lib.wait_until_stopped(hurry=True)      # the session ends
    assert not task.done.is_set()
    lib.wait_until_stopped()
    assert task.done.is_set()


# --------------------------------------------------------- a real transfer

@pytest.fixture
def slow_mirror():
    """Sends the first half of 4 MB and then waits to be released."""
    release = threading.Event()
    body = b"\0" * (4 * 1024 * 1024)

    class Mirror(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            start = int(self.headers.get("Range", "bytes=0-")[6:].split("-")[0])
            self.send_response(206 if start else 200)
            if start:
                self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            try:
                self.wfile.write(body[start:len(body) // 2])
                for _ in range(200):
                    if release.wait(0.05):
                        break
                    self.wfile.write(b"\0")         # slow, not silent
            except OSError:
                pass

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mirror)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/new.iso"
    release.set()
    server.shutdown()


def test_stopping_writes_out_a_running_transfer(installed, asked, slow_mirror, qapp, tmp_path):
    lib = installed.library
    press_update(installed)
    dest = tmp_path / "Managed_ISOs" / NEW_ARCH_ISO
    task = DownloadTask(slow_mirror, str(dest), about=dict(
        key="arch", flavor_id="standard", display_name="Arch Linux", version="2026.10.01"))
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    deadline = time.monotonic() + 10
    while task.downloaded_bytes < 1024 ** 2 and time.monotonic() < deadline:
        qapp.processEvents()

    assert installed.leave("Quit", ask=False)
    lib.wait_until_stopped()

    assert task.done.is_set(), "still writing when the process would end"
    from src.core.downloader import find_partials
    [partial] = find_partials(str(tmp_path / "Managed_ISOs"))
    assert partial.version == "2026.10.01" and partial.display_name == "Arch Linux"
    assert partial.size_bytes >= 1024 ** 2
    assert (tmp_path / "Managed_ISOs" / ARCH_ISO).exists()
