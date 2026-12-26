"""The line under the library's heading: what is on the drive, in one place
instead of by scrolling the list."""
import time
from typing import Iterable, List

from src.ui.distro_card import DistroCard


def _n(count: int, what: str, many: str = "") -> str:
    return f"{count} {what if count == 1 else many or what + 's'}"


def ago(seconds: float) -> str:
    """"2 hours ago", "" for what has only just happened."""
    for size, what in ((24 * 3600, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            return f"{_n(int(seconds // size), what)} ago"
    return ""


def landed(downloads: int, copies: int, failed: int) -> str:
    """What a round of them has brought, said once all of it is on the drive."""
    if not downloads:
        text = f"{_n(copies, 'file')} copied to the drive"
    else:
        what = [_n(downloads, "download")] + ([_n(copies, "copy", "copies")] if copies else [])
        text = f"{' and '.join(what)} finished and written to the drive"
    return f"{text}  ·  {failed} failed" if failed else text


def summary(cards: Iterable[DistroCard], count: int, asked: int = 0, pending: int = 0,
            offline: bool = False) -> str:
    """`count` rows; `pending` of the `asked` checks have no answer yet."""
    cards = [c for c in cards if not c.retired]
    # An update already on its way is being taken, not waiting to be.
    idle = [c for c in cards if not (c.is_checking or c.is_downloading or c.is_paused)]
    updates = sum(1 for c in idle if c.wants_update)
    updates_text = f"{_n(updates, 'update')} available" if updates else ""
    if pending:
        return ", ".join(t for t in (f"Checked {asked - pending} of {asked}", updates_text) if t)

    # How much they take is on the drive map.
    bits: List[str] = ["No internet connection"] if offline else []
    bits.append(_n(count, "distribution"))
    failed = 0 if offline else sum(1 for c in idle if c.check_failed)
    if any(c.is_checking for c in cards):
        pass        # an answer being re-asked is not one to summarise yet
    elif updates or failed:
        bits.append(updates_text)
        if failed:
            bits.append(f"{failed} could not be checked")
    elif cards and all(c.is_up_to_date for c in cards):
        bits.append("all up to date")
    elif cards and all(c.is_up_to_date or c.passed_over for c in cards):
        bits.append("nothing to update")        # but for those kept or skipped
    # The oldest of them: the others are at least as good.
    times = [c.checked_at for c in idle if c.checked_at]
    age = ago(time.time() - min(times)) if times else ""
    if age:
        bits.append(f"checked {age}")
    return "  ·  ".join(b for b in bits if b)
