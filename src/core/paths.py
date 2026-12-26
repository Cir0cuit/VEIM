"""Where VEIM reads its own files from, and where it is allowed to write.

An installed build runs from a read-only bundle inside Program Files, /usr or
an .app, so anything written at runtime -- the logo cache, the log -- has to go
to a per-user directory instead, and so it does for a copy pip installed, which
has no folder of its own. Running from a checkout keeps both in the working
tree, where .gitignore already covers them.
"""
import os
import sys

APP_NAME = "VEIM"

# What decides where the per-user directory and the home folder are, on any of
# the three systems.
PER_USER_VARIABLES = ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE")


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> str:
    """The directory `src/` sits in."""
    if is_frozen():
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def is_checkout() -> bool:
    """Running from VEIM's own source tree, rather than from an installed copy.

    Told by pyproject.toml, which a downloaded source archive has too and
    site-packages has not.
    """
    return not is_frozen() and os.path.isfile(os.path.join(resource_dir(), "pyproject.toml"))


def user_data_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, APP_NAME)


def isolate(folder: str) -> None:
    """Keep everything per-user in `folder` for the rest of this process.

    For the scripts and the self-test, which switch themes and answer prompts:
    what they choose is not the choice of whoever runs them. Call it before
    importing anything from src.ui, which reads the theme as it loads.
    """
    if sys.platform.startswith("linux"):
        # Where X looks for the right to open a window when nothing says so.
        os.environ.setdefault("XAUTHORITY", os.path.expanduser("~/.Xauthority"))
    for name in PER_USER_VARIABLES:
        os.environ[name] = folder


def _created(directory: str) -> str:
    """`directory`, made if it can be. Where it cannot, whoever writes there
    has to cope anyway, and a full or read-only home must not stop a start."""
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError:
        pass
    return directory


def icon_cache_dir() -> str:
    if is_checkout():
        return os.path.join(resource_dir(), "src", "assets", "icons")
    return _created(os.path.join(user_data_dir(), "icons"))


def log_path() -> str:
    directory = resource_dir() if is_checkout() else _created(user_data_dir())
    return os.path.join(directory, "veim.log")


def state_path(filename: str) -> str:
    return os.path.join(_created(user_data_dir()), filename)
