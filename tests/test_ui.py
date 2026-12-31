"""UI behaviour tests.

These construct real widgets on an offscreen Qt platform. They cover the
presentation bugs that were visible in the old build - a clipped drive path, a
doubled download percentage, catalog filtering - so they cannot come back
unnoticed.
"""
import os
import time

import pytest

pytest.importorskip("PySide6")

from src.core.downloader import DownloadTask
from src.core.inventory import InventoryItem
from src.ui.unmanaged_row import UnmanagedRow
from src.core.definitions import registry
from tests.open_drive import ARCH_NAME, found_again, let_listing_end


@pytest.fixture(autouse=True)
def tidy_reports(monkeypatch):
    """The report of a Managed_ISOs tidy-up is a modal box; record it instead."""
    from src.ui.dashboard import DashboardView
    reports = []
    monkeypatch.setattr(DashboardView, "_report_tidy", lambda self, done: reports.append(done))
    return reports


@pytest.fixture
def themed(qapp):
    from src.ui.theme import theme_manager
    theme_manager.set_theme("Dark Modern")
    return theme_manager


# --------------------------------------------------------------- components

def test_drive_map_is_to_scale_and_names_what_is_not_an_iso(themed):
    from src.ui.components import DriveMap
    drive_map = DriveMap()
    assert drive_map.isHidden(), "a map of a drive that has not been read"

    gib = 1024 ** 3
    drive_map.set_isos([("arch::", "arch", "Arch Linux", 2 * gib),
                        ("fedora::kde", "fedora", "Fedora", 3 * gib)])
    # 24 GB used: the two ISOs, 3 GB a download has written, and 16 GB else.
    drive_map.set_drive(total_gb=64, free_gb=40, reserved_gb=4, written_gb=3)
    assert [(name, round(gb, 1)) for name, gb, _ in drive_map.parts()] == [
        ("Arch Linux", 2.0), ("Fedora", 3.0), ("Other files", 16.0),
        ("Downloaded so far", 3.0), ("Reserved for downloads", 4.0)]
    assert not drive_map.isHidden()

    # Inventory sizes that outgrow what the drive reports used (a stale
    # record) leave no room for other files rather than a negative block.
    drive_map.set_drive(total_gb=64, free_gb=62)
    assert [name for name, _, _ in drive_map.parts()] == ["Arch Linux", "Fedora"]


def test_drive_map_paints_one_iso_beside_a_download(themed):
    """Regression: the legend's ISO swatch took the first three blocks, not
    the first three ISOs. With one ISO that reached the hatched download block,
    whose colour is None, and painting raised - which ends the app."""
    from src.ui.components import DriveMap
    drive_map = DriveMap()
    drive_map.resize(700, drive_map.sizeHint().height())
    drive_map.set_isos([("arch::", "arch", "Arch Linux", 1024 ** 3)])
    drive_map.set_drive(total_gb=57.7, free_gb=40.0, reserved_gb=4.0)
    drive_map.mark("arch::")

    assert not drive_map.grab().isNull()


def test_capacity_bar_clamps_out_of_range(themed):
    from src.ui.components import CapacityBar
    bar = CapacityBar()
    bar.resize(100, 6)

    bar.set_used_fraction(1.8)
    assert bar._ratio == 1.0
    bar.set_used_fraction(-3)
    assert bar._ratio == 0.0


def test_capacity_bar_warns_when_nearly_full(themed):
    from src.ui.components import CapacityBar
    bar = CapacityBar()
    bar.set_used_fraction(0.5)
    assert bar._fill.objectName() == "capacityFill"
    bar.set_used_fraction(0.97)
    assert bar._fill.objectName() == "capacityFillWarn"


# ------------------------------------------------------------ download rows

def _task(done_mb, total_mb, speed=10.0, eta=30):
    t = DownloadTask("https://example.invalid/x.iso", "x.iso")
    t.downloaded_bytes = int(done_mb * 1024 ** 2)
    t.total_bytes = int(total_mb * 1024 ** 2)
    t.speed_mbps = speed
    t.eta_seconds = eta
    return t


def test_download_row_states_percent_once(themed):
    """Regression: the percentage used to appear twice, once detached.

    The bar itself must carry no text; the numbers belong in the meta line.
    """
    from src.ui.downloading_card import DownloadingCard
    card = DownloadingCard("ubuntu", "Ubuntu", "Desktop")
    card.update_progress(_task(1056, 4800))

    assert card.progress.isTextVisible() is False
    assert card.progress.value() == 22
    assert card.meta.text().count("22%") == 1


def test_download_row_handles_unknown_total(themed):
    from src.ui.downloading_card import DownloadingCard
    card = DownloadingCard("debian", "Debian", "Netinst")
    card.update_progress(_task(50, 0))
    # Indeterminate rather than a misleading 0%.
    assert card.progress.minimum() == 0 and card.progress.maximum() == 0


def test_download_row_error_offers_dismiss(themed):
    from src.ui.downloading_card import DownloadingCard
    card = DownloadingCard("kali", "Kali Linux", "Live")
    card.show_error("Couldn't find a current release - mirror timed out")

    assert card.btn_action.text() == "Dismiss"
    assert "mirror timed out" in card.meta.text()


# ------------------------------------------------------------ installed row

def _item(**kw):
    base = dict(key="arch", flavor_id="standard", display_name="Arch Linux",
                version="2026.09.01", filename="a.iso", size_bytes=900 * 1024 ** 2)
    base.update(kw)
    return InventoryItem(**base)


def test_installed_row_reports_up_to_date(themed):
    from src.ui.distro_card import DistroCard
    card = DistroCard(_item(), lambda *a: None, lambda *a: None, lambda *a: None)
    card.set_status_result("2026.09.01", "https://example.invalid/a.iso")

    assert card.status.text() == "Up to date"
    assert card.btn_update.isHidden()


def test_installed_row_offers_update(themed):
    from src.ui.distro_card import DistroCard
    card = DistroCard(_item(), lambda *a: None, lambda *a: None, lambda *a: None)
    card.show()
    card.set_status_result("2026.10.01", "https://example.invalid/a.iso")

    assert "2026.10.01" in card.status.text()
    assert not card.btn_update.isHidden()


def test_installed_row_surfaces_unavailable_distinctly(themed):
    """A recipe that refused to serve a stale build must not read 'up to date'."""
    from src.ui.distro_card import DistroCard
    card = DistroCard(_item(), lambda *a: None, lambda *a: None, lambda *a: None)
    card.set_status_result("Unavailable", "")

    assert card.status.text() == "No current release"
    assert card.btn_update.isHidden()


def test_installed_row_never_offers_a_downgrade(themed):
    """Regression: any different version counted as an update. The Tiny Core
    recipe was stuck on 15.0, so a drive holding 16.2 was offered "Update to
    15.0" - and the button would have replaced the newer ISO with the older."""
    from src.ui.distro_card import DistroCard
    card = DistroCard(_item(key="tinycore", flavor_id="corepure64", version="16.2"),
                      lambda *a: None, lambda *a: None, lambda *a: None)
    card.show()
    card.set_status_result("15.0", "https://example.invalid/CorePure64-15.0.iso")

    assert card.btn_update.isHidden(), "a downgrade was offered as an update"
    assert not card.update_available
    assert card.status.text() == "Newer than the catalog's 15.0"

    # And the real thing is still an update.
    card.set_status_result("17.1", "https://example.invalid/CorePure64-17.1.iso")
    assert not card.btn_update.isHidden()
    assert card.status.text() == "Update to 17.1"
    # Said once, by the button that takes it.
    assert card.btn_update.text() == "Update to 17.1"
    assert card.status.isHidden()


@pytest.mark.parametrize("latest,installed,older", [
    ("15.0", "16.2", True),
    ("10.0.9", "10.0.12", True),                 # not by text, where "9" > "1"
    ("20260705-resolute", "20260913-resolute", True),
    ("44 (2026-08-01)", "44 (2026-09-02)", True),
    ("18", "18.1", True),
    ("17.1", "16.2", False),
    ("16.2", "16.2", False),
    ("2026.2a", "2026.2", False),                # same numbers: left to inequality
    ("Tumbleweed", "Tumbleweed", False),         # nothing to compare
    ("Stable", "44", False),
])
def test_is_older(latest, installed, older):
    from src.core.recipe_base import is_older
    assert is_older(latest, installed) is older


# ----------------------------------------------------------------- catalog

def test_catalog_lists_every_recipe(themed):
    from src.ui.catalog_view import CatalogView
    view = CatalogView(on_install=lambda r, f: None)
    assert len(view.rows) == len(registry().get_all_recipes())


def test_catalog_search_filters(themed):
    from src.ui.catalog_view import CatalogView
    view = CatalogView(on_install=lambda r, f: None)
    view.show()

    # Search spans descriptions too, so "fedora" legitimately also matches
    # Bazzite ("built on Fedora Atomic") - that is useful, not a false positive.
    view.search.setText("fedora")
    visible = [k for k, r in view.rows.items() if not r.isHidden()]
    assert "fedora" in visible
    assert len(visible) < len(view.rows)

    view.search.setText("zzzz-no-such-distro")
    assert all(r.isHidden() for r in view.rows.values())

    view.search.setText("")
    visible = [k for k, r in view.rows.items() if not r.isHidden()]
    assert len(visible) == len(view.rows)


def test_catalog_category_filter(themed):
    from src.ui.catalog_view import CatalogView
    view = CatalogView(on_install=lambda r, f: None)
    view.show()

    view._set_category("Rescue & Diagnostics")
    visible = {k for k, r in view.rows.items() if not r.isHidden()}
    expected = {r.key for r in registry().get_all_recipes() if r.category == "Rescue & Diagnostics"}
    assert visible == expected


def test_catalog_marks_installed_flavor(themed):
    from src.ui.catalog_view import CatalogView
    view = CatalogView(on_install=lambda r, f: None,
                       installed_lookup=lambda k: {"standard"} if k == "arch" else set())
    row = view.rows["arch"]
    assert not row.badge.isHidden() and row.btn.isHidden(), "no Reinstall: it is in the library"
    assert view.rows["debian"].btn.text() == "Download" and not view.rows["debian"].btn.isHidden()


def test_catalog_install_passes_selected_flavor(themed):
    from src.ui.catalog_view import CatalogView
    captured = []
    view = CatalogView(on_install=lambda r, f: captured.append((r.key, f)))

    row = view.rows["fedora"]
    assert row.combo is not None, "Fedora has multiple flavors and needs a selector"
    row.combo.setCurrentIndex(1)
    row._install()

    assert captured == [("fedora", row.combo.currentData())]


