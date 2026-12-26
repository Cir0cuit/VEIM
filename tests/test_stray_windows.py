"""A widget shown before it is in a layout opens a window of its own for a
moment. It is seen as a flicker, and the main window is no longer the active
one after it."""
import json

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QWidget

from src.core.definitions import registry
from src.core.drive import DriveDetector
from src.core.iso_list import Listed
from src.ui.about_dialog import AboutDialog
from src.ui.adopt_dialog import AdoptDialog
from src.ui.drive_picker import DrivePickerView
from src.ui.list_dialog import Choice, ListDialog
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, asked, installed, open_workspace, press_update, told)
from tests.test_drive_picker import make_drive


@pytest.fixture
def windows(qapp):
    """What has been shown as a window of its own since the test began."""
    class Watch(QObject):
        seen = []

        def eventFilter(self, watched, event):
            if (event.type() == QEvent.Type.Show and isinstance(watched, QWidget)
                    and watched.isWindow()):
                self.seen.append(type(watched).__name__)
            return False
    watch = Watch()
    watch.seen = []
    qapp.installEventFilter(watch)
    yield watch.seen
    qapp.removeEventFilter(watch)


def test_the_workspace_opens_one_window(windows, installed, tmp_path, qapp, monkeypatch):
    lib = installed.library
    (tmp_path / "mine.iso").write_bytes(b"x")
    (tmp_path / "debian-13.4.0-amd64-netinst.iso").write_bytes(b"x")
    part = tmp_path / "Managed_ISOs" / "tails-amd64-7.1.iso"
    part.with_name(part.name + ".part").write_bytes(b"x" * 10)
    part.with_name(part.name + ".meta.part").write_text(json.dumps({
        "url": "x", "total": 20, "key": "tails", "flavor_id": "standard"}), encoding="utf-8")
    lib.refresh_installed_list()
    assert lib.leftovers.rows and len(lib.unmanaged_rows) == 2
    source = tmp_path.parent / "Win11.iso"
    source.write_bytes(b"x")
    monkeypatch.setattr("src.core.downloader.CopyTask.start_async", lambda self, **kw: None)
    lib.add_files([str(source)])
    lib._on_catalog_install_request(registry().get_recipe("void"), "base")
    press_update(installed, ARCH)
    lib._on_error_slot(ARCH, "It broke.")
    lib.notices.show_notice("problem", "Something.")
    installed.go_to("catalog")
    installed.catalog.search.setText("arch")
    qapp.processEvents()
    assert windows == ["Workspace"]


def test_neither_do_the_picker_and_the_dialogs(windows, installed, monkeypatch, qapp):
    lib = installed.library
    monkeypatch.setattr(DriveDetector, "get_drives", staticmethod(
        lambda: [make_drive("/a"), make_drive("/b", ventoy=False)]))
    del windows[:]
    picker = DrivePickerView(lambda path: None, message="You can unplug it now.")
    picker.show()
    qapp.processEvents()
    dialogs = [AboutDialog(installed), AdoptDialog([], {}, 1, parent=installed),
               ListDialog([Choice(Listed("arch", "standard"), "Arch")], ["Old"],
                          lib.free_bytes, parent=installed)]
    for dialog in dialogs:
        dialog.show()
        qapp.processEvents()
        dialog.close()
    picker.close()
    assert windows == ["DrivePickerView", "AboutDialog", "AdoptDialog", "ListDialog"]
