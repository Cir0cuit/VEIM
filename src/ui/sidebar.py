"""Persistent left navigation.

Replaces the old floating toolbar, where the drive path, four buttons and the
theme picker competed for one 64px strip and the path ended up clipped
underneath the buttons.
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QButtonGroup
)
from PySide6.QtCore import Qt, Signal

from src import __version__
from src.ui.components import CapacityBar, ElidingLabel, make_button, with_key
from src.core.recipe_base import ARM64, X86_64
from src.ui.download_summary import DownloadSummary
from src.ui.editions import ARCH_MACHINES, ARCH_NAMES, ARCH_STYLES
from src.ui.options_menu import OptionsButton
from src.ui.theme import ThemeButton

SIDEBAR_WIDTH = 232


class Sidebar(QWidget):
    """Brand and version, section navigation, and the active-drive summary."""

    navigated = Signal(str)      # "library", or the processor whose catalog it is
    change_drive = Signal()
    eject = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        # A plain QWidget subclass ignores its stylesheet background without
        # this, and the sidebar's colour and edge never showed.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(SIDEBAR_WIDTH)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 20, 16, 16)
        root.setSpacing(0)

        # --- Brand -------------------------------------------------------
        # The version rides the wordmark: it is the app's own name tag, and
        # belongs nowhere near the drive controls below.
        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(0, 0, 0, 0)
        brand_row.setSpacing(7)

        brand = QLabel("VEIM")
        brand.setObjectName("brandMark")
        brand_row.addWidget(brand, 0, Qt.AlignmentFlag.AlignBottom)

        self.lbl_version = QLabel(f"v{__version__}")
        self.lbl_version.setObjectName("brandVersion")
        brand_row.addWidget(self.lbl_version, 0, Qt.AlignmentFlag.AlignBottom)
        brand_row.addStretch()
        root.addLayout(brand_row)

        sub = QLabel("Ventoy Easy ISO Manager")
        sub.setObjectName("brandSub")
        root.addWidget(sub)

        root.addSpacing(28)

        # --- Navigation --------------------------------------------------
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons = {}

        for key, text, style, about, keys in (
                ("library", "Downloaded", "navItem", "What is on this drive", "Ctrl+1"),
                *((arch, ARCH_NAMES[arch], f"nav{ARCH_STYLES[arch]}",
                   f"What can be downloaded for {ARCH_MACHINES[arch]}", keys)
                  for arch, keys in ((X86_64, "Ctrl+2"), (ARM64, "Ctrl+3")))):
            if key == X86_64:
                root.addSpacing(16)
                heading = QLabel("Browse Catalogs:")
                heading.setObjectName("navHeading")
                root.addWidget(heading)
            if key != "library":
                root.addSpacing(8)
            btn = QPushButton(text)
            btn.setObjectName(style)
            btn.setAccessibleName(text if key == "library" else f"Browse the {text} catalog")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            btn.setMinimumHeight(38)
            btn.setToolTip(with_key(about, keys))
            btn.clicked.connect(lambda _=False, k=key: self.navigated.emit(k))
            self._group.addButton(btn)
            self._buttons[key] = btn
            root.addWidget(btn)

        self._buttons["library"].setChecked(True)

        root.addStretch(1)

        # --- Downloads, and the drive they go to -------------------------
        self.downloads = DownloadSummary()
        root.addWidget(self.downloads)
        root.addSpacing(14)

        self.lbl_drive = ElidingLabel("No drive")
        self.lbl_drive.setObjectName("rowTitle")
        root.addWidget(self.lbl_drive)

        self.capacity = CapacityBar()
        root.addSpacing(8)
        root.addWidget(self.capacity)

        self.lbl_space = QLabel("")
        self.lbl_space.setObjectName("rowMeta")
        root.addSpacing(6)
        root.addWidget(self.lbl_space)

        # What the transfers in flight are still going to take. Shown only
        # while there are any, so the summary stays one line the rest of the time.
        self.lbl_reserved = QLabel("")
        self.lbl_reserved.setObjectName("rowMeta")
        self.lbl_reserved.setWordWrap(True)
        self.lbl_reserved.hide()
        root.addWidget(self.lbl_reserved)

        # Why the drive could not be ejected, until that is tried again.
        self.lbl_problem = QLabel("")
        self.lbl_problem.setObjectName("errorText")
        self.lbl_problem.setWordWrap(True)
        self.lbl_problem.hide()
        root.addSpacing(6)
        root.addWidget(self.lbl_problem)

        root.addSpacing(6)
        drive_row = QHBoxLayout()
        drive_row.setContentsMargins(0, 0, 0, 0)
        drive_row.setSpacing(8)
        self.btn_change = make_button("Change Drive", "ghost", self.change_drive.emit)
        drive_row.addWidget(self.btn_change, 1)
        self.btn_eject = make_button("Eject", "ghost", self.eject.emit)
        self.btn_eject.hide()
        drive_row.addWidget(self.btn_eject)
        root.addLayout(drive_row)

        root.addSpacing(10)
        theme_row = QHBoxLayout()
        theme_row.setContentsMargins(0, 0, 0, 0)
        theme_row.setSpacing(8)
        self.theme_btn = ThemeButton()
        theme_row.addWidget(self.theme_btn)
        self.options = OptionsButton()
        theme_row.addWidget(self.options)
        theme_row.addStretch()
        root.addLayout(theme_row)

    # -- public API -------------------------------------------------------

    def select(self, key: str):
        btn = self._buttons.get(key)
        if btn:
            btn.setChecked(True)

    def offer(self, key: str, offered: bool):
        self._buttons[key].setHidden(not offered)

    def offers(self, key: str) -> bool:
        return not self._buttons[key].isHidden()

    def set_connected(self, connected: bool):
        """Without its drive there is no page to go to, only another drive."""
        for btn in self._buttons.values():
            btn.setEnabled(connected)
        if not connected:
            self.capacity.hide()
            self.lbl_reserved.hide()
            self.lbl_problem.hide()
            self.downloads.hide()
            self.lbl_space.setText("Not connected")

    def set_eject(self, offered: bool, busy: bool = False):
        """Offer to eject the drive, which has to wait while it is `busy`."""
        self.btn_eject.setVisible(offered)
        self.btn_eject.setEnabled(not busy)
        self.btn_eject.setToolTip(
            "Not while something is being written to it" if busy
            else "Let go of the drive, so that it can be unplugged")

    def set_ejecting(self, ejecting: bool, problem: str = ""):
        """Nothing else can be done with the drive meanwhile. `problem` is
        what kept it from being ejected."""
        for btn in (self.btn_change, self.btn_eject, *self._buttons.values()):
            btn.setEnabled(not ejecting)
        self.btn_eject.setText("Ejecting…" if ejecting else "Eject")
        self.lbl_problem.setText(problem)
        self.lbl_problem.setVisible(bool(problem))

    def set_drive(self, path: str, free_gb: float = 0.0, total_gb: float = 0.0,
                  reserved_gb: float = 0.0):
        """`reserved_gb` is what running downloads have still to write: it
        is shown as spoken for, and the free figure is what is left after it."""
        self.lbl_drive.setFullText(path or "No drive")
        if total_gb > 0:
            used = total_gb - free_gb
            reserved = max(0.0, min(reserved_gb, free_gb))
            self.capacity.set_used_fraction(used / total_gb, reserved / total_gb)
            left = free_gb - reserved
            self.lbl_space.setText(f"{left:.1f} GB free of {total_gb:.0f} GB")
            worth_saying = reserved >= 0.05         # of less it would say 0.0 GB
            self.lbl_reserved.setText(
                f"{reserved:.1f} GB reserved for downloads" if worth_saying else "")
            self.lbl_reserved.setVisible(worth_saying)
            self.capacity.show()
        else:
            self.capacity.hide()
            self.lbl_space.setText("")
            self.lbl_reserved.hide()
