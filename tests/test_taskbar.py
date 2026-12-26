"""Progress on the Windows taskbar button."""
import ctypes
import sys
from types import SimpleNamespace

import pytest

from src.core import taskbar


@pytest.fixture
def applied(monkeypatch):
    """What would be sent to the shell for a window that has a handle."""
    calls = []
    monkeypatch.setattr(taskbar.sys, "platform", "win32")
    monkeypatch.setattr(taskbar, "_native_window", lambda window: window)
    monkeypatch.setattr(taskbar, "_apply", lambda *a: calls.append(a))
    return calls


@pytest.mark.parametrize("arguments, expected", [
    ((0.25,), (7, 2, 250)),
    ((0.5, "paused"), (7, 8, 500)),
    ((1.0, "error"), (7, 4, 1000)),
    ((1.7,), (7, 2, 1000)),
    ((-1,), (7, 2, 0)),
    ((None,), (7, 0)),
    ((None, "error"), (7, 0)),
    ((None, "busy"), (7, 1)),
    ((0.5, "busy"), (7, 1)),
])
def test_fraction_and_state_become_shell_calls(applied, arguments, expected):
    taskbar.set_progress(7, *arguments)
    assert applied == [expected]


def test_a_window_without_a_handle_is_left_alone(applied):
    taskbar.set_progress(0, 0.5)
    assert applied == []


def test_nothing_happens_off_windows(applied, monkeypatch):
    monkeypatch.setattr(taskbar.sys, "platform", "linux")
    taskbar.set_progress(7, 0.5)
    assert applied == []


@pytest.mark.parametrize("arguments", [(0.5, "unknown"), (float("nan"),), ("half",)])
def test_bad_values_are_not_an_error(applied, arguments):
    taskbar.set_progress(7, *arguments)
    assert applied == []


def test_shell_failures_stay_silent(applied, monkeypatch):
    def fail(*_):
        raise OSError("Explorer is restarting")
    monkeypatch.setattr(taskbar, "_apply", fail)
    taskbar.set_progress(7, 0.5)


def test_the_handle_is_only_taken_from_a_real_window(monkeypatch):
    from PySide6.QtGui import QGuiApplication
    top = SimpleNamespace(internalWinId=lambda: 99)
    widget = SimpleNamespace(window=lambda: top)
    monkeypatch.setattr(QGuiApplication, "platformName", staticmethod(lambda: "offscreen"))
    assert taskbar._native_window(widget) == 0
    monkeypatch.setattr(QGuiApplication, "platformName", staticmethod(lambda: "windows"))
    assert taskbar._native_window(widget) == 99
    top.internalWinId = lambda: 0       # not shown yet
    assert taskbar._native_window(widget) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows shell")
def test_the_shell_accepts_every_state():
    """Against the real interface and a window that is never shown."""
    from ctypes import wintypes as w
    user32, ole32 = ctypes.WinDLL("user32"), ctypes.WinDLL("ole32")
    user32.CreateWindowExW.restype = w.HWND
    user32.CreateWindowExW.argtypes = [
        w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
    user32.DestroyWindow.argtypes = [w.HWND]
    initialized = ole32.CoInitialize(None) >= 0
    window = user32.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, None, None, None, None)
    try:
        for state in taskbar.STATES.values():
            taskbar._apply(window, state, 500)      # raises when a call fails
        taskbar._apply(window, taskbar.NO_PROGRESS)
    finally:
        user32.DestroyWindow(window)
        if initialized:
            ole32.CoUninitialize()