def test_catalog_progress_is_not_left_in_the_error_colour(themed):
    """Regression: once a failed download had been retried, every later
    download on that row showed its progress in the error red."""
    from PySide6.QtGui import QPalette
    from src.ui.catalog_view import CatalogView
    from src.ui.theme import generate_stylesheet
    row = CatalogView(on_install=lambda r, f: None).rows["debian"]
    row.setStyleSheet(generate_stylesheet(themed.current))
    flavor = row.current_flavor()

    def colour():
        row.note.ensurePolished()
        return row.note.palette().color(QPalette.WindowText)

    row.set_downloading(flavor)
    progress = colour()
    for message in ("mirror timed out", ""):
        row.clear_downloading(flavor, message)
        row.set_downloading(flavor)

    assert colour() == progress


# ------------------------------------------------------------- icon chips

def test_icon_chip_fills_its_box(themed, qapp):
    """Regression: logos rendered at half size inside a large chip.

    QPixmap.scaled() works in device pixels and carries the source pixmap's
    devicePixelRatio onto the result, so passing a logical size to a 2x pixmap
    produced an icon half the intended size.
    """
    from PySide6.QtGui import QPixmap
    from src.ui.components import IconChip

    expected = 44 * IconChip.FILL

    # The drawn size must be the same whatever resolution the source was
    # cached at - that is exactly what the old code got wrong, rendering the
    # 2x pixmap at half the size of the 1x one.
    sizes = {}
    for dpr in (1.0, 2.0, 3.0):
        source = QPixmap(int(44 * dpr * 2), int(44 * dpr * 2))
        source.fill()
        source.setDevicePixelRatio(dpr)

        chip = IconChip(44)
        chip.set_icon(source)
        # Read the logical size: QLabel.pixmap() hands back a 1x copy only when
        # the screen itself is 1x, so size() alone is display-dependent.
        sizes[dpr] = chip.pixmap().deviceIndependentSize().width()

    for dpr, width in sizes.items():
        assert width == pytest.approx(expected, abs=1), (
            f"a {dpr}x source drew {width}px inside a 44px chip, expected ~{expected:.0f}px"
        )


def test_icon_chip_plates_only_dark_logos(themed, qapp):
    """The chip follows the theme; a light plate is for logos that need one."""
    from src.core.icons import icon_manager
    from src.ui.components import IconChip

    chip = IconChip(44)

    chip.set_backdrop(False)
    assert chip.objectName() == "iconChip"
    chip.set_backdrop(True)
    assert chip.objectName() == "iconChipPlate"

    # TUXEDO is solid black on transparency; Fedora is a coloured mark.
    if os.path.exists(os.path.join(icon_manager.cache_dir, "tuxedo.png")):
        assert icon_manager.needs_light_backdrop("tuxedo")
    if os.path.exists(os.path.join(icon_manager.cache_dir, "fedora.png")):
        assert not icon_manager.needs_light_backdrop("fedora")


# ----------------------------------------------------------------- layout

def test_header_buttons_are_not_flush_against_each_other(themed, qapp, tmp_path):
    """Regression: a nested layout inherits its parent's spacing.

    The page root sets spacing(0), so the header row silently came out with a
    0px gap and 'Check All Updates' sat flush against 'Add Distribution'.
    """
    from src.ui.dashboard import DashboardView

    view = DashboardView(drive_path=str(tmp_path))
    view.resize(1000, 700)
    view.show()
    qapp.processEvents()

    left = view.btn_check_all.geometry()
    right = view.btn_add.geometry()
    gap = right.x() - (left.x() + left.width())
    assert gap >= 6, f"only {gap}px between the header buttons"


def test_eliding_label_fits_the_width_it_is_given(themed, qapp):
    """The drive path used to be measured against a guessed width and overflow."""
    from src.ui.components import ElidingLabel

    label = ElidingLabel()
    label.setObjectName("rowTitle")
    label.resize(160, 20)
    long_path = r"C:\Users\somebody\AppData\Local\Temp\veim\mounted\ventoy\drive"
    label.setFullText(long_path)

    assert label.fullText() == long_path
    assert label.toolTip() == long_path
    width = label.fontMetrics().horizontalAdvance(label.text())
    assert width <= label.width(), f"text is {width}px wide in a {label.width()}px label"


def test_category_chips_wrap_instead_of_running_off_the_edge(themed, qapp):
    """Regression: seven chips need ~866px and the page has 632px at the app's
    minimum window width, so the last two were cut off at the viewport edge."""
    from src.ui.catalog_view import CatalogView

    view = CatalogView(on_install=lambda r, f: None)
    chips = view._chip_group.buttons()

    seen_rows = set()
    for width in (1180, 900, 700, 560):
        view.resize(width, 700)
        view.show()
        for _ in range(3):
            qapp.processEvents()

        limit = view.width() - 28          # page's right margin
        rows = {c.geometry().y() for c in chips}
        seen_rows.add(len(rows))

        for chip in chips:
            assert chip.width() >= chip.sizeHint().width(), (
                f"{chip.text()!r} squeezed below its label at {width}px"
            )
            assert chip.geometry().right() <= limit, (
                f"{chip.text()!r} overflows the page at {width}px"
            )

    assert max(seen_rows) > 1, "chips never wrapped at any width"


def test_flow_layout_reports_a_taller_height_when_narrower(themed, qapp):
    """heightForWidth is what lets the surrounding layout reserve the extra row."""
    from PySide6.QtWidgets import QWidget, QPushButton
    from src.ui.components import FlowLayout

    host = QWidget()
    layout = FlowLayout(host, h_spacing=8, v_spacing=8)
    for i in range(6):
        btn = QPushButton(f"Category {i}")
        btn.setMinimumWidth(120)
        layout.addWidget(btn)

    assert layout.hasHeightForWidth()
    wide = layout.heightForWidth(1200)
    narrow = layout.heightForWidth(300)
    assert narrow > wide, f"narrow ({narrow}px) should need more rows than wide ({wide}px)"


# ------------------------------------------------- downloading from catalog

@pytest.fixture
def workspace(themed, qapp, tmp_path, monkeypatch):
    """A real Workspace whose downloads never leave the machine.

    _on_catalog_install_request spawns a worker that resolves the recipe and
    starts a genuine transfer; without this stub these tests would hit live
    mirrors and pull down multi-gigabyte ISOs.
    """
    from src.ui.dashboard import DashboardView
    from src.ui.workspace import Workspace

    monkeypatch.setattr(DashboardView, "_worker_fetch_and_start_download",
                        lambda *a, **kw: None)

    ws = Workspace(drive_path=str(tmp_path), on_change_drive=lambda: None)
    ws.resize(1180, 760)
    ws.show()
    qapp.processEvents()
    let_listing_end(qapp, ws.library)
    yield ws
    # Left open, each would list its drive again whenever a later one comes up.
    ws.library.shutdown()
    ws._poll.stop()
    ws.deleteLater()


def test_downloading_keeps_you_in_the_catalog(workspace, qapp):
    """Regression: starting a download used to switch to the Downloaded page.

    That threw you out of the catalog every time, so queueing three
    distributions meant navigating back twice.
    """
    ws = workspace
    ws.go_to("catalog")
    qapp.processEvents()

    ws.catalog.rows["debian"]._on_button()
    qapp.processEvents()

    assert ws.stack.currentWidget() is ws.catalog, "download navigated away from the catalog"


def test_catalog_row_shows_progress_for_its_own_download(workspace, qapp):
    ws = workspace
    row = ws.catalog.rows["debian"]
    flavor = row.current_flavor()

    assert row.btn.text() == "Download"
    assert row.progress.isHidden()

    row._on_button()
    qapp.processEvents()

    assert row.is_downloading(flavor)
    assert not row.progress.isHidden(), "no progress indicator appeared"
    assert row.btn.text() == "Cancel", "the row offers no way to stop the transfer"
    # Size is not known until the response headers arrive.
    assert row.progress.maximum() == 0

    ck = ws.library.inventory_mgr._composite_key("debian", flavor)
    task = ws.library.active_tasks[ck] = _task(231, 700, speed=12.4)
    ws.library._on_progress_slot(ck, task)
    qapp.processEvents()

    assert row.progress.value() == 33
    assert "33%" in row.note.text()
    assert "12.4 MB/s" in row.note.text()


def test_cancel_from_the_catalog_stops_the_transfer(workspace, qapp):
    ws = workspace
    ws.go_to("catalog")
    qapp.processEvents()

    row = ws.catalog.rows["debian"]
    flavor = row.current_flavor()

    row._on_button()
    qapp.processEvents()
    assert len(ws.library.download_cards) == 1

    row._on_button()          # now reads "Cancel"
    qapp.processEvents()

    assert not row.is_downloading(flavor)
    assert row.btn.text() == "Download"
    assert row.progress.isHidden()
    assert ws.library.download_cards == {}, "the transfer was left running"
    assert ws.stack.currentWidget() is ws.catalog


def test_progress_belongs_to_the_selected_flavor_only(workspace, qapp):
    """Switching editions must not show another edition's progress bar."""
    ws = workspace
    row = ws.catalog.rows["debian"]
    assert row.combo is not None
    downloading = row.current_flavor()

    row._on_button()
    qapp.processEvents()
    assert row.btn.text() == "Cancel"

    row.combo.setCurrentIndex(1)
    qapp.processEvents()
    assert row.current_flavor() != downloading
    assert row.btn.text() == "Download", "a different edition looked like it was downloading"
    assert row.progress.isHidden()
    assert row.note.isHidden(), "the other edition's progress line stayed up"

    row.combo.setCurrentIndex(0)
    qapp.processEvents()
    assert row.btn.text() == "Cancel", "the downloading edition lost its state"
    assert not row.progress.isHidden()
    assert row.note.text() == "Starting…" and not row.note.isHidden()


def test_a_failure_stays_with_the_edition_that_failed(themed, qapp):
    from src.ui.catalog_view import CatalogView
    row = CatalogView(on_install=lambda r, f: None).rows["debian"]
    failed = row.current_flavor()
    row.set_downloading(failed)
    row.clear_downloading(failed, "mirror timed out")
    assert row.note.text() == "mirror timed out"

    row.combo.setCurrentIndex(1)
    assert row.note.isHidden(), "another edition showed this one's error"

    row.combo.setCurrentIndex(0)
    assert row.note.text() == "mirror timed out" and not row.note.isHidden()


