"""A workspace on a throwaway drive, for the tests of what the library does."""
import os
import time

import pytest

from src.core.definitions import registry
from src.core.downloader import DownloadTask
from src.ui.editions import catalog_name

ARCH, DEBIAN = "arch::standard", "debian::netinst"
ARCH_ISO = "archlinux-2026.09.01-x86_64.iso"
NEW_ARCH_ISO = "archlinux-2026.10.01-x86_64.iso"
DEBIAN_ISO = "debian-13.1.0-amd64-netinst.iso"
# What the catalog calls it, which changes with the editions it lists beside it.
ARCH_NAME = catalog_name(registry().get_recipe("arch"), "standard")


def let_listing_end(qapp, library):
    """Coming to the front lists the drive again, on a thread. Until that has
    reported, a listing asked for is put off, not answered."""
    from src.ui import image_listing
    if image_listing.WAIT_SECONDS < 1:
        return                  # a test of what a slow drive looks like
    until = time.monotonic() + 10
    while library.listing._scan is not None and time.monotonic() < until:
        qapp.processEvents()


@pytest.fixture
def told(monkeypatch):
    """The message boxes that only tell something, as (title, text)."""
    from PySide6.QtWidgets import QMessageBox
    from src.ui.dashboard import DashboardView
    said = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda parent, title, text, *a: said.append((title, text))))
    monkeypatch.setattr(DashboardView, "_report_tidy", lambda self, done: None)
    return said


@pytest.fixture
def asked(monkeypatch):
    """Every yes-or-no question, and `asked.answer` to all of them."""
    from src.ui import questions

    class Asked(list):
        answer = False

    asked = Asked()

    def ask(parent, title, text, detail, yes, no="", icon=None):
        asked.append(f"{text}\n{detail}\n[{yes}] [{no or 'Cancel'}]")
        return asked.answer
    monkeypatch.setattr(questions, "ask", ask)
    return asked


@pytest.fixture
def open_workspace(qapp, tmp_path, monkeypatch, told, asked):
    """Opens the drive. Nothing leaves the machine: the worker that would look
    a release up for a download is not run, and what the update checks would
    ask for goes to `checks_asked`."""
    from src.ui.dashboard import DashboardView
    from src.ui.workspace import Workspace
    from src.ui.update_checks import UpdateChecks
    monkeypatch.setattr(DashboardView, "_worker_fetch_and_start_download", lambda *a, **kw: None)
    asked_for = []
    monkeypatch.setattr(UpdateChecks, "request",
                        lambda self, ck, recipe, flavor_id: asked_for.append(ck))
    opened = []

    def open_it(path=tmp_path):
        left = []
        ws = Workspace(str(path), on_change_drive=lambda message="": left.append(message))
        ws.left = left
        ws.checks_asked = asked_for
        ws.resize(1180, 760)
        ws.show()
        qapp.processEvents()
        let_listing_end(qapp, ws.library)
        opened.append(ws)
        return ws
    yield open_it
    for ws in opened:
        ws.library.shutdown()
        ws._poll.stop()
        ws._watch.close()
        ws._stalls.run(False)
        ws.deleteLater()


@pytest.fixture
def installed(open_workspace, tmp_path):
    """The drive with Arch and Debian on it, opened."""
    from src.core.inventory import InventoryManager
    (tmp_path / "Managed_ISOs").mkdir()
    manager = InventoryManager(str(tmp_path))
    for key, flavor, name, version, filename in (
            ("arch", "standard", ARCH_NAME, "2026.09.01", ARCH_ISO),
            ("debian", "netinst", "Debian Net Install", "13.1.0", DEBIAN_ISO)):
        (tmp_path / "Managed_ISOs" / filename).write_bytes(b"x" * 1000)
        manager.add_or_update(key, flavor, name, version, filename, 1000,
                              url="https://example.invalid/x.iso")
    return open_workspace()


def new_task(ws, filename=NEW_ARCH_ISO, version="2026.10.01", key="arch", flavor="standard",
             name=ARCH_NAME):
    """A transfer as the worker hands it over, that does nothing when started."""
    about = dict(key=key, flavor_id=flavor, display_name=name, version=version)
    task = DownloadTask("https://example.invalid/new.iso",
                        os.path.join(ws.library.inventory_mgr.managed_dir, filename), about=about)
    task._distro_meta = {**about, "filename": filename, "url": task.url, "sha256": ""}
    task.start_async = lambda **callbacks: setattr(task, "callbacks", callbacks)
    task.done.set()
    return task


def press_update(ws, ck=ARCH, latest="2026.10.01"):
    card = ws.library.cards[ck]
    card.set_status_result(latest, "https://example.invalid/new.iso")
    card.btn_update.click()
    return card


def run_update(ws, ck=ARCH, **task):
    """Press Update and let the transfer start."""
    card = press_update(ws, ck)
    task = new_task(ws, **task)
    ws.library._on_ready_slot(ck, ws.library._download_tokens[ck], task)
    return card, task


def land(ws, ck, task, data=b"new"):
    """The transfer has put its image on the drive and says so."""
    with open(task.dest_path, "wb") as f:
        f.write(data)
    ws.library._on_complete_slot(ck, True, "Success")


def found_again(ws, ck, task, needed=0):
    """The mirror still has the release: looked up once more after the answer
    that the old ISO may go for it."""
    assert ck in ws.library._agreed and ws.library.active_tasks[ck] is None
    task.needed_bytes = needed or task.needed_bytes
    ws.library._on_ready_slot(ck, ws.library._download_tokens[ck], task)
