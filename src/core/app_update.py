"""Whether a newer VEIM has been released.

Checks the GitHub Releases API, not a branch: what people install comes from a
release, so that is what a version comparison has to be against.

Two entry points. check() is the automatic one, and it answers None whether
there is nothing new or GitHub never answered, because the prompt has nothing
to say in either case. check_now() is for someone who pressed a button, and it
distinguishes those two outcomes - telling a user with no connection that they
are up to date would be a lie.

Both ask every time they are called. VEIM is opened, used and closed rather
than left running, so a check is one request per start, and a cached answer
from the last run is precisely how a release published since then goes
unmentioned. What is stored is a fallback rather than a shortcut: it stands in
when GitHub cannot be reached, so a release already known about is still
offered on a train.

An answer of "no thanks" is remembered: skip_version() retires one release for
good and snooze() stops the asking for a week. Both are read by is_muted(),
which only the automatic check consults - somebody who presses the button is
asking, and gets an answer whatever they refused before.

A pre-release ("1.4.0-alpha.1") is offered only to those who run one already:
GitHub leaves it out of what it calls the latest release, which is all any other
VEIM asks for. A copy that is a pre-release itself asks for the whole list, and
is offered the next pre-release as well as the release it leads to.

A release comes with one file per system and kind of install, and the one for
this copy of VEIM is offered with it (Release.download_url). A copy that has
none - run from source, installed by pip - gets the release page.
"""
import os
import platform
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Optional

import requests

from src import __version__
from src.core import paths, statefile
from src.core.logger import log
from src.core.recipe_base import version_key

REPO = "Cir0cuit/VEIM"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
ALL_API = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"

# A release published by hand is there before its installers are, for as long
# as they take to build. One that still lacks them after a day is not going to
# get them, and is offered all the same.
BUILD_TIME = 24 * 3600

SNOOZE_DURATION = 7 * 24 * 3600
STATE_FILE = "update_check.json"

# What a check found.
UPDATE_AVAILABLE = "update"
UP_TO_DATE = "current"
UNREACHABLE = "unreachable"


@dataclass(frozen=True)
class Release:
    version: str
    url: str                    # the release page
    download_url: str = ""      # the file for this copy of VEIM, "" when unknown


@dataclass(frozen=True)
class CheckResult:
    """One check's outcome, including the case a bare Release cannot express:
    the answer never arrived. `release` is set only when what GitHub published
    is newer than the running build."""
    state: str
    latest: str = ""
    release: Optional[Release] = None
    error: str = ""

    @property
    def update_available(self) -> bool:
        return self.release is not None


def _read_state() -> dict:
    return statefile.read(paths.state_path(STATE_FILE))


def _write_state(state: dict) -> None:
    statefile.write(paths.state_path(STATE_FILE), state)


# --- which file is for this copy ---------------------------------------------

SETUP, PORTABLE, APPIMAGE, DISK_IMAGE = "setup", "portable", "appimage", "disk image"
SOURCE, PIP, OTHER = "source", "pip", "other"

# The machines release.yml builds an AppImage for, as uname names them.
APPIMAGE_MACHINES = ("x86_64", "aarch64")

# What to do with the file, or instead of downloading one.
STEPS = {
    SETUP: "Close VEIM, then run the downloaded installer.",
    PORTABLE: "Close VEIM, then replace the files in its folder with those in the zip.",
    APPIMAGE: "Close VEIM, make the downloaded AppImage executable and use it "
              "in place of the old one.",
    DISK_IMAGE: "Close VEIM, open the disk image and drag VEIM to Applications, "
                "replacing the old one.",
    SOURCE: "This copy runs from source: update it with git pull --recurse-submodules.",
    PIP: "This copy was installed with pip: update it with "
         f"pip install --upgrade git+https://github.com/{REPO}",
    OTHER: "Choose the file for your system on the release page.",
}