def test_failed_download_leaves_its_reason_on_the_row(workspace, qapp):
    """A failure must not vanish the instant the progress bar disappears."""
    ws = workspace
    row = ws.catalog.rows["debian"]
    flavor = row.current_flavor()

    row._on_button()
    qapp.processEvents()

    ck = ws.library.inventory_mgr._composite_key("debian", flavor)
    ws.library._on_error_slot(ck, "Couldn't find a current release - mirror timed out")
    qapp.processEvents()

    assert not row.is_downloading(flavor)
    assert row.btn.text() == "Download"
    assert "mirror timed out" in row.note.text()
    assert not row.note.isHidden()

    # Starting again clears the stale message.
    row._on_button()
    qapp.processEvents()
    assert "mirror timed out" not in row.note.text()


def test_completed_download_marks_the_row_installed(workspace, qapp, tmp_path):
    ws = workspace
    row = ws.catalog.rows["debian"]
    flavor = row.current_flavor()

    row._on_button()
    qapp.processEvents()

    # Stand in for the worker finishing: the inventory is written by the slot.
    ck = ws.library.inventory_mgr._composite_key("debian", flavor)
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir(exist_ok=True)
    iso = managed / "debian-13.2.0-amd64-netinst.iso"
    iso.write_bytes(b"iso")

    task = DownloadTask("https://example.invalid/d.iso", str(iso))
    task._distro_meta = dict(key="debian", flavor_id=flavor, display_name="Debian Netinst",
                             version="13.2.0", filename=iso.name, sha256="",
                             url="https://example.invalid/d.iso")
    ws.library.active_tasks[ck] = task
    ws.library._on_complete_slot(ck, True, "Success")
    qapp.processEvents()

    assert not row.is_downloading(flavor)
    assert row.progress.isHidden()
    assert row.btn.isHidden(), "an installed edition offers nothing to download"
    assert not row.badge.isHidden(), "the Downloaded badge did not appear"


# ------------------------------------------- updating an installed ISO

@pytest.fixture
def installed(workspace, qapp, tmp_path):
    """The workspace with Arch and Debian already on the drive."""
    ws = workspace
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir(exist_ok=True)
    for key, flavor, name, version, fname in (
        ("arch", "standard", "Arch Linux", "2026.09.01", "archlinux-2026.09.01-x86_64.iso"),
        ("debian", "netinst", "Debian Netinst", "13.1.0", "debian-13.1.0-amd64-netinst.iso"),
    ):
        (managed / fname).write_bytes(b"iso")
        ws.library.inventory_mgr.add_or_update(
            key=key, flavor_id=flavor, display_name=name, version=version,
            filename=fname, size_bytes=3)
    ws.library.refresh_installed_list()
    qapp.processEvents()
    return ws


def _update(ws, qapp, ck="arch::standard", latest="2026.10.01"):
    """Find an update for a row and press its Update button."""
    card = ws.library.cards[ck]
    card.set_status_result(latest, "https://example.invalid/new.iso")
    card.btn_update.click()
    qapp.processEvents()
    return card


def test_update_progress_stays_on_the_row_being_updated(installed, qapp):
    """Regression: an update ran in a new row pinned to the top of the page,
    while the row it belonged to sat unchanged, still offering "Update"."""
    ws = installed
    card = _update(ws, qapp)

    assert ws.library.download_cards == {}, "the update got a separate row"
    assert ws.library.lbl_downloads.isHidden()
    assert card.is_downloading
    assert not card.progress.isHidden()
    assert card.btn_update.isHidden(), "still offering the update that is running"
    assert card.btn_remove.isHidden()
    assert not card.btn_cancel.isHidden(), "no way to stop the update"

    task = ws.library.active_tasks["arch::standard"] = _task(231, 700)
    ws.library._on_progress_slot("arch::standard", task)
    assert card.progress.value() == 33
    assert "33%" in card.meta.text()

    # The other row is not involved.
    assert not ws.library.cards["debian::netinst"].is_downloading


def test_finished_update_returns_the_row_to_normal(installed, qapp, tmp_path):
    ws = installed
    card = _update(ws, qapp)

    iso = tmp_path / "Managed_ISOs" / "archlinux-2026.10.01-x86_64.iso"
    iso.write_bytes(b"newer iso")
    task = DownloadTask("https://example.invalid/new.iso", str(iso))
    task._distro_meta = dict(key="arch", flavor_id="standard", display_name="Arch Linux",
                             version="2026.10.01", filename=iso.name, sha256="",
                             url="https://example.invalid/new.iso")
    ws.library.active_tasks["arch::standard"] = task
    ws.library._on_complete_slot("arch::standard", True, "Success")
    qapp.processEvents()

    assert ws.library.cards["arch::standard"] is card, "the row was rebuilt"
    assert not card.is_downloading
    assert card.progress.isHidden()
    assert card.status.text() == "Updated"
    assert "2026.10.01" in card.meta.text()
    assert card.btn_update.isHidden()
    assert not card.btn_remove.isHidden()


def test_cancelled_update_offers_the_update_again(installed, qapp):
    ws = installed
    card = _update(ws, qapp)

    card.btn_cancel.click()
    qapp.processEvents()

    assert "arch::standard" not in ws.library.active_tasks
    assert not card.is_downloading
    assert card.progress.isHidden()
    assert "2026.10.01" in card.status.text()
    assert not card.btn_update.isHidden()
    assert "2026.09.01" in card.meta.text()


def test_failed_update_says_why_on_its_row(installed, qapp):
    ws = installed
    card = _update(ws, qapp)

    ws.library._on_complete_slot("arch::standard", False, "Mirror timed out")
    qapp.processEvents()

    assert not card.is_downloading
    assert card.status.text() == "Download failed"
    assert "Mirror timed out" in card.meta.text()
    assert not card.btn_update.isHidden(), "a failed update cannot be retried"

    # Using the row again clears the message.
    card.btn_update.click()
    qapp.processEvents()
    assert card.is_downloading
    assert "Mirror timed out" not in card.meta.text()


def test_one_finished_download_keeps_other_rows_check_results(installed, qapp, tmp_path):
    """Regression: every completion rebuilt the whole list, which wiped the
    "Update to ..." pill and the Update button from every other row."""
    ws = installed
    arch = ws.library.cards["arch::standard"]
    arch.set_status_result("2026.10.01", "https://example.invalid/new.iso")

    ws.catalog.rows["fedora"]._on_button()
    qapp.processEvents()
    assert ws.library.cards["arch::standard"] is arch
    ck = next(iter(ws.library.download_cards))
    ws.library._cancel_download(ck)
    qapp.processEvents()

    assert ws.library.cards["arch::standard"] is arch
    assert "2026.10.01" in arch.status.text()
    assert not arch.btn_update.isHidden()


def test_failed_download_can_be_retried_from_the_catalog(workspace, qapp):
    """Regression: the failed row kept hold of the key until it was dismissed,
    so pressing Download again did nothing at all."""
    ws = workspace
    row = ws.catalog.rows["debian"]
    ck = ws.library.inventory_mgr._composite_key("debian", row.current_flavor())

    row._on_button()
    qapp.processEvents()
    ws.library._on_error_slot(ck, "mirror timed out")
    qapp.processEvents()
    failed = ws.library.download_cards[ck]

    row._on_button()
    qapp.processEvents()

    assert row.is_downloading(row.current_flavor()), "the retry was ignored"
    assert ws.library.download_cards[ck] is not failed
    assert ws.library.download_layout.count() == 1


def test_cancel_while_starting_does_not_start_the_download(workspace, qapp, tmp_path):
    """Regression: cancelling during "Starting…" removed the row, and the
    worker then started the transfer anyway, with nothing left to stop it."""
    ws = workspace
    row = ws.catalog.rows["debian"]
    ck = ws.library.inventory_mgr._composite_key("debian", row.current_flavor())

    row._on_button()
    qapp.processEvents()
    token = ws.library._download_tokens[ck]
    row._on_button()          # Cancel
    qapp.processEvents()

    started = []
    task = DownloadTask("https://example.invalid/d.iso", str(tmp_path / "d.iso"))
    task.start_async = lambda **kw: started.append(kw)
    ws.library._on_ready_slot(ck, token, task)

    assert started == []
    assert ck not in ws.library.active_tasks


def _adopt_everything(ws):
    """Say yes to every candidate, the way the adoption dialog would."""
    from src.ui.adopt_dialog import ADOPT
    ws.library.refresh_installed_list()
    candidates = ws.library._adoptable()
    ws.library._apply_adoption(candidates, {c.ventoy_path: ADOPT for c in candidates})


def test_remove_deletes_the_iso_of_the_row_that_was_clicked(workspace, qapp, tmp_path, monkeypatch):
    """Regression: with two ISOs of one distro on the drive, Remove on the
    second row asked about the second and then deleted the first."""

    ws = workspace
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir(exist_ok=True)
    first = managed / "archlinux-2026.03.01-x86_64.iso"
    second = managed / "archlinux-2026.09.01-x86_64.iso"
    first.write_bytes(b"iso")
    second.write_bytes(b"iso")
    _adopt_everything(ws)
    assert len(ws.library.cards) == 2

    from src.ui.dashboard import DashboardView
    monkeypatch.setattr(DashboardView, "_ask_removal", lambda self, item: "delete")
    card = next(c for c in ws.library.cards.values() if c.item.filename == second.name)
    card.btn_remove.click()
    qapp.processEvents()

    assert not second.exists()
    assert first.exists(), "Remove deleted a different ISO than the one clicked"
    assert [c.item.filename for c in ws.library.cards.values()] == [first.name]


@pytest.fixture
def two_arch_isos(workspace, qapp, tmp_path):
    """Two ISOs that are both arch::standard; the second gets a longer key."""
    ws = workspace
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir(exist_ok=True)
    first = managed / "archlinux-2026.03.01-x86_64.iso"
    second = managed / "archlinux-2026.09.01-x86_64.iso"
    first.write_bytes(b"iso")
    second.write_bytes(b"iso")
    _adopt_everything(ws)
    qapp.processEvents()
    keys = {c.item.filename: ck for ck, c in ws.library.cards.items()}
    return ws, first, second, keys[first.name], keys[second.name]


