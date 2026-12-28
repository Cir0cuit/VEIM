"""What the user has chosen: settings.json in the per-user folder.

    theme               name of a theme, or "System"
    window              the window's size and place, base64
    last_drive          "path" and "label" of the drive last opened
    without_ventoy      the same of the drive last opened knowing it has no Ventoy
    parallel_downloads  1 to 4
    check_on_open       look for updates as soon as a drive is opened
    sort                how the installed list is sorted
    catalog_arch        the processor the catalog shows editions for: x86_64 or arm64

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
        try:
            data = _load_to_change(path)
        except OSError as e:
            # There but locked or forbidden, not damaged: writing now would
            # replace every other setting with this one.
            log.warning(f"{name} was not saved: {e}")
            return
        if name in data and data[name] == value and type(data[name]) is type(value):
            return
        data[name] = value
        statefile.write(path, data)


def _load_to_change(path: str) -> dict:
    """The settings in `path`. A file that makes no sense is moved out of the
    way first: a comma too many in an edit by hand must not cost the rest."""
    try:
        return statefile.load(path)
    except FileNotFoundError:
        return {}
    except ValueError as e:
        os.replace(path, path + ".bad")
        log.warning(f"Could not make sense of {path} ({e}); it is now {path}.bad")
        return {}
