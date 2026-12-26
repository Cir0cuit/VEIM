"""A list of editions as a file: what is on a drive, to put on another one.

A stick that is lost or broken takes its inventory along. The file names the
editions, not the releases to fetch: the same ones are downloaded as they are
then. An inventory copied from a drive can be read in its place.
"""
import json
import os
from dataclasses import dataclass
from typing import Any, Iterable, List, Optional

from src.core.inventory import INVENTORY_FILENAME, InventoryItem
from src.core.ventoy_config import reason_of, write_whole

# Says what the file is. Raised only when a reader of the format before it
# would misread the new one.
FORMAT_KEY, FORMAT = "veim_list", 1

# Hundreds of times what a list takes: whatever is larger was picked by mistake.
MAX_BYTES = 8 * 1024 * 1024


class NotAList(ValueError):
    """The sentence says what is wrong with the file."""


@dataclass(frozen=True)
class Listed:
    """One edition in the file, and what it was when that was written."""
    key: str
    flavor_id: str
    name: str = ""
    version: str = ""
    size_bytes: int = 0         # 0 when unknown


def save(path: str, items: Iterable[InventoryItem]) -> str:
    """Write the editions of these ISOs to `path`. "" or why it did not work."""
    if os.path.basename(path).lower() == INVENTORY_FILENAME:
        # On a drive that is the file VEIM knows its ISOs by.
        return f"{INVENTORY_FILENAME} is the name of VEIM's own file. Choose another one."
    isos = [{"key": i.key, "flavor_id": i.flavor_id, "name": i.display_name,
             "version": i.version, "size_bytes": i.size_bytes} for i in items]
    try:
        write_whole(path, {FORMAT_KEY: FORMAT, "isos": isos})
    except OSError as e:
        return f"Could not write {os.path.basename(path)}: {reason_of(e)}."
    return ""


def read(path: str) -> List[Listed]:
    """The editions in a saved list or in a veim_inventory.json, each once.
    NotAList when it is neither, or cannot be read."""
    name = os.path.basename(path)
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise NotAList(f"{name} is far too large to be a list saved by VEIM.")
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except OSError as e:
        raise NotAList(f"Could not read {name}: {reason_of(e)}.") from e
    except (ValueError, RecursionError) as e:
        if isinstance(e, NotAList):
            raise
        raise NotAList(f"{name} is damaged, or not a list saved by VEIM.") from e
    if not isinstance(data, dict):
        raise NotAList(f"{name} is not a list saved by VEIM.")

    if FORMAT_KEY in data:
        if data[FORMAT_KEY] != FORMAT:
            raise NotAList(f"{name} was saved by a newer VEIM. Update this one to read it.")
        records = data.get("isos")
    else:
        # An inventory: records by key, and VEIM's own notes under "_" names.
        records = [r for k, r in data.items() if not k.startswith("_")]
    found = {}
    for record in records if isinstance(records, list) else []:
        listed = _listed(record)
        if listed is not None:
            found.setdefault((listed.key, listed.flavor_id), listed)
    if not found:
        raise NotAList(f"{name} names no distributions.")
    return list(found.values())


def _listed(record: Any) -> Optional[Listed]:
    if not isinstance(record, dict):
        return None

    def text(*names: str) -> str:
        return next((v for v in map(record.get, names) if isinstance(v, str) and v), "")
    key, size = text("key"), record.get("size_bytes")
    if not key:
        return None
    return Listed(key, text("flavor_id"), text("name", "display_name"), text("version"),
                  size if type(size) is int and size > 0 else 0)