def test_update_runs_on_and_replaces_the_row_that_was_clicked(two_arch_isos, qapp, tmp_path):
    """Regression: Update on the second of two ISOs of one distro showed its
    progress on the first row, then deleted the first row's file."""
    ws, first, second, first_ck, second_ck = two_arch_isos
    lib = ws.library

    card = _update(ws, qapp, ck=second_ck)
    assert card.is_downloading
    assert not lib.cards[first_ck].is_downloading, "the update ran on the other row"

    iso = tmp_path / "Managed_ISOs" / "archlinux-2026.10.01-x86_64.iso"
    iso.write_bytes(b"newer iso")
    task = DownloadTask("https://example.invalid/new.iso", str(iso))
    task._distro_meta = dict(key="arch", flavor_id="standard", display_name="Arch Linux",
                             version="2026.10.01", filename=iso.name, sha256="",
                             url="https://example.invalid/new.iso")
    lib.active_tasks[second_ck] = task
    lib._on_complete_slot(second_ck, True, "Success")
    qapp.processEvents()

    assert first.exists(), "the update deleted a different ISO"
    assert not second.exists(), "the replaced ISO was left on the drive"
    assert lib.cards[first_ck].item.filename == first.name
    assert lib.cards[second_ck] is card
    assert card.item.filename == iso.name
    assert card.status.text() == "Updated"


def test_cancel_stops_the_update_of_the_row_that_was_clicked(two_arch_isos, qapp):
    ws, _, _, first_ck, second_ck = two_arch_isos
    card = _update(ws, qapp, ck=second_ck)
    assert second_ck in ws.library.active_tasks

    card.btn_cancel.click()
    qapp.processEvents()

    assert second_ck not in ws.library.active_tasks
    assert not card.is_downloading


def test_catalog_cancel_stops_a_download_started_from_any_row(two_arch_isos, qapp):
    """The catalog shows one bar per flavor, whichever row is fetching it."""
    ws, _, _, first_ck, second_ck = two_arch_isos
    card = _update(ws, qapp, ck=second_ck)
    assert ws.catalog.rows["arch"].is_downloading("standard")

    ws.catalog.rows["arch"]._on_button()      # now reads "Cancel"
    qapp.processEvents()

    assert not card.is_downloading, "Cancel in the catalog left the transfer running"
    assert ws.library.active_tasks == {}


def test_two_rows_cannot_download_the_same_file_at_once(two_arch_isos, qapp, tmp_path):
    ws, _, _, first_ck, second_ck = two_arch_isos
    lib = ws.library
    dest = str(tmp_path / "Managed_ISOs" / "archlinux-2026.10.01-x86_64.iso")

    _update(ws, qapp, ck=first_ck)
    running = DownloadTask("https://example.invalid/new.iso", dest)
    lib.active_tasks[first_ck] = running

    second = _update(ws, qapp, ck=second_ck)
    started = []
    task = DownloadTask("https://example.invalid/new.iso", dest)
    task.start_async = lambda **kw: started.append(kw)
    lib._on_ready_slot(second_ck, lib._download_tokens[second_ck], task)

    assert started == []
    assert not second.is_downloading
    assert "already being downloaded" in second.meta.text()
    assert lib.cards[first_ck].is_downloading


# ------------------------------------------------------------- adoption

@pytest.fixture
def drive_with_loose_isos(workspace, qapp, tmp_path):
    """The kind of drive that prompted this: official ISOs next to a customised
    Clonezilla and images the catalog knows nothing about."""
    ws = workspace
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir(exist_ok=True)
    for name in ("archlinux-2026.05.01-x86_64.iso",
                 "clonezilla-live-20260705-resolute-amd64.iso",
                 "clonezilla-live-galaxybook-20260808.iso",
                 "Win7_Pro_SP1_English_x64.iso"):
        (managed / name).write_bytes(b"iso")
    (tmp_path / "debian-13.4.0-amd64-netinst.iso").write_bytes(b"iso")
    ws.library.refresh_installed_list()
    qapp.processEvents()
    return ws


def test_nothing_is_adopted_without_being_asked(drive_with_loose_isos):
    """Regression: every ISO found became a row - rows nothing could update,
    and a customised Clonezilla offered an update that would overwrite it."""
    lib = drive_with_loose_isos.library

    assert lib.cards == {}
    assert not lib.btn_adopt.isHidden()
    assert lib.btn_adopt.text() == "Adopt ISOs (3)"


def test_adoption_dialog_offers_only_what_the_catalog_can_update(drive_with_loose_isos):
    from src.ui.adopt_dialog import AdoptDialog

    lib = drive_with_loose_isos.library
    candidates = lib._adoptable(include_excluded=True)
    dialog = AdoptDialog(candidates, {c.ventoy_path: lib._display_name(c) for c in candidates})

    offered = sorted(row.candidate.filename for row in dialog.rows)
    assert offered == ["archlinux-2026.05.01-x86_64.iso",
                       "clonezilla-live-20260705-resolute-amd64.iso",
                       "debian-13.4.0-amd64-netinst.iso"]
    assert all(choice == "" for choice in dialog.choices().values()), "an answer was pre-selected"

    row = dialog.rows[0]
    row.btn_adopt.click()
    assert row.choice() == "adopt"
    row.btn_exclude.click()
    assert row.choice() == "exclude", "both answers were left pressed"
    row.btn_exclude.click()
    assert row.choice() == ""


def test_adopting_and_excluding_from_the_dialog(drive_with_loose_isos, qapp, tmp_path):
    from src.ui.adopt_dialog import ADOPT, EXCLUDE

    lib = drive_with_loose_isos.library
    clonezilla = "clonezilla-live-20260705-resolute-amd64.iso"
    lib._apply_adoption(lib._adoptable(), {
        "/Managed_ISOs/archlinux-2026.05.01-x86_64.iso": ADOPT,
        "/debian-13.4.0-amd64-netinst.iso": ADOPT,
        f"/Managed_ISOs/{clonezilla}": EXCLUDE,
    })
    qapp.processEvents()

    assert sorted(lib.cards) == ["arch::standard", "debian::netinst"]
    assert lib.cards["arch::standard"].item.version == "2026.05.01"
    assert (tmp_path / "Managed_ISOs" / "debian-13.4.0-amd64-netinst.iso").exists()
    assert (tmp_path / "Managed_ISOs" / clonezilla).exists(), "an excluded ISO was removed"

    # Nothing is waiting. The exclusion is undone from the excluded ISO's own
    # row, which says it is left alone and still offers Adopt.
    assert lib.btn_adopt.isHidden()
    assert [c.filename for c in lib._adoptable(include_excluded=True)] == [clonezilla]

    assert not lib.lbl_unmanaged.isHidden()
    assert sorted(r.image.filename for r in lib.unmanaged_rows.values()) == [
        "Win7_Pro_SP1_English_x64.iso", clonezilla, "clonezilla-live-galaxybook-20260808.iso"]
    row = lib.unmanaged_rows[f"/Managed_ISOs/{clonezilla}"]
    assert "Left alone" in row.meta.fullText()
    assert not row.btn_adopt.isHidden()
    assert lib.unmanaged_rows[
        "/Managed_ISOs/clonezilla-live-galaxybook-20260808.iso"].btn_adopt.isHidden()


def test_adopted_isos_are_not_offered_for_adoption_again(drive_with_loose_isos, qapp, monkeypatch):
    """Regression: the dialog also listed what had already been adopted, so
    opening it after adopting showed the same ISOs again, as if it had not taken."""
    from src.ui import dashboard

    lib = drive_with_loose_isos.library
    _adopt_everything(drive_with_loose_isos)
    assert len(lib.cards) == 3

    assert lib.btn_adopt.isHidden(), "nothing is waiting and nothing is excluded"
    opened = []
    monkeypatch.setattr(dashboard, "AdoptDialog", lambda *a, **kw: opened.append(a))
    lib._open_adopt_dialog()
    assert opened == []


def test_remove_can_keep_the_file_and_stop_managing_it(drive_with_loose_isos, qapp, tmp_path, monkeypatch):
    """Deleting was the only way off the list - no way out for a customised
    ISO under an official name, or one adopted by mistake."""
    from src.ui.dashboard import DashboardView

    lib = drive_with_loose_isos.library
    _adopt_everything(drive_with_loose_isos)
    monkeypatch.setattr(DashboardView, "_ask_removal", lambda self, item: "release")

    lib.cards["arch::standard"].btn_remove.click()
    qapp.processEvents()

    assert sorted(lib.cards) == ["clonezilla::alternative", "debian::netinst"]
    # Out of Managed_ISOs, which holds only what VEIM manages, and still booting.
    assert not (tmp_path / "Managed_ISOs" / "archlinux-2026.05.01-x86_64.iso").exists()
    assert (tmp_path / "archlinux-2026.05.01-x86_64.iso").exists()
    # Left alone for good; the way back is Adopt on its row.
    assert lib._adoptable() == []
    assert lib.btn_adopt.isHidden()
    row = lib.unmanaged_rows["/archlinux-2026.05.01-x86_64.iso"]
    assert "Left alone" in row.meta.fullText()
    assert not row.btn_adopt.isHidden()


def test_adopt_all_respects_an_exclusion(drive_with_loose_isos):
    from src.ui.adopt_dialog import AdoptDialog

    lib = drive_with_loose_isos.library
    lib.inventory_mgr.set_excluded("clonezilla-live-20260705-resolute-amd64.iso", True)
    candidates = lib._adoptable(include_excluded=True)
    dialog = AdoptDialog(candidates, {})

    dialog.btn_all.click()

    choices = dialog.choices()
    assert choices["/Managed_ISOs/clonezilla-live-20260705-resolute-amd64.iso"] == "exclude"
    assert choices["/Managed_ISOs/archlinux-2026.05.01-x86_64.iso"] == "adopt"


def test_images_anywhere_on_the_stick_are_listed_where_they_are(
        drive_with_loose_isos, qapp, tmp_path):
    """Ventoy searches the whole stick, so an image in the root or any folder
    boots where it is. It is listed there and moved nowhere."""
    lib = drive_with_loose_isos.library
    (tmp_path / "HBCD_PE_x64.iso").write_bytes(b"iso")
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "shellx64.efi").write_bytes(b"efi")
    _adopt_everything(drive_with_loose_isos)
    qapp.processEvents()

    assert (tmp_path / "HBCD_PE_x64.iso").exists()
    assert (tmp_path / "tools" / "shellx64.efi").exists()
    assert "/HBCD_PE_x64.iso" in lib.unmanaged_rows
    assert "/tools/shellx64.efi" in lib.unmanaged_rows
    assert len(lib.cards) == 3


# ------------------------------------------------------ check all updates

