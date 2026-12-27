"""What asks of its own accord waits until the window the user opened is closed."""
import json

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QFileDialog

from src.core.definitions import registry
from src.ui import transfers
from src.ui.adopt_dialog import AdoptDialog
from src.ui.list_dialog import ListDialog
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, asked, installed, new_task, open_workspace, press_update, told)


@pytest.fixture
def busy(installed, tmp_path, monkeypatch):
    """An update is being looked up, and will not fit beside the old ISO."""
    lib = installed.library
    monkeypatch.setattr(transfers, "free_for_download", lambda folder: 600)
    (tmp_path / "debian-13.4.0-amd64-netinst.iso").write_bytes(b"x")
    lib.refresh_installed_list()
    press_update(installed)
    return installed


def answered(ws, asked):
    """The answer to the lookup comes while a window is open: nothing is asked."""
    lib, task = ws.library, new_task(ws)
    task.needed_bytes = 1500
    lib._on_ready_slot(ARCH, lib._download_tokens[ARCH], task)
    assert asked == [], "asked on top of the window that is open"


def the_list(ws, monkeypatch, tmp_path_factory, during):
    path = tmp_path_factory.mktemp("lists") / "list.json"
    path.write_text(json.dumps({"veim_list": 1, "isos": [
        {"key": "kali", "flavor_id": "installer", "name": "Kali", "version": "1"}]}))
    monkeypatch.setattr(type(ws.library), "_ask_list_path", lambda self: str(path))
    monkeypatch.setattr(ListDialog, "exec", lambda self: during())
    ws.library._install_from_list()


def the_adoption(ws, monkeypatch, _folders, during):
    monkeypatch.setattr(AdoptDialog, "exec", lambda self: during())
    ws.library._open_adopt_dialog()


def a_removal(ws, monkeypatch, _folders, during):
    monkeypatch.setattr(type(ws.library), "_ask_removal", lambda self, item: during() or "")
    ws.library.cards["debian::netinst"].btn_remove.click()


def saving(ws, monkeypatch, _folders, during):
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (during() or "", ""))
    ws.library._save_list()


def adding(ws, monkeypatch, _folders, during):
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *a: during() or ([], ""))
    ws.library._add_file_dialog()


def deleting(ws, monkeypatch, _folders, during):
    monkeypatch.setattr(type(ws.library), "_ask_delete", lambda self, image: during() or False)
    next(iter(ws.library.unmanaged_rows.values())).btn_delete.click()


@pytest.mark.parametrize("window", [the_list, the_adoption, a_removal, saving, adding, deleting])
def test_a_question_waits_for_the_window_that_is_open(busy, asked, monkeypatch, tmp_path_factory,
                                                      window):
    opened = []
    window(busy, monkeypatch, tmp_path_factory,
           lambda: opened.append(1) or answered(busy, asked) or 0)
    assert opened and len(asked) == 1 and "Delete Old ISO and Download" in asked[0]
