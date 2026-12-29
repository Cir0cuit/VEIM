"""Progress on VEIM's Windows taskbar button.

Qt 6 has no call for it, so this talks to the shell's ITaskbarList3 directly.
Everywhere else, and whenever anything fails, it does nothing: the same figures
are in the window.
"""
import sys
from typing import Optional

from src.core.logger import log

# TBPFLAG values.
NO_PROGRESS = 0
STATES = {"busy": 1, "normal": 2, "error": 4, "paused": 8}

STEPS = 1000

# Places in ITaskbarList3's method table, counted from IUnknown's first.
RELEASE, HR_INIT, SET_PROGRESS_VALUE, SET_PROGRESS_STATE = 2, 3, 9, 10


def set_progress(window, fraction: Optional[float], state: str = "normal") -> None:
    """Show `fraction` (0..1) on the taskbar button of `window`; None takes the
    progress away. "busy" shows activity without an amount and needs no
    fraction. Only for the GUI thread, like any other call on a window."""
    if sys.platform != "win32":
        return
    try:
        hwnd = _native_window(window)
        if not hwnd:
            return
        if state == "busy":
            _apply(hwnd, STATES["busy"])
        elif fraction is None:
            _apply(hwnd, NO_PROGRESS)
        else:
            _apply(hwnd, STATES[state], round(min(max(fraction, 0.0), 1.0) * STEPS))
    except Exception as e:
        log.debug(f"No taskbar progress: {e}")


def _native_window(window) -> int:
    """The window's handle, or 0 while it has none. Asking winId() instead
    would create one, and under the offscreen platform it is only a number."""
    from PySide6.QtGui import QGuiApplication
    if QGuiApplication.platformName() != "windows":
        return 0
    return int(window.window().internalWinId() or 0)


def _apply(hwnd: int, state: int, steps: Optional[int] = None) -> None:
    """Made anew for every call: that costs well under a millisecond, and an
    object kept from before Explorer restarted would go on failing."""
    import ctypes
    from ctypes import wintypes as w

    ole32 = ctypes.OleDLL("ole32")     # raises on a failed HRESULT
    class_id, interface_id = (ctypes.c_byte * 16)(), (ctypes.c_byte * 16)()
    ole32.CLSIDFromString(w.LPCWSTR("{56FDF344-FD6D-11d0-958A-006097C9A090}"),
                          ctypes.byref(class_id))
    ole32.CLSIDFromString(w.LPCWSTR("{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF}"),
                          ctypes.byref(interface_id))
    taskbar = ctypes.c_void_p()
    in_process = 1
    ole32.CoCreateInstance(ctypes.byref(class_id), None, in_process,
                           ctypes.byref(interface_id), ctypes.byref(taskbar))
    table = ctypes.cast(taskbar, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents

    def call(slot, result, *arguments):
        types = [kind for kind, _ in arguments]
        method = ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *types)(table[slot])
        return method(taskbar, *[value for _, value in arguments])

    try:
        call(HR_INIT, ctypes.HRESULT)
        # The amount first: setting it would turn "busy" or nothing into "normal".
        if steps is not None:
            call(SET_PROGRESS_VALUE, ctypes.HRESULT, (w.HWND, hwnd),
                 (ctypes.c_ulonglong, steps), (ctypes.c_ulonglong, STEPS))
        call(SET_PROGRESS_STATE, ctypes.HRESULT, (w.HWND, hwnd), (ctypes.c_int, state))
    finally:
        call(RELEASE, w.ULONG)
