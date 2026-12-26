"""What the update checks last found, per edition, in the per-user folder.

Not on the drive: which release is current has nothing to do with a drive, and
the same answer serves every one that holds the edition.

    {"debian::netinst": {"version": "13.4.0", "at": 1790000000}, ...}
"""
import time
from typing import Dict, Iterable, NamedTuple, Tuple

from src.core import paths, statefile

FILE = "last_checks.json"
KEEP_SECONDS = 60 * 24 * 3600
# A clock that was put right since is no reason to forget.
AHEAD_SECONDS = 24 * 3600

Edition = Tuple[str, str]       # distro key, flavor id


class Found(NamedTuple):
    version: str
    at: float                   # seconds since the epoch


def _read(now: float) -> Dict[str, dict]:
    kept = {}
    for name, entry in statefile.read(paths.state_path(FILE)).items():
        if (isinstance(entry, dict) and isinstance(entry.get("version"), str)
                and entry["version"] and type(entry.get("at")) in (int, float)
                and -AHEAD_SECONDS < now - entry["at"] < KEEP_SECONDS):
            kept[name] = {"version": entry["version"], "at": entry["at"]}
    return kept


def recall() -> Dict[Edition, Found]:
    """Everything that is not too old to be of use."""
    found = {}
    for name, entry in _read(time.time()).items():
        key, separator, flavor_id = name.partition("::")
        if separator:
            found[(key, flavor_id)] = Found(entry["version"], entry["at"])
    return found


def remember(answers: Iterable[Tuple[Edition, Found]]) -> None:
    """Add these to what is there, which another VEIM may have added to since."""
    data = _read(time.time())
    for (key, flavor_id), found in answers:
        data[f"{key}::{flavor_id}"] = {"version": found.version, "at": int(found.at)}
    statefile.write(paths.state_path(FILE), data)