@pytest.fixture
def held_checks(monkeypatch):
    """Update checks that wait to be answered by the test."""
    from src.ui.dashboard import DashboardView

    asked = []
    monkeypatch.setattr(
        DashboardView, "_handle_single_check",
        lambda self, item, card: asked.append(self._key_of(card)))
    return asked


def test_check_all_shows_that_it_is_checking(held_checks, installed, qapp):
    ws = installed
    lib = ws.library

    lib.btn_check_all.click()
    qapp.processEvents()

    assert sorted(held_checks) == ["arch::standard", "debian::netinst"]
    assert lib.btn_check_all.text() == "Checking…"
    assert not lib.btn_check_all.isEnabled()
    for card in lib.cards.values():
        assert card.status.text() == "Checking…"
        assert not card.btn_check.isEnabled()

    lib._on_check_slot("arch::standard", "2026.10.01", "https://example.invalid/a.iso")
    assert lib.btn_check_all.text() == "Checking…", "one row is still waiting"

    lib._on_check_slot("debian::netinst", "13.1.0", "https://example.invalid/d.iso")
    assert lib.btn_check_all.text() == "Check All Updates"
    assert lib.btn_check_all.isEnabled()
    assert "1 update available" in lib.subtitle.text()


def test_subtitle_stops_counting_an_update_once_it_is_underway(installed, qapp):
    """The header summarises what is waiting; a transfer on its way is not."""
    lib = installed.library
    lib._on_check_slot("arch::standard", "2026.10.01", "https://example.invalid/a.iso")
    lib._on_check_slot("debian::netinst", "13.1.0", "")
    assert "1 update available" in lib.subtitle.text()

    lib._on_catalog_install_request(registry().get_recipe("arch"), "standard")
    qapp.processEvents()
    assert lib.cards["arch::standard"].is_downloading
    assert "update" not in lib.subtitle.text()

    lib._on_error_slot("arch::standard", "mirror closed the connection")
    assert "1 update available" in lib.subtitle.text()


def test_checking_all_again_visibly_checks_again(held_checks, installed, qapp):
    """Regression: a second press left every row reading "Up to date"
    throughout, so there was no sign that anything had been asked."""
    ws = installed
    lib = ws.library

    lib.btn_check_all.click()
    lib._on_check_slot("arch::standard", "2026.09.01", "")
    lib._on_check_slot("debian::netinst", "13.1.0", "")
    assert all(c.status.text() == "Up to date" for c in lib.cards.values())
    assert "all up to date" in lib.subtitle.text()

    del held_checks[:]
    lib.btn_check_all.click()
    qapp.processEvents()

    assert len(held_checks) == 2, "the second press did not check anything"
    assert all(c.status.text() == "Checking…" for c in lib.cards.values())
    assert lib.btn_check_all.text() == "Checking…"


def test_check_all_leaves_a_row_that_is_updating_alone(held_checks, installed, qapp):
    ws = installed
    card = _update(ws, qapp)

    ws.library.btn_check_all.click()
    qapp.processEvents()

    assert held_checks == ["debian::netinst"]
    assert card.is_downloading

    ws.library._on_check_slot("debian::netinst", "13.1.0", "")
    assert ws.library.btn_check_all.isEnabled(), "still waiting on a row it never asked"


def test_check_all_leaves_out_what_the_catalog_no_longer_has(held_checks, installed, qapp,
                                                             tmp_path):
    ws = installed
    # A record whose recipe has since left the catalog.
    (tmp_path / "Managed_ISOs" / "retired.iso").write_bytes(b"iso")
    ws.library.inventory_mgr.add_or_update(
        key="custom", flavor_id="default", display_name="Retired", version="1",
        filename="retired.iso", url="https://example.invalid/retired.iso")
    ws.library.refresh_installed_list()
    custom = ws.library.cards["custom::default"]

    ws.library.btn_check_all.click()

    assert custom.status.text() == "No longer in the catalog"
    assert sorted(held_checks) == ["arch::standard", "debian::netinst"]
    ws.library._on_check_slot("arch::standard", "2026.09.01", "")
    ws.library._on_check_slot("debian::netinst", "13.1.0", "")
    assert ws.library.btn_check_all.text() == "Check All Updates"
    assert ws.library.subtitle.text() == "3 ISOs  ·  all up to date"


# ------------------------------------------------------------- dropdowns

def _open(combo, qapp):
    combo.showPopup()
    for _ in range(6):
        qapp.processEvents()
    return combo.view(), combo.view().window()


def test_dropdown_shows_every_option_without_scrolling(themed, qapp):
    """Regression: Fusion's menu-style popup capped the height and added
    hover-scroll arrows. Seven Ubuntu flavors did not fit in the 171px it
    allowed, so options hid behind an interaction nothing here needs."""
    from src.ui.catalog_view import CatalogView

    view_page = CatalogView(on_install=lambda r, f: None)
    view_page.resize(1000, 700)
    view_page.show()
    qapp.processEvents()

    # Whichever entry has the longest list: the promise is about that one.
    combo = max((row.combo for row in view_page.rows.values() if row.combo is not None),
                key=lambda c: c.count())
    assert combo.count() >= 12
    listview, container = _open(combo, qapp)

    needed = combo.count() * listview.sizeHintForRow(0)
    assert listview.height() >= needed, (
        f"list is {listview.height()}px for {needed}px of rows - it scrolls"
    )

    scrollers = [c for c in container.children()
                 if c.isWidgetType() and c is not listview]
    assert not scrollers, f"popup still has scroller widgets: {scrollers}"
    assert not listview.verticalScrollBar().isVisible()
    combo.hidePopup()


def test_dropdown_that_fits_cannot_scroll_to_an_empty_row(themed, qapp):
    """Regression: the popup's border was styled after Qt sized the popup, so
    on Linux it took 2px from a list sized to fit its rows exactly. QListView
    scrolls by whole items, so the wheel moved the list a row, onto an empty
    line. The outer height above still passes then: it includes the padding."""
    from src.ui.theme import generate_stylesheet
    from src.ui.catalog_view import CatalogView

    page = CatalogView(on_install=lambda r, f: None)
    # The app's stylesheet gives the rows and the list the sizes that matter.
    page.setStyleSheet(generate_stylesheet(themed.current))
    page.resize(1000, 700)
    page.show()
    qapp.processEvents()

    combo = page.rows["fedora"].combo
    listview, _ = _open(combo, qapp)
    rows = sum(listview.sizeHintForRow(i) for i in range(combo.count()))
    assert listview.viewport().height() >= rows, (
        f"{listview.viewport().height()}px of list for {rows}px of rows")
    assert listview.verticalScrollBar().maximum() == 0
    combo.hidePopup()


def test_dropdown_draws_a_single_box(themed, qapp):
    """Regression: the container's stylesheet said `QFrame`, and QListView is a
    QFrame - so the list drew its own border inside the container's."""
    from src.ui.catalog_view import CatalogView

    page = CatalogView(on_install=lambda r, f: None)
    page.resize(1000, 700)
    page.show()
    qapp.processEvents()

    combo = page.rows["fedora"].combo
    listview, container = _open(combo, qapp)

    # frameWidth covers border plus padding; the list carries padding only.
    assert listview.frameWidth() <= 4, (
        f"list has a frame of {listview.frameWidth()}px - it is drawing a second border"
    )
    # The list fills the container apart from its border, so no halo shows
    # around it. The bug this guards against left a 6px band top and bottom;
    # a couple of pixels of border is both expected and invisible, because the
    # container and the list are painted the same colour.
    slack_h = container.height() - listview.height()
    slack_w = container.width() - listview.width()
    assert slack_h <= 4 and slack_w <= 4, (
        f"container {container.size().toTuple()} vs list {listview.size().toTuple()}: "
        f"{slack_w}x{slack_h}px of container is showing around the list"
    )
    combo.hidePopup()


def test_dropdown_survives_a_theme_change(themed, qapp):
    """The popup frame is restyled on open, so it must follow the palette."""
    from src.ui.theme import theme_manager
    from src.ui.catalog_view import CatalogView

    page = CatalogView(on_install=lambda r, f: None)
    page.show()
    qapp.processEvents()
    combo = page.rows["fedora"].combo

    _, container = _open(combo, qapp)
    assert theme_manager.current.bg_card in container.styleSheet()
    combo.hidePopup()

    theme_manager.set_theme("Solarized Light")
    try:
        _, container = _open(combo, qapp)
        assert theme_manager.current.bg_card in container.styleSheet()
        combo.hidePopup()
    finally:
        theme_manager.set_theme("Dark Modern")


# ------------------------------------------------- room for an update

def _new_task(tmp_path, name="archlinux-2026.10.01-x86_64.iso"):
    task = DownloadTask("https://example.invalid/new.iso", str(tmp_path / "Managed_ISOs" / name))
    task.start_async = lambda **kw: None
    return task


def _old_iso_in_the_way(tmp_path, monkeypatch):
    """A drive where 1500 bytes fit only once the 1000 of the old ISO are gone."""
    import src.ui.transfers as transfers
    old = tmp_path / "Managed_ISOs" / "archlinux-2026.09.01-x86_64.iso"
    old.write_bytes(b"x" * 1000)
    monkeypatch.setattr(transfers, "free_for_download", lambda d: 800)
    return old, transfers.SpacePlan(needed=1500, free=800, old_path=str(old), old_size=1000)


def test_space_plan_fits_when_the_old_iso_is_gone(installed, tmp_path, monkeypatch):
    """The new release does not fit beside the old one, but would in its place."""
    import src.ui.transfers as transfers
    lib = installed.library
    old = tmp_path / "Managed_ISOs" / "archlinux-2026.09.01-x86_64.iso"
    old.write_bytes(b"x" * 1000)

    monkeypatch.setattr(transfers, "probe_size", lambda url, session=None: 1500)
    monkeypatch.setattr(transfers, "free_for_download", lambda d: 800)
    plan = lib._space_plan("arch::standard", _new_task(tmp_path))
    assert isinstance(plan, transfers.SpacePlan)
    assert (plan.needed, plan.free, plan.old_size) == (1500, 800, 1000)
    assert plan.old_path == str(old)

    monkeypatch.setattr(transfers, "free_for_download", lambda d: 1600)
    assert lib._space_plan("arch::standard", _new_task(tmp_path)) is None, "it fits as it is"

    monkeypatch.setattr(transfers, "free_for_download", lambda d: 400)
    assert "Not enough space" in lib._space_plan("arch::standard", _new_task(tmp_path))

    # A fresh install has no old ISO to give up.
    monkeypatch.setattr(transfers, "free_for_download", lambda d: 800)
    assert "Not enough space" in lib._space_plan("mint::cinnamon", _new_task(tmp_path, "m.iso"))

    # Unknown size: the transfer checks for itself once it knows.
    monkeypatch.setattr(transfers, "probe_size", lambda url, session=None: 0)
    assert lib._space_plan("arch::standard", _new_task(tmp_path)) is None


