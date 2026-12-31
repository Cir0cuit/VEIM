"""Which versions are at work: what a report of a problem has to say."""
import platform
from typing import List, Tuple
from urllib.parse import urlencode

from src import __version__
from src.core import app_update, definitions
from src.core.definitions import DOWNLOADED

ISSUES_PAGE = f"https://github.com/{app_update.REPO}/issues"

KINDS = {
    app_update.SETUP: "installed", app_update.PORTABLE: "portable",
    app_update.APPIMAGE: "AppImage", app_update.DISK_IMAGE: "disk image",
    app_update.PIP: "pip", app_update.SOURCE: "source checkout",
}


def _definitions() -> str:
    used = definitions.loaded()
    if used is None:            # which would take a while, on the window's thread
        return "none loaded"
    return f"{used.version} ({'downloaded' if used.source == DOWNLOADED else 'came with VEIM'})"


def versions() -> List[Tuple[str, str]]:
    """(what, which version). Nothing about who or whose computer it is: this
    goes into public reports."""
    from PySide6.QtCore import QSysInfo, qVersion

    kind = KINDS.get(app_update.install_kind(), "")
    return [
        ("VEIM", f"{__version__} ({kind})" if kind else __version__),
        ("Catalog", _definitions()),
        ("Qt", qVersion()),
        ("Python", platform.python_version()),
        ("System", f"{QSysInfo.prettyProductName()}, "
                   f"{QSysInfo.kernelType()} {QSysInfo.kernelVersion()}, "
                   f"{QSysInfo.currentCpuArchitecture()}"),
    ]


def as_text() -> str:
    return "\n".join(f"{what}: {version}" for what, version in versions())


def report_url() -> str:
    """The page for a new issue, with the versions filled in and nothing else."""
    body = ("What did you do, what happened, and what did you expect?\n\n\n\n"
            f"---\n{as_text()}\n")
    return f"{ISSUES_PAGE}/new?{urlencode({'body': body})}"
