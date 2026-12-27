"""The line under the library's heading: what is on the drive, in one place
instead of by scrolling the list."""
import time
from typing import Iterable, List

from src.ui.distro_card import DistroCard


OFFLINE = "No internet connection"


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


def _idle(cards: Iterable[DistroCard]) -> List[DistroCard]:
    """An update already on its way is being taken, not waiting to be."""
    return [c for c in cards
            if not (c.retired or c.is_checking or c.is_downloading or c.is_paused)]


def _updates_text(updates: int) -> str:
    return f"{_n(updates, 'update')} available" if updates else ""


def checks_found(cards: Iterable[DistroCard], updates: int, offline: bool = False) -> str:
    """What the last checks came to, "" while one is asked again. `updates` is
    how many Update All would fetch."""
    cards = [c for c in cards if not c.retired]
    if any(c.is_checking for c in cards):
        return ""
    failed = 0 if offline else sum(1 for c in _idle(cards) if c.check_failed)
    if updates or failed:
        return "  ·  ".join(t for t in (
            _updates_text(updates), f"{failed} could not be checked" if failed else "") if t)
    if cards and all(c.is_up_to_date for c in cards):
        return "all up to date"
    if cards and all(c.is_up_to_date or c.passed_over for c in cards):
        return "nothing to update"              # but for those kept or skipped
    return ""


def summary(cards: Iterable[DistroCard], count: int, updates: int, asked: int = 0,
            pending: int = 0, offline: bool = False) -> str:
    """`count` rows; `pending` of the `asked` checks have no answer yet."""
    cards = list(cards)
    if pending:
        return ", ".join(
            t for t in (f"Checked {asked - pending} of {asked}", _updates_text(updates)) if t)
    # How much they take is on the drive map.
    bits = [OFFLINE if offline else "", _n(count, "distribution"),
            checks_found(cards, updates, offline)]
    # The oldest of them: the others are at least as good.
    times = [c.checked_at for c in _idle(cards) if c.checked_at]
    age = ago(time.time() - min(times)) if times else ""
    if age:
        bits.append(f"checked {age}")
    return "  ·  ".join(b for b in bits if b)