def test_space_plan_counts_a_partial_download_already_on_the_drive(installed, tmp_path, monkeypatch):
    import src.ui.transfers as transfers
    lib = installed.library
    (tmp_path / "Managed_ISOs" / "archlinux-2026.10.01-x86_64.iso.part").write_bytes(b"p" * 700)
    monkeypatch.setattr(transfers, "probe_size", lambda url, session=None: 1500)
    monkeypatch.setattr(transfers, "free_for_download", lambda d: 800)
    assert lib._space_plan("arch::standard", _new_task(tmp_path)) is None


def test_declining_to_delete_the_old_iso_keeps_it_and_says_why(installed, qapp, tmp_path, monkeypatch):
    import src.ui.dashboard as dash
    lib = installed.library
    card = _update(installed, qapp)
    old, plan = _old_iso_in_the_way(tmp_path, monkeypatch)
    monkeypatch.setattr(dash.DashboardView, "_ask_reclaim", lambda self, item, plan: False)

    lib._on_space_slot("arch::standard", lib._download_tokens["arch::standard"],
                       _new_task(tmp_path), plan)
    qapp.processEvents()

    assert old.exists()
    assert not card.is_downloading
    assert "Not enough space" in card.meta.text()
    assert "arch::standard" not in lib.active_tasks
    assert "arch::standard" in lib.cards


def test_deleting_the_old_iso_first_then_failing_leaves_no_row(installed, qapp, tmp_path, monkeypatch):
    """What the dialog warns of: a failed download after the old ISO was
    given up means neither is on the drive, and the row goes with them. The
    reason stays, among the downloads."""
    import src.ui.dashboard as dash
    lib = installed.library
    card = _update(installed, qapp)
    old, plan = _old_iso_in_the_way(tmp_path, monkeypatch)
    monkeypatch.setattr(dash.DashboardView, "_ask_reclaim", lambda self, item, plan: True)
    warned = []
    monkeypatch.setattr(dash.QMessageBox, "warning",
                        staticmethod(lambda *a, **kw: warned.append(a)))

    task = _new_task(tmp_path)
    lib._on_space_slot("arch::standard", lib._download_tokens["arch::standard"], task, plan)
    found_again(installed, "arch::standard", task, plan.needed)
    qapp.processEvents()

    assert not old.exists(), "the old ISO was not deleted to make room"
    assert card.is_downloading
    assert lib.active_tasks["arch::standard"] is task
    assert "arch::standard" in lib._reclaimed

    lib._on_complete_slot("arch::standard", False, "mirror closed the connection")
    qapp.processEvents()

    assert "arch::standard" not in lib.cards, "a row with no ISO behind it"
    assert "arch::standard" not in lib.inventory_mgr.items
    assert lib._reclaimed == set()
    failed = lib.download_cards["arch::standard"].meta.text()
    assert "mirror closed the connection" in failed and "no longer on the drive" in failed
    assert warned == [], "a line on the page does"
    assert "debian::netinst" in lib.cards, "the other row is not involved"


def test_deleting_the_old_iso_first_then_succeeding_is_an_ordinary_update(
        installed, qapp, tmp_path, monkeypatch):
    import src.ui.dashboard as dash
    lib = installed.library
    card = _update(installed, qapp)
    old, plan = _old_iso_in_the_way(tmp_path, monkeypatch)
    monkeypatch.setattr(dash.DashboardView, "_ask_reclaim", lambda self, item, plan: True)

    task = _new_task(tmp_path)
    task._distro_meta = dict(key="arch", flavor_id="standard", display_name="Arch Linux",
                             version="2026.10.01", filename=os.path.basename(task.dest_path),
                             sha256="", url=task.url)
    lib._on_space_slot("arch::standard", lib._download_tokens["arch::standard"], task, plan)
    found_again(installed, "arch::standard", task, plan.needed)
    (tmp_path / "Managed_ISOs" / task._distro_meta["filename"]).write_bytes(b"new")
    lib._on_complete_slot("arch::standard", True, "Success")
    qapp.processEvents()

    assert lib.cards["arch::standard"] is card
    assert card.item.version == "2026.10.01"
    assert card.status.text() == "Updated"
    assert lib._reclaimed == set()


def test_cancelling_after_the_old_iso_was_deleted_drops_the_row(installed, qapp, tmp_path, monkeypatch):
    import src.ui.dashboard as dash
    lib = installed.library
    card = _update(installed, qapp)
    old, plan = _old_iso_in_the_way(tmp_path, monkeypatch)
    monkeypatch.setattr(dash.DashboardView, "_ask_reclaim", lambda self, item, plan: True)
    warned = []
    monkeypatch.setattr(dash.QMessageBox, "warning",
                        staticmethod(lambda *a, **kw: warned.append(a)))

    lib._on_space_slot("arch::standard", lib._download_tokens["arch::standard"],
                       _new_task(tmp_path), plan)
    found_again(installed, "arch::standard", _new_task(tmp_path), plan.needed)
    assert not old.exists()
    card.btn_cancel.click()
    qapp.processEvents()

    assert "arch::standard" not in lib.cards
    assert warned == [], "cancelling was the user's own choice"


def test_a_transfer_cancelled_while_its_size_was_looked_up_never_asks(installed, qapp, tmp_path, monkeypatch):
    import src.ui.dashboard as dash
    lib = installed.library
    card = _update(installed, qapp)
    token = lib._download_tokens["arch::standard"]
    card.btn_cancel.click()
    qapp.processEvents()

    asked = []
    monkeypatch.setattr(dash.DashboardView, "_ask_reclaim",
                        lambda self, item, plan: asked.append(1) or True)
    old, plan = _old_iso_in_the_way(tmp_path, monkeypatch)
    lib._on_space_slot("arch::standard", token, _new_task(tmp_path), plan)

    assert asked == []
    assert old.exists()


# ------------------------------------------------- space spoken for

def test_capacity_bar_shows_reserved_space_after_the_used_part(themed):
    from src.ui.components import CapacityBar
    bar = CapacityBar()
    bar.resize(100, 6)

    bar.set_used_fraction(0.5)
    assert bar._reserved.isHidden()

    bar.set_used_fraction(0.5, 0.2)
    assert not bar._reserved.isHidden()
    assert bar._fill.width() == 50
    assert bar._reserved.width() == 70, "the reserved segment extends the used one"

    # It cannot promise more than the drive has.
    bar.set_used_fraction(0.9, 0.5)
    assert bar._reserved_ratio == pytest.approx(0.1)

    # Used plus reserved is what counts as nearly full.
    bar.set_used_fraction(0.6, 0.35)
    assert bar._fill.objectName() == "capacityFillWarn"


def test_sidebar_reports_space_reserved_for_downloads(themed):
    from src.ui.sidebar import Sidebar
    bar = Sidebar()

    bar.set_drive("K:\\", free_gb=64.8, total_gb=119.2)
    assert bar.lbl_space.text() == "64.8 GB free of 119 GB"
    assert bar.lbl_reserved.isHidden()

    bar.set_drive("K:\\", free_gb=64.8, total_gb=119.2, reserved_gb=4.2)
    assert bar.lbl_space.text() == "60.6 GB free of 119 GB", "free is what is left after the downloads"
    assert bar.lbl_reserved.text() == "4.2 GB reserved for downloads"
    assert not bar.lbl_reserved.isHidden()
    assert bar.capacity._reserved_ratio == pytest.approx(4.2 / 119.2)

    bar.set_drive("K:\\", free_gb=64.8, total_gb=119.2, reserved_gb=0)
    assert bar.lbl_reserved.isHidden()


def test_sidebar_follows_the_downloads(installed, qapp, monkeypatch):
    """The sidebar re-reads the drive when a transfer starts and ends, and
    polls quickly while one runs."""
    from src.ui import workspace as wsmod
    from src.ui.dashboard import DashboardView
    ws = installed
    monkeypatch.setattr(DashboardView, "reserved_gb", staticmethod(lambda: 4.2))

    assert ws._poll.isActive()
    assert ws._poll.interval() == wsmod.POLL_IDLE_MS
    assert ws.sidebar.lbl_reserved.isHidden(), "nothing has started yet"

    _update(ws, qapp)
    assert ws.sidebar.lbl_reserved.text() == "4.2 GB reserved for downloads"
    assert ws._poll.interval() == wsmod.POLL_BUSY_MS

    monkeypatch.setattr(DashboardView, "reserved_gb", staticmethod(lambda: 0.0))
    ws.library._on_complete_slot("arch::standard", False, "gone")
    qapp.processEvents()
    assert ws.sidebar.lbl_reserved.isHidden()
    assert ws._poll.interval() == wsmod.POLL_IDLE_MS


def test_the_poll_itself_updates_the_sidebar(installed, qapp, monkeypatch):
    from src.ui.dashboard import DashboardView
    ws = installed
    monkeypatch.setattr(DashboardView, "drive_stats", lambda self: (10.0, 100.0))
    ws._poll.timeout.emit()
    assert ws.sidebar.lbl_space.text() == "10.0 GB free of 100 GB"


# ------------------------------------------------------- retries on the row

def test_rows_show_the_retry_countdown_instead_of_a_dead_speed(themed):
    from src.ui.distro_card import DistroCard
    from src.ui.downloading_card import DownloadingCard

    task = _task(1056, 4800, speed=0.0, eta=0)
    task.note = "Connection lost, retrying in 5 s (2 of 4)"

    row = DistroCard(_item(), lambda *a: None, lambda *a: None, lambda *a: None)
    row.begin_download()
    row.update_progress(task)
    assert row.meta.text().startswith("Connection lost, retrying in 5 s (2 of 4)")
    assert "0.0 MB/s" not in row.meta.text()
    assert row.progress.value() == 22, "the bar keeps what was fetched"

    card = DownloadingCard("ubuntu", "Ubuntu", "Desktop")
    card.update_progress(task)
    assert card.meta.text().startswith("Connection lost, retrying in 5 s (2 of 4)")
    assert "1.0 of 4.7 GB" in card.meta.text()

    task.note = ""
    row.update_progress(task)
    assert row.meta.text().startswith("Downloading  ·  22%")

    row.set_status_result("2026.10.06", "https://example.org/x.iso")
    row.begin_download()
    row.update_progress(task)
    assert row.meta.text().startswith("Updating to 2026.10.06  ·  22%  ·  ")