def install_kind() -> str:
    """How this copy of VEIM got here, which is how a newer one replaces it."""
    if not paths.is_frozen():
        return SOURCE if paths.is_checkout() else PIP
    if sys.platform == "win32":
        # Inno Setup leaves its uninstaller beside the program.
        folder = os.path.dirname(sys.executable)
        return SETUP if os.path.exists(os.path.join(folder, "unins000.exe")) else PORTABLE
    if sys.platform == "darwin":
        return DISK_IMAGE
    return APPIMAGE if os.environ.get("APPIMAGE") else OTHER


def _is_translated() -> bool:
    """An Intel build running on Apple Silicon, which tells it this is an Intel
    Mac. It should be replaced by the build made for the machine."""
    try:
        import ctypes
        flag, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        failed = ctypes.CDLL(None).sysctlbyname(
            b"sysctl.proc_translated", ctypes.byref(flag), ctypes.byref(size),
            None, ctypes.c_size_t(0))
        return failed == 0 and flag.value == 1
    except Exception:
        return False


def asset_name(version: str) -> str:
    """The file of release `version` for this copy, as release.yml names it;
    "" for a copy no file replaces."""
    kind = install_kind()
    if kind == SETUP:
        return f"VEIM-{version}-windows-setup.exe"
    if kind == PORTABLE:
        return f"VEIM-{version}-windows-portable.zip"
    if kind == APPIMAGE and platform.machine() in APPIMAGE_MACHINES:
        return f"VEIM-{version}-{platform.machine()}.AppImage"
    if kind == DISK_IMAGE:
        machine = "arm64" if _is_translated() else platform.machine()
        return f"VEIM-{version}-macos-{machine}.dmg"
    return ""


def next_step(release: Release) -> str:
    """One sentence on what to do about `release`, for this copy."""
    kind = install_kind()
    if not release.download_url and kind not in (SOURCE, PIP):
        kind = OTHER
    return STEPS[kind]


def _assets(payload: dict) -> Optional[Dict[str, str]]:
    """name -> address of each file attached; None when the answer lists none
    at all, which is not the same as an empty list."""
    listed = payload.get("assets")
    if not isinstance(listed, list):
        return None
    return {str(a.get("name", "")): str(a.get("browser_download_url", ""))
            for a in listed if isinstance(a, dict) and a.get("state", "uploaded") == "uploaded"}


def _download_url(assets: object, version: str) -> str:
    """The file for this copy among `assets`. Only ever one of this repository's
    releases: the address is opened in the user's browser as it is."""
    url = assets.get(asset_name(version), "") if isinstance(assets, dict) else ""
    return url if isinstance(url, str) and url.startswith(DOWNLOADS) else ""


