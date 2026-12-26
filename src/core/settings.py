"""What the user has chosen: settings.json in the per-user folder.

    theme               name of a theme, or "System"
    window              the window's size and place, base64
    last_drive          path of the drive last opened
    parallel_downloads  1 to 4
    check_on_open       look for updates as soon as a drive is opened
    sort                how the installed list is sorted

Every access goes to the file. They are few, and two running VEIMs then see
each other's choices instead of undoing them.
"""
import os
import threading
from typing import Any

from src.core import paths, statefile
from src.core.logger import log

FILE = "settings.json"

_lock = threading.Lock()


def get(name: str, default: Any = None) -> Any:
    """The setting, or `default` when it is missing or of another type than it."""
    value = statefile.read(paths.state_path(FILE)).get(name)
    if value is None or (default is not None and type(value) is not type(default)):
        return default
    return value


def set(name: str, value: Any) -> None:  # noqa: A001 - read as settings.set()
    with _lock:
        path = paths.state_path(FILE)
        data = statefile.read(path)
        if not data and _unreadable(path):
            # There but locked or forbidden, not damaged: writing now would
            # replace every other setting with this one.
            log.warning(f"Could not read {path}; {name} was not saved")
            return
        if name in data and data[name] == value and type(data[name]) is type(value):
            return
        data[name] = value
        statefile.write(path, data)


def _unreadable(path: str) -> bool:
    try:
        with open(path, "rb"):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True