# ---------------------------------------------------- not managed by VEIM

def _ventoy_aliases(tmp_path) -> list:
    import json
    with open(tmp_path / "ventoy" / "ventoy.json", encoding="utf-8") as f:
        return json.load(f)["menu_alias"]


@pytest.fixture
def loose_image(workspace, qapp, tmp_path):
    """One image in Managed_ISOs that the catalog does not know."""
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir(exist_ok=True)
    (managed / "mine.iso").write_bytes(b"iso")
    workspace.library.refresh_installed_list()
    qapp.processEvents()
    return workspace.library


def test_drive_map_gives_unmanaged_images_a_block_of_their_own(themed):
    from src.ui.components import DriveMap
    gib = 1024 ** 3
    drive_map = DriveMap()
    drive_map.set_isos([("arch::", "arch", "Arch Linux", 2 * gib)])
    drive_map.set_unmanaged(5 * gib)
    drive_map.set_drive(total_gb=64, free_gb=40)
    assert [(name, round(gb, 1)) for name, gb, _ in drive_map.parts()] == [
        ("Arch Linux", 2.0), ("Not managed by VEIM", 5.0), ("Other files", 17.0)]
    drive_map.resize(700, drive_map.sizeHint().height())
    assert not drive_map.grab().isNull()


def test_unmanaged_section_is_hidden_when_there_is_nothing_to_list(installed):
    lib = installed.library
    assert lib.unmanaged_rows == {}
    assert lib.lbl_unmanaged.isHidden()


def test_an_efi_in_a_subfolder_gets_a_row_and_the_drive_is_not_empty(workspace, qapp, tmp_path):
    lib = workspace.library
    tools = tmp_path / "Managed_ISOs" / "tools"
    tools.mkdir(parents=True)
    (tools / "shell.efi").write_bytes(b"efi")
    lib.refresh_installed_list()
    qapp.processEvents()

    row = lib.unmanaged_rows["/Managed_ISOs/tools/shell.efi"]
    assert row.title.fullText() == "shell.efi"
    assert "tools/shell.efi" in row.meta.fullText()
    assert "EFI application" in row.meta.fullText()
    assert row.btn_adopt.isHidden(), "nothing to keep up to date"
    assert not lib.lbl_unmanaged.isHidden()
    # Only unmanaged files on the drive: the list, not "No distributions yet".
    assert lib.empty_container.isHidden()
    assert not lib.scroll.isHidden()


def test_delete_asks_with_cancel_as_the_default(loose_image, qapp, tmp_path, monkeypatch):
    from src.ui import dashboard as dash
    shown = []
    monkeypatch.setattr(dash.QMessageBox, "exec", lambda box: shown.append(box))

    loose_image.unmanaged_rows["/Managed_ISOs/mine.iso"].btn_delete.click()
    qapp.processEvents()

    [box] = shown
    assert "mine.iso" in box.text() and "cannot be undone" in box.informativeText()
    assert box.defaultButton() is box.button(dash.QMessageBox.StandardButton.Cancel)
    assert (tmp_path / "Managed_ISOs" / "mine.iso").exists(), "deleted without a yes"


def test_delete_once_confirmed_removes_the_file_and_the_row(loose_image, qapp, tmp_path, monkeypatch):
    from src.ui.dashboard import DashboardView
    monkeypatch.setattr(DashboardView, "_ask_delete", lambda self, image: True)

    loose_image.unmanaged_rows["/Managed_ISOs/mine.iso"].btn_delete.click()
    qapp.processEvents()

    assert not (tmp_path / "Managed_ISOs" / "mine.iso").exists()
    assert loose_image.unmanaged_rows == {}
    assert loose_image.lbl_unmanaged.isHidden()


def test_menu_name_of_an_unmanaged_image_goes_into_ventoy_json(loose_image, qapp, tmp_path,
                                                               monkeypatch):
    from src.ui import row_actions
    asked = []
    monkeypatch.setattr(row_actions.QInputDialog, "getText",
                        lambda *a: asked.append(a[4]) or ("My Tools", True))

    loose_image.unmanaged_rows["/Managed_ISOs/mine.iso"].btn_rename.click()
    qapp.processEvents()

    assert asked == ["mine.iso"], "prefilled with what the menu shows now"
    assert {"image": "/Managed_ISOs/mine.iso", "alias": "My Tools"} in _ventoy_aliases(tmp_path)
    assert loose_image.unmanaged_rows["/Managed_ISOs/mine.iso"].title.fullText() == "My Tools"


def test_only_an_image_veim_does_not_recognise_can_be_named(installed, qapp, tmp_path):
    """What VEIM manages, or could, is named for what it is - distro, edition
    and version - and only an unrecognised image takes a name of the user's."""
    lib = installed.library
    (tmp_path / "Managed_ISOs" / "debian-13.4.0-amd64-netinst.iso").write_bytes(b"iso")
    (tmp_path / "mine.efi").write_bytes(b"efi")
    lib.refresh_installed_list()

    assert not hasattr(lib.cards["arch::standard"], "btn_rename")
    assert {"image": "/Managed_ISOs/archlinux-2026.09.01-x86_64.iso",
            "alias": f"{ARCH_NAME} 2026.09.01"} in _ventoy_aliases(tmp_path)
    assert lib.unmanaged_rows["/Managed_ISOs/debian-13.4.0-amd64-netinst.iso"].btn_rename.isHidden()
    assert not lib.unmanaged_rows["/mine.efi"].btn_rename.isHidden()


def test_adopting_a_recognised_image_turns_it_into_an_installed_row(workspace, qapp, tmp_path):
    lib = workspace.library
    sub = tmp_path / "Managed_ISOs" / "linux"
    sub.mkdir(parents=True)
    (sub / "archlinux-2026.05.01-x86_64.iso").write_bytes(b"iso")
    lib.refresh_installed_list()
    qapp.processEvents()

    row = lib.unmanaged_rows["/Managed_ISOs/linux/archlinux-2026.05.01-x86_64.iso"]
    assert not row.btn_adopt.isHidden()
    row.btn_adopt.click()
    qapp.processEvents()

    assert (tmp_path / "Managed_ISOs" / "archlinux-2026.05.01-x86_64.iso").exists()
    assert list(lib.cards) == ["arch::standard"]
    assert lib.cards["arch::standard"].item.version == "2026.05.01"
    assert lib.unmanaged_rows == {}


def test_a_long_filename_does_not_widen_the_list(loose_image, qapp, tmp_path):
    """A title that claimed its full width made the list wider than the page,
    and every row's buttons ran off the right edge."""
    lib = loose_image
    (tmp_path / "Managed_ISOs" / ("x" * 120 + ".iso")).write_bytes(b"iso")
    lib.refresh_installed_list()
    short = lib.unmanaged_rows["/Managed_ISOs/mine.iso"]
    long = lib.unmanaged_rows["/Managed_ISOs/" + "x" * 120 + ".iso"]
    assert long.minimumSizeHint().width() == short.minimumSizeHint().width()


def test_every_row_fits_the_narrowest_window(themed, qapp, tmp_path, monkeypatch):
    """Regression: a fourth labelled button pushed a row's last one out of the
    list at the window's minimum width, where nothing scrolls sideways."""
    from src.core.branding import load_fonts
    from src.ui.app import VEIMMainWindow
    from src.ui.dashboard import DashboardView
    load_fonts()        # widths are the shipped typeface's, as main.py loads it
    monkeypatch.setattr(DashboardView, "_worker_fetch_and_start_download",
                        lambda *a, **kw: None)
    (tmp_path / "Managed_ISOs").mkdir()
    (tmp_path / "Managed_ISOs" / "archlinux-2026.05.01-x86_64.iso").write_bytes(b"iso")
    for name in ("mine.iso", "debian-13.4.0-amd64-netinst.iso"):
        (tmp_path / name).write_bytes(b"iso")
    window = VEIMMainWindow()
    window.show_workspace(str(tmp_path))
    window.show()
    qapp.processEvents()
    lib = window.centralWidget().library
    lib.inventory_mgr.add_or_update("arch", "standard", "Arch Linux", "2026.05.01",
                                    "archlinux-2026.05.01-x86_64.iso", 3)
    lib.refresh_installed_list()
    lib.cards["arch::standard"].set_status_result("2026.10.01", "https://x/y.iso")
    assert lib.unmanaged_rows["/debian-13.4.0-amd64-netinst.iso"].btn_adopt.isVisible()

    window.resize(window.minimumSize())
    for _ in range(5):
        qapp.processEvents()

    from PySide6.QtWidgets import QPushButton
    viewport = lib.scroll.viewport()
    for row in [*lib.cards.values(), *lib.unmanaged_rows.values()]:
        edge = max(b.mapTo(viewport, b.rect().topRight()).x()
                   for b in row.findChildren(QPushButton) if b.isVisible())
        assert edge < viewport.width(), row.title.text()
    window.close()


def _age(*paths):
    """Make files look settled: tidying leaves alone what changed this minute."""
    old = time.time() - 3600
    for path in paths:
        os.utime(path, (old, old))


def test_opening_a_drive_sorts_out_managed_isos_and_says_what_it_did(
        themed, qapp, tmp_path, monkeypatch, tidy_reports):
    from PySide6.QtCore import Qt
    from src.ui.dashboard import DashboardView
    from src.ui.workspace import Workspace
    monkeypatch.setattr(DashboardView, "_worker_fetch_and_start_download", lambda *a, **kw: None)
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir()
    (managed / "archlinux-2026.05.01-x86_64.iso").write_bytes(b"iso")
    (managed / "Win7_Pro_SP1_English_x64.iso").write_bytes(b"iso")
    _age(managed, managed / "archlinux-2026.05.01-x86_64.iso", managed / "Win7_Pro_SP1_English_x64.iso")

    ws = Workspace(drive_path=str(tmp_path), on_change_drive=lambda: None)
    ws.show()
    qapp.processEvents()

    [done] = tidy_reports
    assert sorted((d.name, d.outcome) for d in done) == [
        ("Win7_Pro_SP1_English_x64.iso", "moved"), ("archlinux-2026.05.01-x86_64.iso", "adopted")]
    lib = ws.library
    assert list(lib.cards) == ["arch::standard"]
    assert list(lib.unmanaged_rows) == ["/Win7_Pro_SP1_English_x64.iso"]

    # Dropped in while VEIM was in the background: sorted out on coming back.
    (managed / "mine.iso").write_bytes(b"iso")
    lib._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert len(tidy_reports) == 1, "a file still arriving is left until it settles"
    _age(managed, managed / "mine.iso")
    lib._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert [(d.name, d.detail) for d in tidy_reports[-1]] == [("mine.iso", "/mine.iso")]