def _still_building(payload: dict, assets: Optional[Dict[str, str]], version: str) -> bool:
    """Published, but without what this copy would be updated with."""
    if assets is None:
        return False
    wanted = asset_name(version)
    if (wanted in assets) if wanted else any(name.startswith("VEIM-") for name in assets):
        return False
    try:
        published = datetime.strptime(str(payload.get("published_at")), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return time.time() - published.replace(tzinfo=timezone.utc).timestamp() < BUILD_TIME


# --- the check ---------------------------------------------------------------

def _newer(candidate: str, installed: str) -> bool:
    # A tag that is no version ("nightly") is never newer.
    ours, theirs = _rank(installed), _rank(candidate)
    return bool(ours) and bool(theirs) and theirs > ours


def _rank(version: str) -> tuple:
    """1.3.0 < 1.4.0-alpha.1 < 1.4.0-alpha.2 < 1.4.0-rc.1 < 1.4.0. By numbers
    alone 1.4.0-alpha.1 would be above the 1.4.0 it leads to."""
    numbers, _, stage = str(version).partition("-")
    if not version_key(numbers):
        return ()
    return (version_key(numbers), not stage, re.sub(r"[^a-z]", "", stage.lower()), version_key(stage))


def is_prerelease(version: str) -> bool:
    return "-" in version


def _newest(releases: object) -> dict:
    """Of all releases, the one highest by version: a fix for an older line can
    have been published after it."""
    if not isinstance(releases, list):
        raise ValueError("the answer did not come from GitHub")
    listed = [r for r in releases if isinstance(r, dict) and not r.get("draft")
              and _rank(str(r.get("tag_name", "")).lstrip("vV"))]
    if not listed:
        raise ValueError("GitHub listed no release")
    return max(listed, key=lambda r: _rank(str(r["tag_name"]).lstrip("vV")))


def check_now(installed: str = __version__) -> CheckResult:
    """Ask GitHub what the latest release is and record the answer.

    A check somebody asked for, so it always goes to the network: answering a
    button press with yesterday's cached result would make the button look
    broken the one time it matters.
    """
    try:
        response = requests.get(
            ALL_API if is_prerelease(installed) else LATEST_API,
            headers={"Accept": "application/vnd.github+json",
                     "User-Agent": f"veim/{installed}"},
            timeout=10,
        )
        response.raise_for_status()
        payload = response.json()
        if is_prerelease(installed):
            payload = _newest(payload)
        if not isinstance(payload, dict):
            raise ValueError("the answer did not come from GitHub")
    except Exception as e:
        log.debug(f"Update check could not reach GitHub: {e}")
        return CheckResult(UNREACHABLE, error=str(e))

    tag = str(payload.get("tag_name", "")).lstrip("vV")
    url = str(payload.get("html_url") or RELEASES_PAGE)
    assets = _assets(payload)

    if _newer(tag, installed) and _still_building(payload, assets, tag):
        log.info(f"VEIM {tag} is published, but its installers are not there yet")
        return CheckResult(UP_TO_DATE, latest=installed)

    state = _read_state()
    state["pending"] = {"version": tag, "url": url, "assets": assets or {}}
    _write_state(state)

    if not _newer(tag, installed):
        return CheckResult(UP_TO_DATE, latest=tag)

    log.info(f"VEIM {tag} is available (running {installed})")
    return CheckResult(UPDATE_AVAILABLE, latest=tag,
                       release=Release(tag, url, _download_url(assets, tag)))


def _pending_release(state: dict, installed: str) -> Optional[Release]:
    """What the last check that did reach GitHub found, if it is still newer.

    Every field is read defensively: this file outlives the version that wrote
    it, and a missing key here would kill the checking thread.
    """
    pending = state.get("pending")
    if not isinstance(pending, dict) or not isinstance(pending.get("version"), str):
        return None
    version = pending["version"]
    if not _newer(version, installed):
        return None
    # The files are kept rather than the one chosen: the copy that asks may be
    # another than the one that recorded them.
    return Release(version, str(pending.get("url") or RELEASES_PAGE),
                   _download_url(pending.get("assets"), version))


def check(installed: str = __version__) -> Optional[Release]:
    """The published release when it is newer than this build, else None.

    Asks every time, which is once per start. Never raises: a check that could
    not reach GitHub falls back to what the last one found, and otherwise
    leaves the app working exactly as it was, which is the whole point of it
    being optional.
    """
    result = check_now(installed)
    if result.state == UNREACHABLE:
        return _pending_release(_read_state(), installed)
    return result.release


def skip_version(version: str) -> None:
    """Never raise this release again. A later one still gets through."""
    state = _read_state()
    state["skipped_version"] = version
    _write_state(state)
    log.info(f"VEIM {version} skipped; a newer release will still be offered")


def snooze(duration: float = SNOOZE_DURATION) -> None:
    """Stop asking for a while, whatever gets published in the meantime."""
    state = _read_state()
    state["snoozed_until"] = time.time() + duration
    _write_state(state)


def is_snoozed() -> bool:
    """Whether the asking is off for a while.

    Version-independent, unlike a skip, so the automatic check can consult it
    before the request rather than after: a week of quiet is also a week of not
    troubling GitHub.
    """
    until = _read_state().get("snoozed_until")
    return isinstance(until, (int, float)) and time.time() < until


def is_muted(version: str) -> bool:
    """Whether the user has already refused to hear about this release.

    Only the automatic check asks. A prompt that cannot be turned off is worse
    than no prompt, and a button that ignores the user is worse still - so
    check_now() never consults this.
    """
    skipped = _read_state().get("skipped_version", "")
    if skipped and isinstance(skipped, str) and not _newer(version, skipped):
        # This release, or one it has already overtaken, was refused.
        return True
    return is_snoozed()
