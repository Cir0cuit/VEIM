"""Small JSON files in the per-user folder: settings, and what was last learnt.

Read defensively, because each outlives the version that wrote it and may have
been edited by hand; written whole, so that a reader never sees half of one.
"""
import json
import os

from src.core.logger import log


def read(path: str) -> dict:
    """The object in `path`; {} when it is missing, damaged or not an object."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def write(path: str, data: dict) -> bool:
    """Swap `data` in as the whole content of `path`. False when that failed."""
    # Named for the process: two running VEIMs then never share one.
    staged = f"{path}.{os.getpid()}.tmp"
    try:
        with open(staged, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        os.replace(staged, path)
        return True
    except OSError as e:
        log.debug(f"Could not write {path}: {e}")
        try:
            os.remove(staged)
        except OSError:
            pass
        return False
