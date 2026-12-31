"""Startup drive selection.

Rebuilt as a centred card list: each drive is a real bordered row with a
capacity bar, rather than loose text with a floating "Select Drive" link and a
large dead gap down the middle of the window.

The list follows the drives: it looks for one coming or going while it is on
screen, and changes only the cards that have to change.
"""
import os
import platform
import threading
from typing import Callable, Dict, List, Optional

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QScrollArea,
    QFileDialog, QSizePolicy, QMessageBox
)
from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication

from src import __version__
from src.core import definitions, inventory, settings
from src.core.drive import DriveInfo, DriveDetector
from src.core.logger import log
from src.ui import workers
from src.ui.components import (
    CapacityBar, ElidingLabel, EmptyState, Pill, make_button, open_link, restyle
)
from src.ui.options_menu import OptionsButton
from src.ui.theme import ThemeButton
from src.ui.update_button import UpdateCheckButton

VENTOY_URL = "https://www.ventoy.net/"

POLL_MS = 2_000
# A new drive has a letter or a mount point before its volume can be read.
SETTLE_MS = 1_500
# On macOS the partition table can take longer than that to come.
SETTLE_MACOS_MS = 6_000
# How long the window waits for the drives to answer. They normally do within
# it, and are then on screen at once; one that is asleep takes seconds.
LISTING_WAIT = 0.15
# Later looks hardly ever bring news, and what is on screen stays until then.
NEXT_LISTING_WAIT = 0.0
# After this long, one of them is said to keep the others waiting.
OVERDUE_MS = 5_000
LIST_WIDTH = 600

NO_VENTOY = "No Ventoy drive found"
NO_VENTOY_HELP = "Plug it in, or install Ventoy on a USB drive first."
MOUNT_HELP = "A drive has to be mounted to be listed here."
OVERDUE = "One of the drives is not answering yet. Browse Folder opens another one without waiting."


def _short(path: str) -> str:
    """"E:" for "E:\\", and a path without its closing slash."""
    return path.rstrip("\\/") or path


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _label_beside(drive: DriveInfo) -> str:
    """The drive's label, unless its path says the same: what is mounted is
    named after it, and a Windows volume without one reports its letter."""
    if _short(drive.label) in (_short(drive.path), os.path.basename(_short(drive.path))):
        return ""
    return drive.label


def _record(setting: str, drive: DriveInfo):
    settings.set(setting, {"path": drive.path, "label": drive.label})


def _is_recorded(setting: str, drive: DriveInfo) -> bool:
    """Whether `setting` is about this drive. By its label as well: the next
    stick plugged in gets the same letter."""
    stored = settings.get(setting, {})
    path = stored.get("path")
    return (isinstance(path, str) and bool(path) and _same_path(path, drive.path)
            and stored.get("label") == drive.label)


def remember_drive(path: str):
    """Record the drive that has been opened, for the next time it is chosen."""
    drive = DriveDetector.inspect_path(path)
    if drive is not None:
        _record("last_drive", drive)


def is_last_used(drive: DriveInfo) -> bool:
    """Whether this is the drive opened last."""
    return _is_recorded("last_drive", drive)


def _load_definitions() -> str:
    """Load the definitions, waiting for a check that may still bring some.
    Returns why there are none, or "". Blocks: not for the UI thread."""
    while True:
        # Asked before get(), so that what a check ending meanwhile brought
        # is still looked at.
        checking = definitions.checking()
        try:
            definitions.get()
            return ""
        except Exception as e:
            if not checking:
                log.error(f"No drive can be opened: {e}")
                return str(e)


class _Bridge(QObject):
    """Carries what a worker thread found back onto the UI thread."""
    listed = Signal(object, object)     # which look, List[(DriveInfo, its volume)]
    loaded = Signal(str)                # why there are no definitions, "" if there are


