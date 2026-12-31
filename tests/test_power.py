"""Holding off idle sleep while transfers run."""
import ctypes
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.core import power


@pytest.fixture(autouse=True)
def nothing_held():
    power.keep_awake(False)
    yield
    power.keep_awake(False)


@pytest.fixture
def started(monkeypatch):
    """The helper programs started, instead of starting any."""
    commands = []

    def popen(command, **options):
        commands.append((command, options))
        return SimpleNamespace(pid=4321, wait=lambda timeout: 0, poll=lambda: 0)

    signalled = []
    monkeypatch.setattr(power.subprocess, "Popen", popen)
    monkeypatch.setattr(power.os, "killpg", lambda pid, sig: signalled.append(pid), raising=False)
    monkeypatch.setattr(power, "system_environment", lambda: {"PATH": "/system/bin", "MARK": "1"})
    return SimpleNamespace(commands=commands, signalled=signalled)


def test_it_is_held_once_and_released_once(monkeypatch):
    calls = []
    monkeypatch.setattr(power, "_hold", lambda: calls.append("hold") or (lambda: calls.append("release")))
    power.keep_awake(False)
    assert calls == []
    power.keep_awake(True)
    power.keep_awake(True)
    assert calls == ["hold"]
    power.keep_awake(False)
    power.keep_awake(False)
    assert calls == ["hold", "release"]
    power.keep_awake(True)
    assert calls == ["hold", "release", "hold"]


def test_a_count_of_transfers_holds_once(monkeypatch):
    held = []
    monkeypatch.setattr(power, "_hold", lambda: held.append(1) or held.pop)
    for count in (1, 2, 3):
        power.keep_awake(count)
    assert held == [1]
    power.keep_awake(0)
    assert held == []


def test_failures_stay_silent_and_are_not_repeated(monkeypatch):
    tries = []

    def fail():
        tries.append(1)
        raise OSError("no such service")

    monkeypatch.setattr(power, "_hold", fail)
    power.keep_awake(True)
    power.keep_awake(True)
    assert len(tries) == 1

    power.keep_awake(False)
    monkeypatch.setattr(power, "_hold", lambda: fail)
    power.keep_awake(True)
    power.keep_awake(False)     # releasing fails too


def test_macos_ties_the_hold_to_this_process(started, monkeypatch):
    monkeypatch.setattr(power.sys, "platform", "darwin")
    power.keep_awake(True)
    command, options = started.commands[0]
    # -i is idle system sleep; -d would keep the display on.
    assert command == ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]
    assert options["env"]["MARK"] == "1"
    assert options["start_new_session"]     # what killpg needs to find it
    power.keep_awake(False)
    assert started.signalled == [4321]


@pytest.mark.parametrize("desktop, installed, expected", [
    ("KDE", {"kde-inhibit", "systemd-inhibit"}, ["kde-inhibit", "--power"]),
    ("ubuntu:GNOME", {"gnome-session-inhibit", "systemd-inhibit"},
     ["gnome-session-inhibit", "--inhibit", "suspend"]),
    ("X-Cinnamon", {"gnome-session-inhibit", "systemd-inhibit"},
     ["gnome-session-inhibit", "--inhibit", "suspend"]),
    ("MATE", {"mate-session-inhibit", "systemd-inhibit"},
     ["mate-session-inhibit", "--inhibit", "suspend"]),
    ("X-Cinnamon", {"systemd-inhibit"}, ["systemd-inhibit", "--what=sleep"]),
    # Installed for another desktop: nothing would answer it here.
    ("XFCE", {"gnome-session-inhibit", "mate-session-inhibit", "kde-inhibit", "systemd-inhibit"},
     ["systemd-inhibit", "--what=sleep"]),
    ("KDE", {"systemd-inhibit"}, ["systemd-inhibit", "--what=sleep"]),
    ("", {"elogind-inhibit"}, ["elogind-inhibit", "--what=sleep"]),
    ("", set(), []),
])
def test_linux_uses_what_the_desktop_listens_to(monkeypatch, desktop, installed, expected):
    monkeypatch.setattr(power.shutil, "which",
                        lambda name, path: name if name in installed and path == "/system/bin" else None)
    command = power._linux_command({"PATH": "/system/bin", "XDG_CURRENT_DESKTOP": desktop})
    assert command[:len(expected)] == expected
    if expected:
        assert command[-1] == str(os.getpid())
        assert not any("idle" in part for part in command)   # the display's, not ours
    else:
        assert command == []


def test_nothing_is_started_where_no_helper_is_installed(started, monkeypatch):
    monkeypatch.setattr(power.sys, "platform", "linux")
    monkeypatch.setattr(power.shutil, "which", lambda name, path: None)
    power.keep_awake(True)
    power.keep_awake(False)
    assert started.commands == []


@pytest.mark.skipif(os.name != "posix", reason="runs a shell loop")
def test_the_watch_ends_with_the_process_it_watches():
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    watch = ["sh", "-c", power.WATCH_VEIM, "veim"]
    assert subprocess.run(watch + [str(ended.pid)], timeout=10).returncode == 0

    running = subprocess.Popen(watch + [str(os.getpid())], start_new_session=True)
    with pytest.raises(subprocess.TimeoutExpired):
        running.wait(timeout=0.5)
    power._stop(running)
    assert running.returncode is not None


@pytest.mark.parametrize("error", [ProcessLookupError, PermissionError])
def test_a_helper_that_has_ended_is_no_problem(monkeypatch, error):
    def gone(*_):
        raise error
    monkeypatch.setattr(power.os, "killpg", gone, raising=False)
    monkeypatch.setattr(power.signal, "SIGTERM", 15, raising=False)
    helper = MagicMock(pid=1)
    helper.poll.return_value = None
    power._stop(helper)
    helper.wait.assert_called_once()


def test_windows_holds_the_system_and_not_the_display(monkeypatch):
    kernel32 = MagicMock()
    kernel32.PowerCreateRequest.return_value = 77
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_, **__: kernel32, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 0, raising=False)
    release = power._hold_windows()
    system_required = 1     # PowerRequestSystemRequired; 0 is the display
    kernel32.PowerSetRequest.assert_called_once_with(77, system_required)
    kernel32.CloseHandle.assert_not_called()
    release()
    kernel32.PowerClearRequest.assert_called_once_with(77, system_required)
    kernel32.CloseHandle.assert_called_once_with(77)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows power requests")
def test_windows_accepts_the_request_and_its_release():
    release = power._hold_windows()     # raises when either call fails
    release()
