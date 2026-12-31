"""What VEIM asks before it does something that cannot be taken back, and the
one report that needs a window of its own.

Every question has the harmless answer as its default, and as Escape's.
"""
from typing import List, Tuple

from PySide6.QtWidgets import QMessageBox, QWidget

from src.core.cautions import Caution
from src.core.inventory import InventoryItem, Tidied
from src.core.ventoy_config import ERASES_MARK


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


def ask_leave(parent: QWidget, downloads: int, copies: int, waiting: int, without_old: List[str],
              yes: str, from_scratch: int = 0) -> bool:
    """Whether to give up the drive with this many running, and `waiting` more in
    line. `without_old` are those whose old ISO is deleted already. Of the
    downloads `from_scratch` cannot be gone on with."""
    many = [f"{n} {what if n == 1 else plural}" for n, what, plural in
            ((downloads, "download", "downloads"), (copies, "copy", "copies")) if n]
    text = f"{' and '.join(many)} {'is' if downloads + copies == 1 else 'are'} running."
    if not copies:
        detail = ("It stops, and resumes from where it stopped when you start it again."
                  if downloads == 1 else
                  "They stop, and resume from where they stopped when you start them again.")
    else:
        detail = ("The download resumes from where it stopped when you start it again. "
                  if downloads == 1 else
                  "The downloads resume from where they stopped when you start them again. "
                  if downloads else "")
        detail += (f"What has been copied so far is discarded; the original"
                   f"{'s stay' if copies > 1 else ' stays'} where {'they are' if copies > 1 else 'it is'}.")
    if downloads and from_scratch == downloads:
        detail = detail.replace("resumes from where it stopped", "starts over").replace(
            "resume from where they stopped", "start over")
    elif from_scratch:
        detail += (f" {from_scratch} of them {'starts' if from_scratch == 1 else 'start'} over: "
                   "a compressed image cannot be resumed.")
    if waiting:
        detail += f" {waiting} more {'is' if waiting == 1 else 'are'} waiting and will not start."
    if without_old:
        it = "it is" if len(without_old) == 1 else "they are"
        detail += (f"\n\nThe old ISO of {' and of '.join(without_old)} was deleted to make room, "
                   f"so {it} not on the drive until the download is finished.")
    return ask(parent, "Downloads are running" if downloads else "Copying is not finished",
               text, detail, yes, "Keep Downloading" if downloads else "Keep Copying")


def ask_bittorrent(parent: QWidget, name: str) -> bool:
    return ask(parent, "BitTorrent", f"Download {name} by BitTorrent?",
               "The project shares this ISO by BitTorrent only. While it is being downloaded, "
               "others who share it can see your IP address, and VEIM passes parts of it on to "
               "them. That ends with the download. Some networks do not allow BitTorrent.\n\n"
               "VEIM asks this once.", "Download", icon=QMessageBox.Icon.Question)


def tell_caution(parent: QWidget, name: str, caution: Caution):
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Critical if caution.erases else QMessageBox.Icon.Warning)
    box.setWindowTitle("Automated installer" if caution.erases else "Before you start it")
    box.setText(name)
    box.setInformativeText(caution.text)
    box.exec()


def ask_erasing(parent: QWidget, cautions: List[Tuple[str, Caution]]) -> bool:
    """Whether to download these automated installers, given as (name, caution)."""
    one = len(cautions) == 1
    return ask(
        parent, "Automated installer" if one else "Automated installers",
        f"{cautions[0][0]} can erase a whole disk." if one
        else f"{len(cautions)} of these can erase a whole disk.",
        "\n\n".join(c.text if one else f"{name}: {c.text}" for name, c in cautions)
        + f"\n\nDownloading changes nothing on your disks; starting {'it' if one else 'one'} from "
          f"the drive can. In Ventoy's menu {'its name begins' if one else 'their names begin'} "
          f"with {ERASES_MARK}.",
        "Download", icon=QMessageBox.Icon.Critical)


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


def ask_replace_kept(parent: QWidget, item: InventoryItem, version: str) -> bool:
    """May `version` take the place of an ISO the user keeps as it is, or
    skipped just that version for?"""
    text = (f"{item.display_name} is kept at {item.version}. Replace it with {version}?"
            if item.held else
            f"You skipped {version} of {item.display_name}. Replace {item.version} with it?")
    return ask(
        parent, "Another version", text,
        f"The catalog has no other release. {item.filename} is deleted once the new one is on "
        "the drive" + (", and VEIM keeps that up to date like any other." if item.held else "."),
        f"Replace with {version}")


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
        "check it, update it or ask about it again.")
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
