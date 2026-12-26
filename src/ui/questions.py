"""What VEIM asks before it does something that cannot be taken back, and the
one report that needs a window of its own.

Every question has the harmless answer as its default, and as Escape's.
"""
from typing import List, Tuple

from PySide6.QtWidgets import QMessageBox, QWidget

from src.core.inventory import Tidied


def ask(parent: QWidget, title: str, text: str, detail: str, yes: str, no: str = "",
        icon: QMessageBox.Icon = QMessageBox.Icon.Warning) -> bool:
    """Whether `yes` was pressed. The other button is Cancel unless `no` names it."""
    box = QMessageBox(parent)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(text)
    box.setInformativeText(detail)
    agree = box.addButton(yes, QMessageBox.ButtonRole.DestructiveRole)
    if no:
        keep = box.addButton(no, QMessageBox.ButtonRole.RejectRole)
    else:
        keep = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(keep)
    box.setEscapeButton(keep)
    box.exec()
    return box.clickedButton() is agree


def in_full(lines: List[str], shown: int = 12) -> str:
    """One line each, with no more of them than a message box has room for."""
    more = len(lines) - shown
    return "\n".join(lines[:shown]) + (f"\n…and {more} more." if more > 0 else "")


def ask_reclaim_all(parent: QWidget, updates: List[Tuple[str, str]]) -> bool:
    """May these old ISOs go before their updates are downloaded? `updates`
    holds what each is called, and the file with its size."""
    return ask(
        parent, "Low space on drive",
        f"{len(updates)} updates fit only once the ISO they replace is deleted.",
        in_full([f"{name}: {old}" for name, old in updates])
        + "\n\nThey are downloaded one at a time, and each old ISO is deleted just before "
          "its update. If a download then fails or is cancelled, neither the old ISO nor "
          "the new one is on the drive.",
        "Delete Old ISOs and Download")


def ask_removal(parent: QWidget, name: str, filename: str) -> str:
    """"delete", "release" or "" - what Remove should do with an ISO.

    Deleting used to be the only way off the list, which is no way out for
    an ISO that should stay on the drive but not be managed: a customised
    image under an official name, or one adopted by mistake.
    """
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle("Remove from VEIM")
    box.setText(f"Remove {name}?")
    box.setInformativeText(
        f"{filename}\n\n"
        "Delete it from the drive, or keep the file and only stop managing it. "
        "A kept file moves to the drive root and still boots; VEIM will not "
        "check, update or offer it again.")
    delete = box.addButton("Delete File", QMessageBox.ButtonRole.DestructiveRole)
    release = box.addButton("Keep File, Stop Managing", QMessageBox.ButtonRole.AcceptRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    clicked = box.clickedButton()
    return "delete" if clicked is delete else "release" if clicked is release else ""


def report_tidy(parent: QWidget, done: List[Tidied]):
    """Say what sorting out Managed_ISOs did, and why."""
    adopted = [d for d in done if d.outcome == "adopted"]
    moved = [d for d in done if d.outcome == "moved"]
    stayed = [d for d in done if d.outcome == "stayed"]
    deleted = [d for d in done if d.outcome == "deleted"]
    lines = [f"Adopted {d.name} as {d.detail}." for d in adopted]
    lines += [f"Moved {d.name} to {d.detail}: {d.reason}." for d in moved]
    lines += [f"Could not move {d.name} ({d.reason}): {d.detail}." for d in stayed]
    lines += [f"Deleted {d.name}, which {d.detail} had replaced." for d in deleted]
    bits = []
    if adopted:
        bits.append(f"{len(adopted)} adopted")
    if moved:
        bits.append(f"{len(moved)} moved to the drive root")
    if stayed:
        bits.append(f"{len(stayed)} could not be moved")
    if deleted:
        bits.append(f"{len(deleted)} left over from an update deleted")

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if stayed else QMessageBox.Icon.Information)
    box.setWindowTitle("Managed_ISOs sorted out")
    box.setText(f"Managed_ISOs had files VEIM did not manage: {', '.join(bits)}.")
    shown = 12
    box.setInformativeText(
        "Managed_ISOs holds only what VEIM keeps up to date. Ventoy boots "
        "everything else from wherever it is on the drive.\n\n"
        + "\n".join(lines[:shown])
        + (f"\n…and {len(lines) - shown} more, under Show Details."
           if len(lines) > shown else ""))
    if len(lines) > shown:
        box.setDetailedText("\n".join(lines))
    box.exec()