class FittedLabel(ElidingLabel):
    """Takes the width its text needs, and elides when there is less."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent=parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def sizeHint(self) -> QSize:
        # By the whole text: by what is shown, it could never grow back.
        # The two pixels are the ones ElidingLabel leaves free.
        return QSize(self.fontMetrics().horizontalAdvance(self.fullText()) + 3,
                     super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())


class PickerLine(QWidget):
    """One line above the list, with a button when something can be done."""

    def __init__(self, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 4, 12)
        row.setSpacing(14)
        self.label = QLabel()
        self.label.setObjectName("rowDesc")
        self.label.setWordWrap(True)
        row.addWidget(self.label, 1)
        self._on_action: Optional[Callable] = None
        self.btn = make_button("", "ghost", lambda: self._on_action and self._on_action())
        row.addWidget(self.btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hide()

    def say(self, text: str, action: str = "", on_action: Optional[Callable] = None,
            error: bool = False):
        self.label.setText(text)
        restyle(self.label, "errorText" if error else "rowDesc")
        self.btn.setText(action)
        self.btn.setVisible(bool(action))
        self._on_action = on_action
        self.setVisible(bool(text))

    def text(self) -> str:
        return self.label.text() if not self.isHidden() else ""


class FittedScrollArea(QScrollArea):
    """As high as the DriveList in it, where there is room."""

    def sizeHint(self) -> QSize:
        content = self.widget()
        height = (content.heightForWidth(LIST_WIDTH) if content.hasHeightForWidth()
                  else content.sizeHint().height())
        return QSize(LIST_WIDTH, height)

    def minimumSizeHint(self) -> QSize:
        # Qt keeps room for the arrows of a scroll bar, which is more than one
        # drive takes where text is small, as on macOS.
        least = super().minimumSizeHint()
        return QSize(least.width(), min(least.height(), self.sizeHint().height()))


class DriveList(QWidget):
    """What a FittedScrollArea holds. Tells it when its content has changed:
    a scroll area keeps to the height it had first."""

    def __init__(self, area: FittedScrollArea):
        super().__init__()
        self._area = area

    def event(self, event) -> bool:
        handled = super().event(event)
        # Also comes once a new card has been shown, which is not before the
        # layout around the area may have asked for the height.
        if event.type() == QEvent.Type.LayoutRequest:
            self._area.updateGeometry()
        return handled


class DriveCard(QFrame):
    """One selectable drive."""

    def __init__(self, drive: DriveInfo, on_select: Callable[[str], None],
                 last_used: bool = False, parent=None):
        super().__init__(parent)
        self.drive = drive
        self.on_select = on_select
        self.last_used = last_used
        self._pressed = False
        self.setObjectName("driveCard")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

        outer = QHBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(16)

        # --- identity + capacity ----------------------------------------
        col = QVBoxLayout()
        col.setSpacing(7)

        header = QHBoxLayout()
        header.setSpacing(9)

        self.title = FittedLabel(_short(drive.path))
        self.title.setObjectName("rowTitle")
        header.addWidget(self.title)

        # Ventoy names its partition "Ventoy", which the badge already says.
        label = _label_beside(drive)
        if label and not (drive.is_ventoy and label.lower() == "ventoy"):
            lbl = FittedLabel(label)
            lbl.setObjectName("rowMeta")
            header.addWidget(lbl)

        if drive.is_ventoy:
            header.addWidget(Pill("Ventoy", "accent"))
        elif drive.is_removable:
            header.addWidget(Pill("Removable", "neutral"))
        if last_used:
            header.addWidget(Pill("Last used", "neutral"))

        header.addStretch()
        col.addLayout(header)

        bar = CapacityBar()
        if drive.total_gb > 0:
            bar.set_used_fraction(max(0.0, drive.used_gb) / drive.total_gb)
        col.addWidget(bar)

        meta_bits = [f"{drive.free_gb:.1f} GB free of {drive.total_gb:.0f} GB"]
        if drive.filesystem:
            meta_bits.append(drive.filesystem)
        meta = QLabel("  ·  ".join(meta_bits))
        meta.setObjectName("rowMeta")
        col.addWidget(meta)

        if drive.warning:
            warn = QLabel(drive.warning)
            warn.setObjectName("errorText")
            warn.setWordWrap(True)
            col.addWidget(warn)

        outer.addLayout(col, 1)

        # --- action ------------------------------------------------------
        # Filled for the drive this screen is looking for, not for every disk.
        self.btn = make_button("Select", "primary" if drive.is_ventoy else "tonal", self._choose)
        self.btn.setMinimumWidth(110)
        self.btn.set_subject(f"{_short(drive.path)} {label}".strip())
        outer.addWidget(self.btn, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_opening(self, opening: bool):
        # Not disabled as well: that would send the focus elsewhere.
        self.btn.setText("Opening…" if opening else "Select")

    def _choose(self):
        self.on_select(self.drive.path)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            pressed, self._pressed = self._pressed, False
            # Dragging off before letting go takes a press back, as it does
            # on a button.
            if pressed and self.rect().contains(event.position().toPoint()):
                self._choose()


class DrivePickerView(QWidget):
    """Full-window drive chooser shown before the main UI.

    `message` stands above the list until another drive arrives.
    """

    def __init__(self, on_drive_selected: Callable[[str], None], message: str = "",
                 parent=None):
        super().__init__(parent)
        self.on_drive_selected = on_drive_selected
        self.cards: List[DriveCard] = []
        self._drives: Optional[List[DriveInfo]] = None      # None before the first look
        self._empty: Optional[EmptyState] = None
        self._signature = ""
        self._look: Optional[object] = None     # the look at the drives now running
        self._look_again = False
        self._volumes: Dict[str, object] = {}   # what was mounted at each path when listed
        self._opening = ""                      # the drive chosen and not open yet
        self._opening_volume = None
        self._loading = False
        self._was_away = False

        # Not a child of this view, which a thread waiting for a drive or for
        # the definitions can outlive.
        self._bridge = _Bridge()
        self._bridge.listed.connect(self._on_listed)
        self._bridge.loaded.connect(self._on_loaded)

        self._build_ui()
        self.message.say(message)

        # Only while on screen, see showEvent().
        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self._look_for_change)
        self._settle = [QTimer(self)]
        self._settle[0].setInterval(SETTLE_MS)
        if platform.system() == "Darwin":
            self._settle.append(QTimer(self))
            self._settle[1].setInterval(SETTLE_MACOS_MS)
        for timer in self._settle:
            timer.setSingleShot(True)
            timer.timeout.connect(self.refresh)
        self._overdue_timer = QTimer(self)
        self._overdue_timer.setSingleShot(True)
        self._overdue_timer.setInterval(OVERDUE_MS)
        self._overdue_timer.timeout.connect(lambda: self.overdue.say(OVERDUE))
        QGuiApplication.instance().applicationStateChanged.connect(self._on_app_state)

        self.refresh()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 14)
        root.setSpacing(0)

        # App-level controls pinned top-right: the two things on this screen
        # that are about VEIM rather than about a drive.
        topbar = QHBoxLayout()
        topbar.setContentsMargins(20, 16, 20, 0)
        topbar.setSpacing(10)
        topbar.addStretch()
        self.btn_update = UpdateCheckButton()
        topbar.addWidget(self.btn_update)
        topbar.addWidget(ThemeButton())
        # The log and the way to report a problem, when no drive opens at all.
        topbar.addWidget(OptionsButton())
        root.addLayout(topbar)

        # One width, so cards neither stretch across a wide window nor change
        # with the longest path among them.
        centre = QHBoxLayout()
        centre.addStretch(1)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        holder = QWidget()
        holder.setFixedWidth(LIST_WIDTH)
        holder.setLayout(column)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(7)
        brand_row.addStretch()
        brand = QLabel("VEIM")
        brand.setObjectName("brandMark")
        brand_row.addWidget(brand, 0, Qt.AlignmentFlag.AlignBottom)
        version = QLabel(f"v{__version__}")
        version.setObjectName("brandVersion")
        brand_row.addWidget(version, 0, Qt.AlignmentFlag.AlignBottom)
        brand_row.addStretch()
        column.addLayout(brand_row)

        title = QLabel("Choose a Ventoy drive")
        title.setObjectName("pageTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addSpacing(10)
        column.addWidget(title)

        subtitle = QLabel("Pick the drive holding your bootable ISOs, or browse to a folder.")
        subtitle.setObjectName("pageSubtitle")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addSpacing(4)
        column.addWidget(subtitle)

        column.addSpacing(24)

        self.message = PickerLine()
        column.addWidget(self.message)
        self.overdue = PickerLine()
        column.addWidget(self.overdue)
        self.no_ventoy = PickerLine()
        self.no_ventoy.btn.setToolTip(VENTOY_URL)
        column.addWidget(self.no_ventoy)

        self.scroll = FittedScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.list_host = DriveList(self.scroll)
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(10)
        self.list_layout.addStretch()
        self.scroll.setWidget(self.list_host)
        # Sized to content: a two-drive list should not push the actions to
        # the bottom of a tall window.
        self.scroll.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.scroll.setMaximumHeight(430)
        column.addWidget(self.scroll, 0)

        column.addSpacing(18)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addWidget(make_button("Refresh", "ghost", self.refresh))
        actions.addWidget(make_button("Browse Folder…", "ghost", self._browse))
        actions.addStretch()
        column.addLayout(actions)

        centre.addWidget(holder, 0)
        centre.addStretch(1)

        # Vertically centre the whole block.
        root.addStretch(1)
        root.addLayout(centre, 0)
        root.addStretch(1)

    # -- keeping up with the drives ---------------------------------------

    def showEvent(self, event):
        super().showEvent(event)
        self._poll.start()
        # Not when the window only comes back from being minimised.
        if not event.spontaneous():
            self._focus_default()
            # Once the cards have their places.
            QTimer.singleShot(0, self._show_focused)

    def _show_focused(self):
        card = next((c for c in self.cards if c.btn is self.focusWidget()), None)
        if card is not None:
            self.scroll.ensureWidgetVisible(card)

    def hideEvent(self, event):
        super().hideEvent(event)
        self._poll.stop()

    def _look_for_change(self):
        if DriveDetector.signature() != self._signature:
            self.refresh()
            for timer in self._settle:
                timer.start()

    def _on_app_state(self, state):
        """Look again on coming back to VEIM. Installing Ventoy on a drive
        changes what is on it, and can leave its letter as it was."""
        if state != Qt.ApplicationState.ApplicationActive:
            self._was_away = True
        elif self._was_away:
            self._was_away = False
            if self.isVisible():
                self.refresh()

    def refresh(self):
        """Look at the drives and bring the list up to date."""
        if self._look is not None:
            self._look_again = True
            return
        # Before the drives themselves: one arriving in between is then noticed.
        self._signature = DriveDetector.signature()
        look = self._look = object()
        bridge, found, done = self._bridge, [], threading.Event()

        def _worker():
            try:
                found.extend((drive, inventory._volume_at(drive.path))
                             for drive in DriveDetector.get_drives())
            except Exception as e:
                log.error(f"Drive detection failed: {e}")
            done.set()
            bridge.listed.emit(look, found)

        workers.start(bridge, _worker, name="drive-listing")
        if done.wait(LISTING_WAIT if self._drives is None else NEXT_LISTING_WAIT):
            self._on_listed(look, found)
            return
        self._overdue_timer.start()
        if self._drives is None:
            self._show_empty("Looking for drives…", "")

    def _on_listed(self, look, found: list):
        if look is not self._look:
            return              # shown already, by the refresh() that waited for it
        self._look = None
        self._overdue_timer.stop()
        self.overdue.say("")
        # The disk the system runs from is no place to look for. Whoever keeps
        # ISOs on it reaches it with Browse Folder.
        drives = [d for d, _ in found if not d.is_system]
        self._volumes = {d.path: volume for d, volume in found}
        last = [is_last_used(d) for d in drives]
        order = sorted(range(len(drives)), key=lambda i: (not drives[i].is_ventoy, not last[i]))
        self._show([drives[i] for i in order], [last[i] for i in order])
        if self._look_again:
            self._look_again = False
            self.refresh()

    def _show(self, drives: List[DriveInfo], last_used: List[bool]):
        """Put these drives in the list, keeping each card that is still right,
        so that nothing flickers and a press on one is not lost."""
        known = {d.path for d in self._drives or []}
        if (self._drives is not None and not self._opening and self.message.btn.isHidden()
                and any(d.path not in known for d in drives)):
            self.message.say("")        # it was about a drive that left
        self._drives = drives

        focused = next((c.drive.path for c in self.cards if c.btn is self.focusWidget()), "")
        bar = self.scroll.verticalScrollBar()
        place = bar.value()
        kept: Dict[str, DriveCard] = {c.drive.path: c for c in self.cards}
        cards = []
        for drive, last in zip(drives, last_used):
            card = kept.get(drive.path)
            if card is None or card.drive != drive or card.last_used != last:
                card = DriveCard(drive, self._open_listed, last)
                card.set_opening(self._is_opening(drive))
            else:
                del kept[drive.path]
            cards.append(card)
        self._discard(self._empty, *kept.values())
        self._empty = None
        self.cards = cards
        for i, card in enumerate(cards):
            if self.list_layout.indexOf(card) != i:
                self.list_layout.removeWidget(card)
                self.list_layout.insertWidget(i, card)
        # Tab goes down the list, and from its end to what is below it. By
        # itself it would come to a drive plugged in later after everything else.
        before: QWidget = self.scroll
        for card in cards:
            QWidget.setTabOrder(before, card.btn)
            before = card.btn

        linux = platform.system() == "Linux"
        if not cards:
            self.no_ventoy.say("")
            self._show_empty(NO_VENTOY, f"{NO_VENTOY_HELP} It shows up here by itself."
                             + (f"\n{MOUNT_HELP}" if linux else ""),
                             "Get Ventoy", self._get_ventoy)
        elif not any(d.is_ventoy for d in drives):
            self.no_ventoy.say(f"{NO_VENTOY}. {NO_VENTOY_HELP}"
                               + (f" {MOUNT_HELP}" if linux else ""),
                               "Get Ventoy", self._get_ventoy)
        else:
            self.no_ventoy.say("")

        if self.isVisible():
            again = next((c for c in cards if focused and c.drive.path == focused), None)
            if again is not None:
                again.btn.setFocus()
            elif focused or self.focusWidget() in (None, self.scroll):
                # Whoever has moved on to another button stays there.
                self._focus_default()
            # Taking a card away hands its focus on, and scrolls to where it went.
            bar.setValue(place)

    def _show_empty(self, *content):
        if self._empty is None:
            self._empty = EmptyState("", "")
            self._empty.btn.setToolTip(VENTOY_URL)
            self.list_layout.insertWidget(0, self._empty)
        self._empty.set_content(*content)

    def _discard(self, *widgets):
        for widget in widgets:
            if widget is not None:
                self.list_layout.removeWidget(widget)
                widget.hide()
                widget.deleteLater()

    def _focus_default(self):
        """The drive used last, one key press away from being opened again.
        Otherwise the list, and not the update button in the corner, whose
        focus ring would read as the thing this screen is asking for."""
        card = next((c for c in self.cards if c.last_used), None)
        if card is None:
            self.scroll.setFocus()
        else:
            card.btn.setFocus()

    def _get_ventoy(self):
        open_link(VENTOY_URL, self)

    # -- opening one -----------------------------------------------------

    def _browse(self):
        # A new choice. The one still loading would open under the dialog.
        if self._opening:
            self._set_opening("")
            self.message.say("")
        path = QFileDialog.getExistingDirectory(self, "Select Ventoy drive or folder")
        if not path:
            return
        path = DriveDetector.library_root(path)
        drive = DriveDetector.enclosing_library(path)
        if drive:
            path = self._drive_or_folder(drive, path)
        if path:
            self._open(path)

    def _drive_or_folder(self, drive: str, folder: str) -> str:
        """Which of the two to open, "" for neither."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Open the whole drive?")
        box.setText(f"{folder} is a folder on the drive {_short(drive)}.")
        box.setInformativeText(
            "VEIM works on the whole drive. A folder opened by itself gets a list of its "
            "own, and Ventoy does not see the menu names set in it.")
        whole = box.addButton("Open Drive", QMessageBox.ButtonRole.AcceptRole)
        only = box.addButton("Open Folder", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(whole)
        box.exec()
        return {whole: drive, only: folder}.get(box.clickedButton(), "")

    def _open_listed(self, path: str):
        """Open the drive on a card, as it was when it was listed: by now it may
        have left its mount point behind, or its letter to another one."""
        self._open(path, self._volumes.get(path))

    def _open(self, path: str, volume=None):
        """Open a drive or folder, once it is there, wanted and possible.
        `volume` is what has to be at the path, by default what is there now."""
        if self._opening and _same_path(path, self._opening):
            return
        self._set_opening("")
        self.message.say("")
        volume = volume or inventory._volume_at(path)
        if not self._is_still_there(path, volume):
            self._say_gone(path)
            return
        if not self._without_ventoy(path):
            return
        if definitions.loaded() is not None:
            self._finish(path, volume)
            return
        # Loading takes a moment, and a check for newer ones may still run.
        self._set_opening(path)
        self._opening_volume = volume
        if not any(self._is_opening(card.drive) for card in self.cards):
            self.message.say(f"Opening {_short(path)}…")
        if not self._loading:
            self._loading = True
            bridge = self._bridge
            workers.start(bridge, lambda: bridge.loaded.emit(_load_definitions()),
                          name="definitions-loading")

    def _on_loaded(self, problem: str):
        self._loading = False
        path = self._opening
        if not path:
            return
        if problem:
            self._set_opening("")
            volume = self._opening_volume
            self.message.say(problem, "Try Again", lambda: self._try_again(path, volume),
                             error=True)
        else:
            self._finish(path, self._opening_volume)

    def _try_again(self, path: str, volume):
        definitions.retry()
        self._open(path, volume)

    @staticmethod
    def _is_still_there(path: str, volume) -> bool:
        return volume is not None and volume.is_still(inventory._volume_at(path))

    def _finish(self, path: str, volume):
        # It can have been pulled during the question or the loading.
        if not self._is_still_there(path, volume):
            self._set_opening("")
            self._say_gone(path)
            return
        try:
            self.on_drive_selected(path)
        finally:
            self._set_opening("")

    def _say_gone(self, path: str):
        self.message.say(f"{_short(path)} is no longer connected.", error=True)
        self.refresh()

    def _is_opening(self, drive: DriveInfo) -> bool:
        return bool(self._opening) and _same_path(drive.path, self._opening)

    def _set_opening(self, path: str):
        self._opening = path
        for card in self.cards:
            card.set_opening(self._is_opening(card.drive))

    def _without_ventoy(self, path: str) -> bool:
        """Whether to open `path`: asked when it is a drive that is proven to
        have no Ventoy. Not again where the answer was to open it anyway, nor
        for a folder, which is not meant to boot."""
        if not os.path.ismount(path):
            return True
        drive = DriveDetector.inspect_path(path)
        if drive is None or drive.ventoy is not False:
            return True
        # A Windows volume without a label reports its letter: nothing tells
        # it from the next one there.
        named = _short(drive.label) != _short(drive.path)
        if named and _is_recorded("without_ventoy", drive):
            return True
        label = _label_beside(drive)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("No Ventoy on this drive")
        box.setText(f"Ventoy is not installed on {_short(drive.path)}"
                    + (f" ({label})." if label else "."))
        # No advice to install it on the disk the system is on: that erases it.
        box.setInformativeText(
            "It is on the disk your system runs from. ISOs stored on it will not boot "
            "from a USB drive." if drive.is_system else
            "ISOs stored on it will not boot. Install Ventoy before you add any: "
            "that normally erases the drive.")
        anyway = box.addButton("Open Anyway", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is not anyway:
            return False
        if named:
            _record("without_ventoy", drive)
        return True
