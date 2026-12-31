"""The Options menu, and the versions it can tell."""
import getpass
import os
import platform
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QGuiApplication

from src import __version__
from src.core import about, browser, definitions, settings
from src.ui import options_menu
from src.ui.about_dialog import AboutDialog
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, DEBIAN, asked, installed, open_workspace, press_update, told)


@pytest.fixture
def options(installed):
    return installed.sidebar.options


def choose(menu, text):
    [action] = [a for a in menu.actions() if a.text() == text]
    action.trigger()
    return action


def test_checking_when_a_drive_opens_can_be_switched_on(options):
    assert choose(options.menu(), "Check for Updates When a Drive Opens").isChecked()
    assert settings.get("check_on_open") is True
    choose(options.menu(), "Check for Updates When a Drive Opens")
    assert settings.get("check_on_open") is False


def test_one_more_at_once_starts_the_next_in_line(installed, options):
    lib = installed.library
    settings.set("parallel_downloads", 1)
    press_update(installed, ARCH)
    press_update(installed, DEBIAN, latest="13.2.0")
    assert lib.queue.running == 1

    # Not by way of the menu: QAction.menu() of PySide6 6.6 deletes it.
    assert [a.text() for a in options.act_parallel] == ["1", "2", "3", "4"]
    options.act_parallel[2].trigger()
    assert settings.get("parallel_downloads") == 3 and lib.queue.running == 2


def test_the_menu_shows_what_is_set_by_the_time_it_opens(options):
    settings.set("parallel_downloads", 4)
    settings.set("check_on_open", True)
    options.menu().aboutToShow.emit()
    assert [a.isChecked() for a in options.act_parallel] == [False, False, False, True]
    assert options.act_check.isChecked()


def test_open_log_folder_shows_the_log(options, folders_shown, monkeypatch, tmp_path):
    log = str(tmp_path / "veim.log")
    monkeypatch.setattr(options_menu.logger, "log_file", lambda: log)
    choose(options.menu(), "Open Log Folder")
    assert folders_shown == [log]


def test_a_report_names_versions_and_nobody(options, monkeypatch):
    opened = []
    monkeypatch.setattr(browser, "open_url", lambda url: opened.append(url) or True)
    choose(options.menu(), "Report a Problem")

    [url] = opened
    assert url.startswith("https://github.com/Cir0cuit/VEIM/issues/new?")
    [body] = parse_qs(urlsplit(url).query)["body"]
    assert f"VEIM: {__version__}" in body and definitions.get().version in body
    for private in (os.path.expanduser("~"), getpass.getuser(), platform.node()):
        assert private.lower() not in body.lower()


def test_about_copies_what_it_shows(qapp):
    dialog = AboutDialog()
    dialog.btn_copy.click()
    text = QGuiApplication.clipboard().text()
    assert [line.split(":")[0] for line in text.splitlines()] == [
        "VEIM", "Catalog", "Qt", "Python", "System"]
    assert dialog.btn_copy.text() == "Copied" and dialog.btn_close.isDefault()
    dialog.deleteLater()


def test_without_definitions_the_versions_can_still_be_told(monkeypatch):
    def none():
        raise RuntimeError("could not be loaded")
    monkeypatch.setattr(about.definitions, "loaded", lambda: None)
    monkeypatch.setattr(about.definitions, "get", none)     # which could take seconds
    assert dict(about.versions())["Catalog"] == "none loaded"
