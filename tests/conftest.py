"""Shared test fixtures."""
import os
import shutil
import tempfile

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
