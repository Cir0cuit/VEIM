"""Row for an ISO already installed on the drive.

Was a ~110px card with bare-text actions; now a compact row whose buttons match
the rest of the app.
"""
import time
from typing import Callable, Optional

from PySide6.QtWidgets import QProgressBar

from src.core.inventory import InventoryItem
from src.core.downloader import DownloadTask
from src.core.recipe_base import is_older
from src.ui.components import Row, Pill, make_button, restyle, show_progress


def human_size(size_bytes: int) -> str:
    if size_bytes <= 0:
        return "unknown size"
    gb = size_bytes / (1024 ** 3)
    if gb >= 1:
        return f"{gb:.2f} GB"
    return f"{size_bytes / (1024 ** 2):.0f} MB"


class DistroCard(Row):
    """One installed ISO. It is also where that ISO's update is watched.

    A new version used to download in a separate row at the top of the page
    while this one sat unchanged, still offering "Update". The row now carries
    the transfer itself: progress under the title, Cancel where the other
    buttons were.
    """

    # Answers a check can give that are not a version number.
    CHECK_FAILURES = {
        "Failed": "Check failed",
        "Unknown": "Check failed",
        # The recipe refused to serve a stale build - say so plainly.
        "Unavailable": "No current release",
    }

    def __init__(self, item: InventoryItem,
                 on_check_update: Callable[[InventoryItem, "DistroCard"], None],
                 on_download: Callable[[InventoryItem, "DistroCard"], None],
                 on_remove: Callable[[InventoryItem, "DistroCard"], None],
                 on_cancel: Optional[Callable[[InventoryItem, "DistroCard"], None]] = None,
                 on_pause: Optional[Callable[[InventoryItem, "DistroCard"], None]] = None,
                 parent=None):
        super().__init__(parent)
        self.item = item
        self.on_check_update = on_check_update
        # Told when the pointer enters or leaves the row; the drive map uses it
        # to outline this ISO's block.
        self.on_hover: Optional[Callable[[bool], None]] = None

        self._latest_ver = ""       # the last check that had an answer, "" before any
        self.checked_at = 0.0       # and when that was
        self._failure = ""          # what the last check had instead of one
        self._reason = ""           # and why
        self._checking = False
        self._downloading = False
        self._waiting = False       # its turn has not come
        self._can_pause = False     # a transfer runs, as opposed to a lookup
        self._paused = False
        self._retired = False       # the catalog has no such edition any more
        self._menu_problem = ""     # why Ventoy will not list it, "" when it will
        # How the last transfer on this row ended, as (pill text, tone), and
        # the reason when it failed. Both last until the row is used again.
        self._outcome: Optional[tuple] = None
        self._error = ""

        self.icon.set_distro(item.key)
        if self.icon.pixmap().isNull():
            self.icon.setText("ISO")    # the logo went with the catalog entry

        self.status = Pill("", "neutral")
        self.add_action(self.status)

        self.btn_update = make_button("Update", "tonal", lambda: on_download(self.item, self))
        self.add_action(self.btn_update)

        self.btn_check = make_button("Check", "quiet", self.start_check)
        self.btn_check.setToolTip("Look for a newer release of this ISO")
        self.add_action(self.btn_check)

        self.btn_remove = make_button("Remove", "subtle-danger",
                                      lambda: on_remove(self.item, self))
        self.btn_remove.setToolTip("Stop managing this ISO, or delete it from the drive")
        self.add_action(self.btn_remove)

        self.btn_pause = make_button("Pause", "ghost",
                                     lambda: on_pause and on_pause(self.item, self))
        self.btn_pause.setToolTip("Stop here, and keep what has arrived")
        self.add_action(self.btn_pause)

        self.btn_cancel = make_button("Cancel", "danger",
                                      lambda: on_cancel and on_cancel(self.item, self))
        self.add_action(self.btn_cancel)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.text_col.addWidget(self.progress)

        self.set_item(item)

    def set_item(self, item: InventoryItem, retired: bool = False, menu_problem: str = ""):
        """Show a (possibly newer) inventory record without losing row state."""
        self.item = item
        self._retired, self._menu_problem = retired, menu_problem
        if retired:
            self._checking = False      # nobody is left to answer
        self.title.setText(item.display_name or item.key)
        self._render()

    @property
    def is_checking(self) -> bool:
        return self._checking

    @property
    def is_downloading(self) -> bool:
        return self._downloading

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def error(self) -> str:
        """Why its last download did not work out, "" when the row says none."""
        return self._error

    @property
    def retired(self) -> bool:
        """The catalog has no such edition any more, so there is nothing to
        check it against. Never replaced by another edition."""
        return self._retired

    @property
    def check_failed(self) -> bool:
        return not self._retired and bool(self._failure)

    @property
    def _answered(self) -> bool:
        return bool(self._latest_ver) and not self._retired

    @property
    def is_ahead(self) -> bool:
        """The drive holds a later release than the catalog found.

        Either the recipe has fallen behind upstream or this is a pre-release.
        Whichever it is, offering the catalog's version would be a downgrade.
        """
        return self._answered and is_older(self._latest_ver, self.item.version)

    @property
    def update_available(self) -> bool:
        return (self._answered and not self.is_ahead
                and self._latest_ver.strip() != str(self.item.version).strip())

    @property
    def wants_update(self) -> bool:
        """There is an update, and the user has not said to leave it."""
        return (self.update_available and not self.item.held
                and self._latest_ver.strip() != self.item.skipped_version.strip())

    @property
    def is_up_to_date(self) -> bool:
        """A check answered, and with nothing newer than what is on the drive."""
        return self._answered and not self.update_available

    # -- callbacks --------------------------------------------------------

    def start_check(self, *_):
        """Show that a check is running, then ask for one."""
        if self._checking or self._downloading or self._paused or self._retired:
            return
        self._checking = True
        self._outcome = None
        self._error = ""
        self._render()
        self.on_check_update(self.item, self)

    # -- state ------------------------------------------------------------

    def set_status_result(self, latest_ver: str, reason: str = ""):
        """What a check came back with: a version, or one of CHECK_FAILURES and
        the reason. A failure takes nothing away from an earlier answer."""
        self._checking = False
        if latest_ver in self.CHECK_FAILURES:
            self._failure, self._reason = latest_ver, reason
        else:
            self._failure = self._reason = ""
            self._latest_ver = str(latest_ver)
            self.checked_at = time.time()
        self._render()

    def recall(self, latest_ver: str, checked_at: float):
        """An answer from before this row was there. One that is older than the
        ISO by now says nothing about it."""
        if not is_older(latest_ver, self.item.version):
            self._latest_ver, self.checked_at = latest_ver, checked_at
            self._render()

    def set_waiting(self, text: str):
        """An update that has been asked for and is not running yet."""
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.meta.setText(text)
        self._waiting = True
        self._render()

    def begin_transfer(self):
        """The release is known, and is being fetched."""
        self._can_pause = True
        self._render()

    def pause(self, text: str, percent: int):
        self._downloading = self._can_pause = False
        self._paused = True
        self.progress.setRange(0, 100)
        self.progress.setValue(percent)
        self.meta.setText(text)
        had_focus = self.btn_pause.hasFocus()
        self._render()
        if had_focus:
            # Not on to Cancel, which would discard what has arrived.
            self.btn_update.setFocus()

    def begin_download(self):
        self._downloading = True
        self._waiting = self._can_pause = self._paused = False
        self._outcome = None
        self._error = ""
        self.progress.setRange(0, 0)     # indeterminate until a size is known
        self.meta.setText("Starting…")
        self._render()

    def update_progress(self, task: DownloadTask):
        if self._downloading:
            # Says what is coming, since the version line gives way to this.
            lead = f"Updating to {self._latest_ver}" if self.update_available else "Downloading"
            show_progress(self.progress, self.meta, task, lead)

    def end_download(self, success: bool, msg: str = "", version: str = ""):
        """Back to an ordinary row. A cancelled transfer passes no message."""
        self._downloading = self._waiting = self._can_pause = self._paused = False
        if success:
            # What was just fetched is, by definition, the latest there is; the
            # old answer described the file that has now been replaced.
            self._latest_ver = str(version)
            self.checked_at = time.time()
            self._failure = self._reason = ""
            self._outcome = ("Updated", "ok")
        elif msg:
            self._outcome = ("Download failed", "warn")
            self._error = msg
        self._render()

    # -- drawing ----------------------------------------------------------

    def _render(self):
        running, busy = self._downloading, self._downloading or self._paused
        restyle(self, "rowActive" if running and not self._waiting else "row")

        self.progress.setVisible(busy)
        self.btn_pause.setVisible(running and self._can_pause)
        self.btn_cancel.setVisible(busy)
        self.btn_check.setVisible(not busy and not self._retired)
        self.btn_check.setEnabled(not self._checking)
        # Removing the file mid-update would be undone when the transfer lands.
        self.btn_remove.setVisible(not busy)
        self.btn_update.setVisible(self._paused or not busy and not self._checking and (
            self.update_available or bool(self._error) and not self._retired))

        update = f"Update to {self._latest_ver}" if self.update_available else ""
        if self._paused or self._error or self.check_failed:
            # The rest of the line needs the room a long version would take.
            self.btn_update.setText("Resume" if self._paused
                                    else "Try Again" if self._error else "Update")
            self.btn_update.setToolTip(update)
        else:
            self.btn_update.setText(update)
            self.btn_update.setToolTip("")

        text, tone = ("", "neutral") if busy else self._status()
        self.status.setText(text)
        self.status.set_tone(tone)
        # Only a problem is a pill beside the buttons. An update is said by the
        # button that takes it; any other answer joins the version line, so the
        # right-hand side holds nothing but things to press. Nor is a failed
        # download, whose reason stands on the row: the two together took the
        # room its buttons need in a small window.
        self.status.setVisible(tone == "warn" and not self._error)
        self.status.setToolTip(self._reason if tone == "warn" else "")

        if busy:
            # Whatever shows the transfer owns the meta line.
            self.meta.hint = ""
            restyle(self.meta, "rowMeta")
            self.meta.setWordWrap(False)
            return
        restyle(self.meta, "errorText" if self._error else "rowMeta")
        self.meta.setWordWrap(bool(self._error))
        self.meta.hint = self._menu_problem
        if self._retired:
            self.meta.hint = (f"It still boots. There is nothing to look for updates in.\n"
                              f"{self._menu_problem}").strip()
        if self._error:
            self.meta.setText(self._error)
        else:
            bits = [f"Version {self.item.version}"]
            if tone == "warn" and self.update_available:
                bits.append(f"{self._latest_ver} is available")
            # A reason comes before what the drive map shows as well.
            bits.append((tone == "warn" and self._reason) or human_size(self.item.size_bytes))
            if tone in ("ok", "neutral"):
                bits.append(text)
            if self._menu_problem:
                bits.append("Not in the boot menu")
            self.meta.setText("  ·  ".join(b for b in bits if b))

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.on_hover:
            self.on_hover(True)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self.on_hover:
            self.on_hover(False)

    def _status(self) -> tuple:
        if self._checking:
            return "Checking…", "neutral"
        if self._outcome:
            return self._outcome
        if self._retired:
            return "No longer in the catalog", "neutral"
        if self._failure:
            return self.CHECK_FAILURES[self._failure], "warn"
        if not self._latest_ver:
            return "", "neutral"
        if self.update_available:
            return f"Update to {self._latest_ver}", "accent"
        if self.is_ahead:
            return f"Newer than {self._latest_ver}", "neutral"
        return "Up to date", "ok"
