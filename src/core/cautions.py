"""Images that can cost a disk: what the definitions have to say about one."""
from dataclasses import dataclass
from typing import Optional

from src.core import definitions


@dataclass(frozen=True)
class Caution:
    text: str
    # An automated installer: one confirmation or less, and a disk is gone.
    erases: bool = False


def caution_for(key: str, flavor_id: str) -> Optional[Caution]:
    """The caution about one edition, None when there is none. Definitions from
    before there were any have no answer."""
    ask = getattr(definitions.registry(), "warning", None)
    found = ask(key, flavor_id) if ask else None
    # A level this VEIM does not know is shown, and stops nobody.
    return Caution(found[1], erases=found[0] == "erases") if found else None
