"""Small JSON files in the per-user folder: settings, and what was last learnt.

Read defensively, because each outlives the version that wrote it and may have
been edited by hand; written whole, so that a reader never sees half of one.
"""
import json
import os

from src.core.logger import log


def load(path: str) -> dict:
    """The object in `path`; {} when there is nothing in it.

    OSError when it cannot be read, ValueError when it holds something else.
    """
    # utf-8-sig: Notepad and PowerShell write UTF-8 with a BOM.
    with open(path, encoding="utf-8-sig") as handle:
        content = handle.read()
    if not content.strip():
        return {}
    try:
        data = json.loads(content)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not isinstance(data, dict):
        raise ValueError("the top level is not an object")
    return data


def read(path: str) -> dict:
    """The object in `path`; {} when it is missing, damaged or not an object."""
    try:
        return load(path)
    except (OSError, ValueError):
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
