"""The words for how sure VEIM is that an image is what it should be."""
import time
from typing import Mapping

from src.core.inventory import InventoryItem

INTACT = "Intact"
# Compared only with what VEIM itself read the first time.
UNCHANGED = "Unchanged since it was first read"
# The project publishes none, or not where VEIM looks, or it could not be had.
NONE_KNOWN = "No checksum to compare it with; recorded for next time"
NOTHING_TO_COMPARE = "No checksum to compare it with"

DAMAGED_TEXT = "Its data on the drive is not intact"
DAMAGED_HINT = ("VEIM read it back from the drive, and it is not what it should be, so it may "
                "not boot.")
DOWNLOAD_AGAIN = "Download it again. If that one is damaged as well, the drive itself may be failing."
NOT_AGAIN = "The catalog no longer has it, so VEIM cannot download it again."
RETIRED_HINT = "VEIM no longer has this edition in its catalog, so it cannot look for updates."


def _day(written: str) -> str:
    """"2026-12-26 21:04:11", as the inventory has it, as "26 December 2026"."""
    try:
        day = time.strptime(written[:10], "%Y-%m-%d")
    except ValueError:
        return ""
    return f"{day.tm_mday} {time.strftime('%B %Y', day)}"


def dated(note: str, item: InventoryItem) -> str:
    """`note` as the row says it now: a window can stay open for days."""
    if note != INTACT or not item.verified_at:
        return note
    if item.verified_at.startswith(time.strftime("%Y-%m-%d")):
        return f"{note}, verified today"
    return f"{note}, verified on {_day(item.verified_at)}"


def how_verified(item: InventoryItem) -> str:
    """What is known about its contents, "" when that is nothing."""
    if item.damaged:
        return ""
    day = _day(item.verified_at) if item.verified_at else ""
    if day and item.sha256 and not item.digest_is_own:
        return f"Read back from the drive on {day}: intact."
    if day:
        return (f"Read back from the drive on {day}. VEIM has no published checksum for it, so "
                "it can only tell whether it has changed since.")
    if item.sha256 and item.url:
        return "Verified with the project's checksum when it was downloaded."
    if item.url:
        return "VEIM had no checksum for it, so its download was not verified."
    return ""


def of_many(verdicts: Mapping[str, int]) -> str:
    """"12 ISOs verified, all intact", or how many are not."""
    count = sum(verdicts.values())
    isos = f"{count} ISO{'s' if count != 1 else ''}"
    if verdicts.get("intact") == count:
        return f"{isos} verified, all intact"
    said = (("damaged", "damaged"), ("intact", "intact"), ("unchanged", "unchanged"),
            ("unknown", "without a checksum to compare with"), ("problem", "could not be read"))
    return "  ·  ".join([f"{isos} read back", *(f"{verdicts[key]} {words}" for key, words in said
                                 if verdicts.get(key))])
