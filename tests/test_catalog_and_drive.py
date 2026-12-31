"""What the catalog knows about the drive the library has open."""
from dataclasses import replace
import pytest

pytest.importorskip("PySide6")

from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, asked, installed, new_task, open_workspace, press_update, run_update, told)


def test_a_copy_on_the_drive_is_adopted_instead_of_downloaded(open_workspace, tmp_path):
    for name in ("archlinux-2026.05.01-x86_64.iso", "archlinux-2026.09.01-x86_64.iso"):
        (tmp_path / name).write_bytes(b"iso")
    ws = open_workspace()
    row = ws.catalog.rows["arch"]
    assert row.btn.text() == "Adopt"
    assert row.note.text() == "On this drive: /archlinux-2026.09.01-x86_64.iso", "the newest"

    row._on_button()
    assert ws.library.cards[ARCH].item.version == "2026.09.01"
    assert not row.badge.isHidden()
    assert list(ws.library.unmanaged_rows) == ["/archlinux-2026.05.01-x86_64.iso"]


def test_a_copy_that_is_to_be_left_alone_is_not_offered(open_workspace, tmp_path):
    (tmp_path / "archlinux-2026.05.01-x86_64.iso").write_bytes(b"iso")
    ws = open_workspace()
    ws.library.inventory_mgr.set_excluded("archlinux-2026.05.01-x86_64.iso", True)
    ws.library.refresh_installed_list()
    assert ws.catalog.rows["arch"].btn.text() == "Download"


def test_the_free_space_is_what_running_downloads_leave(installed, monkeypatch):
    """As the last look at the drive had it: a row does not ask by itself."""
    import src.ui.transfers as transfers
    monkeypatch.setattr(transfers, "free_for_download", lambda folder: pytest.fail("asked"))
    monkeypatch.setattr(transfers, "reserved_bytes", lambda: 30)
    installed.library.drive_info = replace(installed.library.drive_info, free_bytes=100)
    row = installed.catalog.rows["fedora"]
    assert row.free_bytes() == 70
    assert not row.too_large(5 * 1024 ** 3)
    installed.library.drive_info = replace(installed.library.drive_info, filesystem="FAT32")
    assert row.too_large(5 * 1024 ** 3) and not row.too_large(3 * 1024 ** 3)


def test_a_cancelled_download_leaves_no_error_in_the_catalog(installed):
    row = installed.catalog.rows["debian"]
    row.combo.setCurrentIndex(next(i for i in range(row.combo.count())
                                   if row.combo.itemData(i) != "netinst"))
    row._on_button()
    row._on_button()
    assert not row.is_downloading(row.current_flavor())
    assert row.note.objectName() == "rowMeta" and "ancel" not in row.note.text()


def test_a_page_never_loses_a_button_at_the_smallest_size(installed, qapp, monkeypatch, tmp_path):
    """The header with every button, the notices and a failed row."""
    from PySide6.QtWidgets import QPushButton
    from src.core import definitions
    from src.core.branding import load_fonts
    from src.ui.app import VEIMMainWindow
    load_fonts()
    monkeypatch.setattr(definitions, "needs_app", lambda: "10.10.10")
    window = VEIMMainWindow()
    window.setCentralWidget(installed)
    lib = installed.library
    (tmp_path / "debian-13.4.0-amd64-netinst.iso").write_bytes(b"iso")
    lib.refresh_installed_list()
    lib.notices.show_notice("problem", "Could not write to the drive for a long reason. " * 4)
    card = press_update(installed, latest="2026.10.01-with-a-long-version")
    lib._on_error_slot(ARCH, "The mirror stopped responding. " * 5)
    installed._ejector.offered.emit(True)
    window.resize(window.minimumSize())
    window.show()
    for _ in range(5):
        qapp.processEvents()

    assert window.size() == window.minimumSize()
    page = lib.rect()
    for button in lib.findChildren(QPushButton):
        if button.isVisible():
            right = button.mapTo(lib, button.rect().topRight()).x()
            assert right <= page.right() - 20, button.text()
            if button.text():       # the dots of More are never cut
                assert button.width() >= button.minimumSizeHint().width(), button.text()
    assert card.status.isHidden() and card.btn_update.text() == "Try Again"
    assert "with-a-long-version" in card.btn_update.toolTip()
    assert card.title.width() > 200, "no room left for what the row is about"
    sidebar = installed.sidebar
    assert sidebar.btn_eject.geometry().right() <= sidebar.width() - 16
    lib.shutdown()
    window.close()
