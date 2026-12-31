"""Shared test fixtures."""
import os
import shutil
import sys
import tempfile
from types import SimpleNamespace

import pytest

from src.core import paths

# Qt needs an offscreen platform in headless CI.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Whoever runs the suite may use VEIM: their settings, theme and log are not
# the tests' to read or write. The theme is read as src.ui.theme is imported,
# which is while the tests are being collected and before any fixture runs.
_COLLECTION_HOME = tempfile.mkdtemp(prefix="veim_tests_")
paths.isolate(_COLLECTION_HOME)


def pytest_unconfigure(config):
    shutil.rmtree(_COLLECTION_HOME, ignore_errors=True)


@pytest.fixture(autouse=True)
def user_folder(tmp_path_factory, monkeypatch):
    """A home and per-user folder of each test's own, empty to begin with."""
    folder = str(tmp_path_factory.mktemp("user"))
    for name in paths.PER_USER_VARIABLES:
        monkeypatch.setenv(name, folder)
    return folder


@pytest.fixture(scope="session")
def qapp(qapp):
    """In the style main.py sets on every system. Their own differ in size."""
    qapp.setStyle("Fusion")
    return qapp


@pytest.fixture(autouse=True)
def no_window_of_another_test(monkeypatch):
    """Downloads wait for a window that stands still, as one does that another
    test has left behind."""
    from src.core import downloader
    monkeypatch.setattr(downloader._turns, "window_waits", lambda: False)


@pytest.fixture(autouse=True)
def two_downloads_at_once(monkeypatch):
    """Most of what can go wrong between downloads takes two of them."""
    try:
        from src.ui import download_queue
    except ImportError:
        return
    monkeypatch.setattr(download_queue, "PARALLEL_DEFAULT", 2)


@pytest.fixture(autouse=True)
def on_a_pc(monkeypatch):
    """The catalog opens with this computer's processor, and the suite runs on
    ARM64 as well."""
    try:
        from src.ui import editions
    except ImportError:
        return
    monkeypatch.setattr(editions, "platform", SimpleNamespace(machine=lambda: "x86_64"))


@pytest.fixture(autouse=True)
def no_real_drives(monkeypatch):
    """The drives of the computer the suite runs on are not looked for, and
    the partition table under a test's folder is not read: a test that needs
    an answer from either gives it."""
    from src.core import disk_layout
    monkeypatch.setattr(disk_layout, "inspect", lambda root, device: disk_layout.DiskFacts())
    monkeypatch.setattr(disk_layout, "disks_of", lambda root, device: frozenset())
    try:
        from src.core import drive
    except ImportError:         # PySide6 is missing, and with it every drive
        return
    monkeypatch.setattr(drive, "LINUX_MOUNT_ROOTS", ())
    for system in ("windows", "macos"):
        monkeypatch.setattr(drive.DriveDetector, f"_get_{system}_drives", staticmethod(lambda: []))


@pytest.fixture(autouse=True)
def quiet_drive(monkeypatch):
    """No drive is ejected, or asked whether it can be, and a listing of the
    test's own folder is waited for however busy the machine is."""
    try:
        from src.ui import drive_eject, image_listing
    except ImportError:
        return
    monkeypatch.setattr(drive_eject.Ejector, "look", lambda self: None)
    monkeypatch.setattr(drive_eject.Ejector, "start", lambda self, quiet=(): None)
    monkeypatch.setattr(image_listing, "WAIT_SECONDS", 30)


@pytest.fixture(autouse=True)
def online(monkeypatch):
    """Nobody is asked whether there is a connection."""
    try:
        from src.core import connection
    except ImportError:
        return
    monkeypatch.setattr(connection, "is_online", lambda: True)


@pytest.fixture(autouse=True)
def no_checksum_looked_up(monkeypatch):
    """Verifying an ISO nothing is known about asks no mirror."""
    try:
        from src.ui import verifier
    except ImportError:
        return
    monkeypatch.setattr(verifier, "look_up", lambda job: verifier.Verdict())


@pytest.fixture(autouse=True)
def folders_shown(monkeypatch):
    """No file manager opens. What one was asked to show is in the list."""
    from src.core import browser
    asked = []
    monkeypatch.setattr(browser, "show_in_folder", lambda path: asked.append(path) or True)
    return asked


@pytest.fixture(autouse=True)
def awake(monkeypatch):
    """The computer the suite runs on may go to sleep. What it was asked is
    in the list."""
    asked = []
    try:
        from src.ui import window_progress
    except ImportError:
        return asked
    monkeypatch.setattr(window_progress, "power", SimpleNamespace(keep_awake=asked.append))
    return asked


@pytest.fixture(autouse=True)
def nothing_reserved():
    """Space claimed for a transfer that a test never lets run stays claimed."""
    yield
    downloader = sys.modules.get("src.core.downloader")
    if downloader is not None:
        downloader._reservations.clear()


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    """Every update-check answer is written here; the next check reads it back."""
    from src.core import app_update
    path = tmp_path / "update_check.json"
    monkeypatch.setattr(app_update.paths, "state_path", lambda _name: str(path))
    return path


@pytest.fixture
def drive_root(tmp_path):
    """An empty throwaway directory standing in for a mounted Ventoy drive."""
    return str(tmp_path)


@pytest.fixture
def managed_dir(drive_root):
    """The Managed_ISOs directory inside the fake drive."""
    path = os.path.join(drive_root, "Managed_ISOs")
    os.makedirs(path, exist_ok=True)
    return path


@pytest.fixture
def make_iso(managed_dir):
    """Create a fake ISO of a given size and return its filename."""

    def _make(filename: str, size_bytes: int = 1024):
        full = os.path.join(managed_dir, filename)
        with open(full, "wb") as fh:
            fh.write(b"\0" * size_bytes)
        return filename

    return _make
