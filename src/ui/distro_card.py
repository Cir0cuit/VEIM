"""Row for an ISO already installed on the drive.

Was a ~110px card with bare-text actions; now a compact row whose buttons match
the rest of the app.
"""
import time
from typing import Callable, List, Optional, Tuple

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMenu, QProgressBar

from src.core.inventory import InventoryItem
from src.core.downloader import DownloadTask
from src.core.recipe_base import is_older
from src.core.ventoy_config import is_bootable
from src.ui.components import (
    PAUSED, RUNNING, VERIFYING, WAITING, MoreButton, Pill, Row, SteadyFocus, call_off,
    make_button, pop_up, restyle, show_progress)
from src.ui.verdicts import (
    DAMAGED_HINT, DAMAGED_TEXT, DOWNLOAD_AGAIN, NOT_AGAIN, RETIRED_HINT, dated, how_verified)

POINT_OUT_MS = 1600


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
                 menu_for: Optional[Callable[["DistroCard"], QMenu]] = None,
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
        self._offline = False       # which the page says once for all of them
        self._checking = False
        self._downloading = False
        self._waiting = False       # its turn has not come
        self._can_pause = False     # a transfer runs, as opposed to a lookup
        self._paused = False
        self._retired = False       # the catalog has no such edition any more
        self._menu_problem = ""     # why Ventoy will not list it, "" when it will
        self._size_problem = ""     # how the file is not what was recorded
        self._verifying = False     # it is being read back
        self._verify_note = ""      # what came of that, or that it is still to be done
        self._verify_problem = ""   # why it could not be
        self._damage_seen = False   # and could not be written down on the drive
        self._pointed_out = False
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

        self._menu_for = menu_for
        self.btn_more = MoreButton(self.build_menu)
        self.add_action(self.btn_more)
        self.btn_more.setVisible(menu_for is not None)
        self._focus = SteadyFocus(self.btn_more, back=[self.btn_check])
        self._point_out_over = QTimer(self)
        self._point_out_over.setSingleShot(True)
        self._point_out_over.setInterval(POINT_OUT_MS)
        self._point_out_over.timeout.connect(self._end_point_out)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.text_col.addWidget(self.progress)

        self.set_item(item)

    def set_item(self, item: InventoryItem, retired: bool = False, menu_problem: str = "",
                 size_problem: str = ""):
        """Show a (possibly newer) inventory record without losing row state."""
        self.item = item
        self._retired, self._menu_problem = retired, menu_problem
        self._size_problem = size_problem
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
    def is_verifying(self) -> bool:
        return self._verifying

    @property
    def damaged(self) -> bool:
        """Read back from the drive, it was not what it should be."""
        return self.item.damaged or self._damage_seen

    def set_size_problem(self, problem: str):
        if problem != self._size_problem:
            self.set_item(self.item, self._retired, self._menu_problem, problem)

    @property
    def size_problem(self) -> str:
        """How its file was not what was recorded, when that was looked at."""
        return self._size_problem

    @property
    def wants_replacement(self) -> bool:
        """The file is not what VEIM put there, and the catalog has another."""
        return (self.damaged or bool(self._size_problem)) and not self._retired

    @property
    def latest(self) -> str:
        """The release the last check found, "" before any."""
        return self._latest_ver

    def words(self) -> List[str]:
        """What the row is found by."""
        return [self.item.display_name or self.item.key, self.item.version, self.item.filename]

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
    def passed_over(self) -> bool:
        """There is an update, and the user wants none, or not this one."""
        return self.update_available and not self.wants_update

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
        self._error = self._verify_problem = ""
        self._render()
        self.on_check_update(self.item, self)

    def build_menu(self) -> QMenu:
        return self._menu_for(self) if self._menu_for else QMenu(self)

    def contextMenuEvent(self, event):
        if self._menu_for:
            pop_up(self.build_menu(), event.globalPos())

    # -- state ------------------------------------------------------------

    def set_status_result(self, latest_ver: str, reason: str = "", offline: bool = False):
        """What a check came back with: a version, or one of CHECK_FAILURES and
        the reason. A failure takes nothing away from an earlier answer."""
        self._checking = False
        self._offline = offline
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
        if self._waiting and self.meta.text() == text:
            return
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.meta.setText(text)
        self._waiting = True
        self._render()

    def begin_transfer(self, can_pause: bool = True):
        """The release is known, and is being fetched."""
        self._can_pause = can_pause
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
        self._waiting = self._can_pause = self._paused = self._verifying = False
        self._outcome = None
        self._error = self._verify_note = self._verify_problem = ""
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
            again = str(version) == str(self.item.version)
            self._latest_ver = str(version)
            self.checked_at = time.time()
            self._failure = self._reason = ""
            self._damage_seen = False
            self._outcome = ("Downloaded again" if again else "Updated", "ok")
        elif msg:
            self._outcome = ("Download failed", "warn")
            self._error = msg
        self._render()

    def reword_error(self, text: str):
        """Its last download still failed, and there is news about that."""
        if text != self._error:
            self._error = text
            self._render()

    # -- reading it back ----------------------------------------------------

    def await_verify(self):
        """It is to be verified, after others. Until then it is a row as any."""
        self._verify_note, self._verify_problem = "Waiting to be verified", ""
        self._render()

    def show_verify(self, fraction: Optional[float]):
        """How much of it has been read, None while its checksum is looked up."""
        self._verifying = True
        self._verify_note = self._error = ""
        self._outcome = None
        if fraction is None:
            self.progress.setRange(0, 0)
            self.meta.setText("Looking up its checksum…")
        else:
            percent = int(fraction * 100)
            self.progress.setRange(0, 100)
            self.progress.setValue(percent)
            self.meta.setText(f"Verifying  ·  {percent}%")
        self._render()

    def end_verify(self, note: str = "", problem: str = "", damaged: bool = False):
        """`note` is what came of it, `problem` why nothing did. Neither when
        it was called off."""
        self._verifying = False
        self._verify_note, self._verify_problem = note, problem
        self._damage_seen = damaged
        self._render()

    # -- pointing it out ----------------------------------------------------

    def point_out(self):
        """Outline the row for a moment, for whoever looks for it."""
        self._pointed_out = True
        self._point_out_over.start()
        self._render()

    def _end_point_out(self):
        self._pointed_out = False
        self._render()

    # -- drawing ----------------------------------------------------------

    def refresh_text(self):
        """What it says can depend on the day."""
        self._render_text()

    def _render(self):
        active = self._downloading and not self._waiting or self._verifying
        restyle(self, "rowActive" if active else "rowFound" if self._pointed_out else "row")
        with self._focus.kept((self.btn_update, self.btn_check, self.btn_remove,
                               self.btn_pause, self.btn_cancel)):
            self._render_buttons()
        self._render_text()

    def _render_buttons(self):
        busy = self._downloading or self._paused
        shows_progress = busy or self._verifying
        self.progress.setVisible(shows_progress)
        self.btn_pause.setVisible(self._downloading and self._can_pause)
        self.btn_cancel.setVisible(shows_progress)
        call_off(self.btn_cancel, VERIFYING if not busy else PAUSED if self._paused
                 else WAITING if self._waiting else RUNNING)
        # What a file that is not right needs is another one, whatever a check
        # would find - and the two together leave no room for its name.
        self.btn_check.setVisible(not shows_progress and not self._retired
                                  and (self._checking or not self.wants_replacement))
        self.btn_check.setEnabled(not self._checking)
        # Removing the file mid-update would be undone when the transfer lands.
        self.btn_remove.setVisible(not shows_progress)
        self.btn_update.setVisible(self._paused or not shows_progress and not self._checking and (
            self.wants_update or self.wants_replacement
            or bool(self._error) and not self._retired))

        update = f"Update to {self._latest_ver}" if self.update_available else ""
        text, tip = update, ""
        if self._paused:
            text, tip = "Resume", update
        elif self._error:
            text, tip = "Try Again", update
        elif self.wants_replacement and not self.update_available:
            text = "Download Again"
            tip = "Downloads the current release in its place"
            if self.item.held:
                tip += ". VEIM asks first when that is another version."
        elif self.check_failed or self.wants_replacement:
            # The rest of the line needs the room a long version would take.
            text, tip = "Update", update
        self.btn_update.setText(text)
        self.btn_update.setToolTip(tip)

    def _render_text(self):
        if self._downloading or self._paused or self._verifying:
            # Whatever shows the transfer owns the meta line.
            self.status.hide()
            self.meta.hint = ""
            restyle(self.meta, "rowMeta")
            self.meta.setWordWrap(False)
            return
        text, tone, reason = self._status()
        self.status.setText(text)
        self.status.set_tone(tone)
        # Only a problem is a pill beside the buttons. An update is said by the
        # button that takes it; any other answer joins the version line, so the
        # right-hand side holds nothing but things to press. Nor is a failed
        # download, whose reason stands on the row: the two together took the
        # room its buttons need in a small window.
        self.status.setVisible(tone == "warn" and not self._error)
        self.status.setToolTip(reason)
        if self._offline and reason == self._reason:
            reason = ""
        restyle(self.meta, "errorText" if self._error else "rowMeta")
        self.meta.setWordWrap(bool(self._error))
        self.meta.hint = self._hint()
        self.icon.setToolTip(self.meta.hint)
        self.meta.setText(self._error or self._line(text, tone, reason))

    def _line(self, text: str, tone: str, reason: str) -> str:
        """The version, and what there is to say about the ISO."""
        version = self.item.version
        bits = [f"Version {version}"]
        if self.item.held:
            bits = [f"Kept at {version}" + (f", {self._latest_ver} is available"
                                            if self.update_available else "")]
        elif self.passed_over:
            bits.append(f"{self._latest_ver} skipped")
        elif tone == "warn" and self.update_available and not self.wants_replacement:
            bits.append(f"{self._latest_ver} is available")
        # What was asked for just now, or a reason, comes before what the drive
        # map shows as well: a small window has room for one of them.
        bits.append(reason or dated(self._verify_note, self.item)
                    or human_size(self.item.size_bytes))
        if tone in ("ok", "neutral"):
            bits.append(text)
        if self._menu_problem:
            bits.append("Not in the boot menu")
        return "  ·  ".join(b for b in bits if b)

    def _hint(self) -> str:
        """What the line has no room for."""
        damaged = f"{DAMAGED_HINT} {NOT_AGAIN if self._retired else DOWNLOAD_AGAIN}"
        return "\n".join(line for line in (
            damaged if self.damaged else RETIRED_HINT if self._retired else "",
            self._menu_problem,
            how_verified(self.item)) if line)

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.on_hover:
            self.on_hover(True)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self.on_hover:
            self.on_hover(False)

    def _status(self) -> Tuple[str, str, str]:
        """What is said about it now, in which tone, and the reason when that
        is a problem."""
        if self._checking:
            return "Checking…", "neutral", ""
        if self._outcome:
            return (*self._outcome, "")
        if self.damaged:
            return "Damaged", "warn", DAMAGED_TEXT
        if self._size_problem:
            # Not proof of damage: somebody may have put another file there.
            listed = is_bootable(self.item.filename)
            return "File changed" if listed else "Not bootable", "warn", self._size_problem
        if self._verify_problem:
            return "Not verified", "warn", self._verify_problem
        if self._retired:
            return "No longer in the catalog", "neutral", ""
        if self._failure:
            return self.CHECK_FAILURES[self._failure], "warn", self._reason
        if not self._latest_ver or self.passed_over:
            return "", "neutral", ""
        if self.update_available:
            return f"Update to {self._latest_ver}", "accent", ""
        if self.is_ahead:
            return f"Newer than the catalog's {self._latest_ver}", "neutral", ""
        return "Up to date", "ok", ""
