"""Keeping the computer awake while downloads run or ISOs are read back.

Only the system's own idle sleep is held back: the display still turns off, and
closing the lid or choosing Sleep is left to the user, except on some Linux
desktops (see _linux_command). Each platform's request is tied to this process,
so it ends with VEIM even when VEIM crashes.
"""
import os
import shutil
import signal
import subprocess
import sys
import threading
from typing import Callable, Dict, List, Optional

from src.core.browser import system_environment
from src.core.logger import log

REASON = "Working on the USB drive"

# Runs under the Linux inhibitors, which hold for as long as their command
# does. It ends within seconds of VEIM, however VEIM ended.
WATCH_VEIM = 'while kill -0 "$1" 2>/dev/null; do sleep 5; done'

_lock = threading.Lock()
_release: Optional[Callable[[], None]] = None


def keep_awake(on: bool) -> None:
    """Hold off idle sleep, or stop doing so. Repeated calls change nothing,
    and where it cannot be done nothing happens."""
    global _release
    on = bool(on)       # a count of transfers will do as well
    with _lock:
        if on == (_release is not None):
            return
        if on:
            try:
                _release = _hold()
            except Exception as e:
                log.debug(f"Cannot hold off sleep: {e}")
                # Counts as held: this is called as transfers come and go, and
                # what failed once would fail every time.
                _release = _nothing
        else:
            release, _release = _release, None
            try:
                release()
            except Exception as e:
                log.warning(f"Could not release the hold on sleep: {e}")


def _nothing() -> None:
    pass


def _hold() -> Callable[[], None]:
    """Start holding; returns what ends it."""
    if sys.platform == "win32":
        return _hold_windows()
    env = system_environment()
    if sys.platform == "darwin":
        command = ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]
    else:
        command = _linux_command(env)
    if not command:
        log.debug("Nothing on this system can hold off sleep")
        return _nothing
    process = subprocess.Popen(
        command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # A group of its own, so the helper and its command end together.
        start_new_session=True,
    )

    def release():
        _ask_to_end(process)        # here, or it might not be sent when VEIM ends
        threading.Thread(target=_stop, args=(process,), name="keep-awake", daemon=True).start()
    return release


def _ask_to_end(process) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass    # already gone; macOS says it in the second way until it is waited for


def _stop(process) -> None:
    if process.poll() is None:
        _ask_to_end(process)
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)


def _linux_command(env: Dict[str, str]) -> List[str]:
    """The desktop's own inhibitor where there is one, else logind's.

    KDE and the desktops with GNOME's session interface (Cinnamon and MATE have
    kept it) take "do not suspend by yourself" as a request of its own, and
    Cinnamon and MATE look at nothing else before they suspend.

    logind, for everything else, knows only a lock on all sleep. From systemd
    257 on that also refuses the user's own Suspend until the downloads end.
    Before, it does not stop a suspend the same user's desktop asks for, so
    there Xfce, set to suspend when idle, still does. Xfce has an inhibitor of
    its own, but that one keeps the display on. So does logind's "idle" lock on
    KDE, and GNOME does not look at it.
    """
    watch = ["sh", "-c", WATCH_VEIM, "veim", str(os.getpid())]
    logind = ["--what=sleep", "--who=VEIM", f"--why={REASON}", "--mode=block"]
    desktops = env.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    choices = []
    if "KDE" in desktops:
        choices.append(["kde-inhibit", "--power"])
    if {"GNOME", "X-CINNAMON", "MATE"} & set(desktops):
        # The same program twice: either one works on all three.
        for tool in ("gnome-session-inhibit", "mate-session-inhibit"):
            choices.append([tool, "--inhibit", "suspend",
                            "--app-id", "veim", "--reason", REASON])
    choices.append(["systemd-inhibit"] + logind)
    choices.append(["elogind-inhibit"] + logind)
    path = env.get("PATH") or os.defpath
    for command in choices:
        if shutil.which(command[0], path=path):
            return command + watch
    return []


def _hold_windows() -> Callable[[], None]:
    # A power request rather than SetThreadExecutionState: that one belongs to
    # the calling thread, and the release may well come from another.
    import ctypes
    from ctypes import wintypes as w

    class ReasonContext(ctypes.Structure):
        class Reason(ctypes.Union):
            class Detailed(ctypes.Structure):
                _fields_ = [("module", w.HMODULE), ("id", w.ULONG),
                            ("count", w.ULONG), ("strings", ctypes.c_void_p)]
            _fields_ = [("detailed", Detailed), ("text", w.LPWSTR)]
        _fields_ = [("version", w.ULONG), ("flags", w.DWORD), ("reason", Reason)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.PowerCreateRequest.argtypes = [ctypes.POINTER(ReasonContext)]
    kernel32.PowerCreateRequest.restype = w.HANDLE
    kernel32.PowerSetRequest.argtypes = [w.HANDLE, ctypes.c_int]
    kernel32.PowerClearRequest.argtypes = [w.HANDLE, ctypes.c_int]
    kernel32.CloseHandle.argtypes = [w.HANDLE]

    simple_string, system_required = 1, 1
    context = ReasonContext(version=0, flags=simple_string)
    context.reason.text = REASON
    request = kernel32.PowerCreateRequest(ctypes.byref(context))
    if request in (None, w.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel32.PowerSetRequest(request, system_required):
        error = ctypes.WinError(ctypes.get_last_error())
        kernel32.CloseHandle(request)
        raise error

    def release() -> None:
        cleared = kernel32.PowerClearRequest(request, system_required)
        error = ctypes.get_last_error()
        kernel32.CloseHandle(request)
        if not cleared:
            raise ctypes.WinError(error)

    return release
