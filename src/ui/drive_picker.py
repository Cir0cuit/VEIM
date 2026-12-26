"""Startup drive selection.

Rebuilt as a centred card list: each drive is a real bordered row with a
capacity bar, rather than loose text with a floating "Select Drive" link and a
large dead gap down the middle of the window.
"""
import os
from typing import Callable, List

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QScrollArea,
    QFileDialog, QSizePolicy
)
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QCursor

from src import __version__
from src.core.drive import DriveInfo, DriveDetector
from src.core.logger import log
from src.ui.components import CapacityBar, ElidingLabel, EmptyState, Pill, make_button
from src.ui.theme import ThemeButton
from src.ui.update_button import UpdateCheckButton


def _short(path: str) -> str:
    """"E:" for "E:\\", and a path without its closing slash."""
    return path.rstrip("\\/") or path


def _label_beside(drive: DriveInfo) -> str:
    """The drive's label, unless its path says the same: what is mounted is
    named after it, and a Windows volume without one reports its letter."""
    if _short(drive.label) in (_short(drive.path), os.path.basename(_short(drive.path))):
        return ""
    return drive.label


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


class DriveCard(QFrame):
    """One selectable drive."""

    def __init__(self, drive: DriveInfo, on_select: Callable[[str], None], parent=None):
        super().__init__(parent)
        self.drive = drive
        self.on_select = on_select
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
    """Full-window drive chooser shown before the main UI."""

    def __init__(self, on_drive_selected: Callable[[str], None], parent=None):
        super().__init__(parent)
        self.on_drive_selected = on_drive_selected
        self._build_ui()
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
        root.addLayout(topbar)

        # One width, so cards neither stretch across a wide window nor change
        # with the longest path among them.
        centre = QHBoxLayout()
        centre.addStretch(1)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        holder = QWidget()
        holder.setFixedWidth(600)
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

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.list_host = QWidget()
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

    def showEvent(self, event):
        super().showEvent(event)
        # Not the update button in the corner, whose focus ring would read as
        # the thing this screen is asking for.
        self.scroll.setFocus()

    # -- data ------------------------------------------------------------

    def refresh(self):
        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

        try:
            drives: List[DriveInfo] = DriveDetector.get_drives()
        except Exception as e:
            log.error(f"Drive detection failed: {e}")
            drives = []

        if not drives:
            self.list_layout.insertWidget(0, EmptyState(
                "No removable drives found",
                "Plug in your Ventoy USB drive and choose Refresh, "
                "or browse to a folder directly.",
                "Browse Folder…",
                self._browse,
            ))
            return

        for drive in drives:
            self.list_layout.insertWidget(
                self.list_layout.count() - 1,
                DriveCard(drive, self.on_drive_selected),
            )

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "Select Ventoy drive or folder")
        if path:
            self.on_drive_selected(path)