def test_a_file_that_cannot_be_moved_is_reported_once(workspace, qapp, tmp_path, monkeypatch,
                                                      tidy_reports):
    from src.core.inventory import InventoryManager
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir(exist_ok=True)
    (managed / "locked.iso").write_bytes(b"iso")
    _age(managed / "locked.iso")
    monkeypatch.setattr(InventoryManager, "_evict", lambda self, name: ("", "in use"))
    lib = workspace.library

    lib.tidy_managed()
    lib.tidy_managed()

    assert len(tidy_reports) == 1
    assert [(d.name, d.outcome) for d in tidy_reports[0]] == [("locked.iso", "stayed")]

    # Something new later: the report is about that, not the old stuck file.
    (managed / "other.iso").write_bytes(b"iso")
    _age(managed / "other.iso")
    monkeypatch.setattr(InventoryManager, "_evict",
                        lambda self, name: ("", "in use") if name == "locked.iso"
                        else (name, ""))
    lib.tidy_managed()
    assert [(d.name, d.outcome) for d in tidy_reports[1]] == [("other.iso", "moved")]


def test_a_recognised_image_the_catalog_cannot_update_can_be_named(workspace, qapp, tmp_path,
                                                                   monkeypatch):
    from src.ui.dashboard import DashboardView
    monkeypatch.setattr(DashboardView, "_adoptable_image", staticmethod(lambda image: False))
    (tmp_path / "debian-13.4.0-amd64-netinst.iso").write_bytes(b"iso")
    lib = workspace.library
    lib.refresh_installed_list()

    row = lib.unmanaged_rows["/debian-13.4.0-amd64-netinst.iso"]
    assert row.btn_adopt.isHidden() and not row.btn_rename.isHidden()


def test_a_check_that_outlives_its_drive_view_reports_to_no_one(themed, qapp, tmp_path):
    """Regression: switching drives while an update check ran raised
    "Signal source has been deleted" in the check's thread."""
    import threading
    from src.ui.dashboard import DashboardView
    from PySide6.QtCore import QCoreApplication, QEvent
    view = DashboardView(str(tmp_path))
    from src.ui.update_checks import Answer
    checks = view.checks
    view.deleteLater()
    # processEvents() leaves deferred deletes alone; this is the drive switch.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    errors = []

    def worker():
        try:
            checks.answered.emit("arch::standard", Answer("Unavailable"))
        except Exception as e:          # noqa: BLE001 - the regression is any exception
            errors.append(e)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    qapp.processEvents()
    assert errors == []


def test_the_catalog_says_downloading_once_bytes_arrive(themed, qapp):
    """Regression: a mirror that sends no size kept the catalog on
    "Starting…" for the whole download."""
    from src.ui.catalog_view import CatalogView
    row = CatalogView(on_install=lambda r, f: None).rows["debian"]
    flavor = row.current_flavor()

    row.set_downloading(flavor)
    assert row.note.text() == "Starting…"

    row.set_downloading(flavor, _task(50, 0, speed=4.0))
    assert row.note.text() == "Downloading  ·  50 MB  ·  4.0 MB/s  ·  size unknown"
    assert row.progress.maximum() == 0, "no size: an indeterminate bar"

    row.set_downloading(flavor, _task(1056, 4800, speed=4.0, eta=200))
    assert row.note.text().startswith("Downloading  ·  22%  ·  4 min left  ·  1.0 of 4.7 GB")
    assert row.progress.value() == 22


def test_the_flavor_list_answers_the_pointer_without_losing_the_choice(themed, qapp):
    """Regression: the list looked inert - Fusion moved the selection, which
    marks the current edition, with the pointer, in a shade barely off the
    list's own. Hover is its own look now, and the choice stays marked."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    from src.ui.components import FlavorCombo
    from src.ui.theme import generate_stylesheet
    combo = FlavorCombo()
    combo.addItems(["Desktop", "Server", "Netinst"])
    combo.show()
    listview, _ = _open(combo, qapp)
    assert listview.hasMouseTracking()
    chosen = listview.currentIndex().row()

    point = QPointF(listview.visualRect(listview.model().index(2, 0)).center())
    QApplication.sendEvent(listview.viewport(), QMouseEvent(
        QEvent.Type.MouseMove, point, listview.viewport().mapToGlobal(point),
        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))

    assert listview.currentIndex().row() == chosen, "the choice stays marked"
    assert "QAbstractItemView::item:hover" in generate_stylesheet(themed.current)
    combo.hidePopup()


def test_switching_to_an_installed_edition_does_not_move_the_selector(themed, qapp):
    """The badge stands in the button's place, at its width: otherwise the
    selector jumped sideways between an installed edition and another."""
    from src.ui.catalog_view import CatalogView
    view = CatalogView(on_install=lambda r, f: None,
                       installed_lookup=lambda k: {"netinst"} if k == "debian" else set())
    view.resize(900, 700)
    view.show()
    row = view.rows["debian"]

    def selector_right_edge():
        qapp.processEvents()
        return row.combo.geometry().right()

    row.combo.setCurrentIndex(row.combo.findData("netinst"))
    installed = selector_right_edge()
    assert row.btn.isHidden() and not row.badge.isHidden()
    row.combo.setCurrentIndex(0 if row.combo.currentIndex() else 1)
    assert not row.btn.isHidden() and row.btn.text() == "Download"
    assert selector_right_edge() == installed


def test_flavor_lists_are_as_wide_as_their_longest_edition(themed, qapp):
    """Regression: a 210px floor, and the arrow's room reserved twice, left
    short lists ("Full") padded out far past their longest entry."""
    from src.ui.catalog_view import CatalogView
    view = CatalogView(on_install=lambda r, f: None)
    view.resize(1200, 900)
    view.show()
    qapp.processEvents()
    for key in ("antix", "ubuntu", "bazzite"):
        combo = view.rows[key].combo
        widest = max(combo.fontMetrics().horizontalAdvance(combo.itemText(i))
                     for i in range(combo.count()))
        # Left padding, the arrow's area and the border; nothing more.
        assert widest < combo.width() <= widest + 60, key


def test_the_installed_badge_is_the_download_buttons_size(themed, qapp):
    from src.ui.catalog_view import CatalogView
    view = CatalogView(on_install=lambda r, f: None,
                       installed_lookup=lambda k: {"standard"} if k == "arch" else set())
    view.resize(1200, 900)
    view.show()
    qapp.processEvents()
    installed, other = view.rows["arch"], view.rows["alpine"]
    assert installed.badge.objectName() == "installedBadge"
    assert installed.badge.size() == other.btn.size()


def test_rows_follow_the_catalogs_name_for_their_edition(workspace, qapp, tmp_path):
    """Regression: a row kept the name it was downloaded under, so shortening
    "Netinst (Network Installer)" left drives with the long one - in the
    library and in the boot menu."""
    from src.ui.dashboard import DashboardView
    managed = tmp_path / "Managed_ISOs"
    managed.mkdir(exist_ok=True)
    (managed / "debian-13.1.0-amd64-netinst.iso").write_bytes(b"iso")
    (managed / "gparted-live-1.7.0-1-amd64.iso").write_bytes(b"iso")
    lib = workspace.library
    lib.inventory_mgr.add_or_update("debian", "netinst", "Debian Netinst (Network Installer)",
                                    "13.1.0", "debian-13.1.0-amd64-netinst.iso", url="https://x/d.iso")
    lib.inventory_mgr.add_or_update("gparted", "standard", "GParted Live Standard ISO", "1.7.0-1",
                                    "gparted-live-1.7.0-1-amd64.iso", url="https://x/g.iso")

    lib.refresh_installed_list()

    assert lib.cards["debian::netinst"].title.fullText() == "Debian Net Install"
    assert lib.cards["gparted::standard"].title.fullText() == "GParted Live", "one edition: no label"
    assert {"image": "/Managed_ISOs/debian-13.1.0-amd64-netinst.iso",
            "alias": "Debian Net Install 13.1.0"} in _ventoy_aliases(tmp_path)


@pytest.mark.parametrize("key,flavor,name", [
    ("debian", "netinst", "Debian Net Install"),
    ("ubuntu", "desktop", "Ubuntu Desktop"),          # not "Ubuntu Ubuntu Desktop"
    ("ubuntu", "kubuntu", "Kubuntu"),
    ("kali", "purple", "Kali Purple"),
    ("fedora_atomic", "sway-atomic", "Fedora Sway Atomic"),
    ("fedora_spins", "xfce", "Fedora Xfce"),
    ("gparted", "standard", "GParted Live"),          # one edition: no label
    ("hackeros", "lts", "HackerOS LTS Edition"),
])
def test_editions_are_named_without_repeating_themselves(key, flavor, name):
    from src.ui.dashboard import catalog_name
    assert catalog_name(registry().get_recipe(key), flavor) == name


def test_a_fresh_download_is_named_as_its_row_will_be(workspace, qapp):
    """Regression: the card read "Ubuntu (Ubuntu Desktop)"."""
    lib = workspace.library
    lib._on_catalog_install_request(registry().get_recipe("ubuntu"), "desktop")
    qapp.processEvents()
    assert lib.download_cards["ubuntu::desktop"].title.fullText() == "Ubuntu Desktop"


def test_the_window_opens_at_a_size_the_screen_can_hold(themed, qapp):
    """Regression: a fixed 1100x760 left "Not managed by VEIM" off the bottom,
    and was the same on a screen too small for it."""
    from PySide6.QtGui import QGuiApplication
    from src.ui.app import VEIMMainWindow
    window = VEIMMainWindow()
    area = QGuiApplication.primaryScreen().availableGeometry()
    expected_w = max(VEIMMainWindow.MINIMUM.width(),
                     min(VEIMMainWindow.PREFERRED.width(), int(area.width() * 0.9)))
    expected_h = max(VEIMMainWindow.MINIMUM.height(),
                     min(VEIMMainWindow.PREFERRED.height(), int(area.height() * 0.9)))
    assert (window.width(), window.height()) == (expected_w, expected_h)
    window.close()
