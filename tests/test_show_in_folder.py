"""Showing a file in the file manager. None is ever started here."""
import os
import subprocess
import sys

import pytest

from src.core import browser
from src.core.browser import show_in_folder     # before the suite puts its own there


@pytest.fixture
def started(monkeypatch):
    """What would have been started, as (command, environment)."""
    calls = []
    monkeypatch.setattr(browser.subprocess, "Popen",
                        lambda command, env=None, **kw: calls.append((command, env)))
    monkeypatch.setattr(browser, "system_environment", lambda: {"CLEAN": "1"})
    return calls


@pytest.fixture
def linux(monkeypatch, started):
    """A Linux desktop whose file manager answers with `linux.answers`."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(browser.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")

    class Desktop(list):
        answers = {}

    asked = Desktop()

    def run(command, env=None, timeout=None, **kw):
        assert timeout and env == {"CLEAN": "1"}
        asked.append(command)
        answer = asked.answers.get(command[0], 0)
        if isinstance(answer, Exception):
            raise answer
        return subprocess.CompletedProcess(command, answer)
    monkeypatch.setattr(browser.subprocess, "run", run)

    class AtOnce:
        def __init__(self, target, args, daemon):
            self.start = lambda: target(*args)
    monkeypatch.setattr(browser.threading, "Thread", AtOnce)
    return asked


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "Fedora KDE, 44.iso"
    path.write_bytes(b"x")
    return str(path)


def test_windows_selects_the_file(monkeypatch, started, image):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")

    assert show_in_folder(image)

    [(command, env)] = started
    # In quotes, or the comma in the name would end it.
    assert command.endswith(f'explorer.exe" /select,"{os.path.abspath(image)}"')
    assert env == {"CLEAN": "1"}


def test_macos_selects_the_file_and_opens_a_folder(monkeypatch, started, image, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")

    assert show_in_folder(image) and show_in_folder(str(tmp_path))

    assert [command for command, _env in started] == [
        ["open", "-R", image], ["open", str(tmp_path)]]


def test_a_linux_file_manager_is_asked_for_the_file(linux, started, image):
    assert show_in_folder(image)

    [command] = linux
    assert command[0] == "gdbus" and "org.freedesktop.FileManager1.ShowItems" in command
    assert "Fedora%20KDE%2C%2044.iso" in command[-2], "a comma would split the list"
    assert not started


def test_the_next_way_is_tried_when_one_is_missing(linux, started, image):
    linux.answers = {"gdbus": FileNotFoundError()}
    assert show_in_folder(image)
    assert [command[0] for command in linux] == ["gdbus", "dbus-send"] and not started


def test_without_such_a_file_manager_the_folder_opens(linux, started, image, tmp_path):
    linux.answers = {"gdbus": 1, "dbus-send": subprocess.TimeoutExpired("dbus-send", 5)}
    assert show_in_folder(image)
    assert started == [(["xdg-open", str(tmp_path)], {"CLEAN": "1"})]


def test_a_linux_without_a_desktop_says_so(monkeypatch, linux, image):
    monkeypatch.setattr(browser.shutil, "which", lambda name, path=None: None)
    assert not show_in_folder(image)


def test_of_a_file_that_is_gone_the_folder_is_shown(monkeypatch, started, image, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert show_in_folder(image + ".gone")
    assert started[0][0] == ["open", str(tmp_path)]

    assert not show_in_folder(str(tmp_path / "no" / "such.iso"))
    assert len(started) == 1


def test_a_file_manager_that_does_not_start_is_no_crash(monkeypatch, image):
    monkeypatch.setattr(sys, "platform", "win32")

    def refuse(*a, **kw):
        raise OSError("no such program")
    monkeypatch.setattr(browser.subprocess, "Popen", refuse)
    assert not show_in_folder(image)
