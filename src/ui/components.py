"""Shared presentational widgets.

Everything here draws itself from the active theme's tokens and carries an
objectName the global stylesheet targets, so no view needs its own CSS.
"""
import contextlib
import html
import math
from typing import Callable, Iterable, List, Optional

from PySide6.QtWidgets import (
    QWidget, QFrame, QLabel, QPushButton, QComboBox, QListView, QHBoxLayout,
    QVBoxLayout, QMenu, QMessageBox, QScrollArea, QSizePolicy, QLayout, QProgressBar,
    QToolTip, QDialog, QStyle, QStyleOptionComboBox, QStylePainter,
)
from PySide6.QtCore import (
    QEvent, QMetaMethod, QObject, Qt, QSize, QRect, QRectF, QPoint, QPointF, Signal
)
from PySide6.QtGui import (
    QBrush, QColor, QCursor, QFont, QFontMetrics, QIcon, QKeySequence, QPainter, QPainterPath, QPalette,
    QPen, QPixmap
)

from src.core import browser
from src.core.downloader import CopyTask, DownloadTask
from src.ui.theme import theme_manager


def time_left(seconds: Optional[float]) -> str:
    """"12 min left", "" when it cannot be told. In minutes: a download of
    gigabytes is not known to the second, and seconds only churn."""
    if seconds is None:
        return ""
    if seconds < 60:
        return "less than a minute left"
    minutes = math.ceil(seconds / 60)
    if minutes < 60:
        return f"{minutes} min left"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min left" if minutes else f"{hours} h left"


def amount(done: int, total: int = 0) -> str:
    """"3.1 of 4.9 GB", or what has arrived alone when the size is unknown."""
    gb = 1024 ** 3
    unit, name, digits = (gb, "GB", 1) if max(done, total) >= gb else (1024 ** 2, "MB", 0)
    if total <= 0:
        return f"{done / unit:.{digits}f} {name}"
    return f"{done / unit:.{digits}f} of {total / unit:.{digits}f} {name}"


# What a row says during a phase that names itself only by its code.
PHASE_TEXT = {
    "verifying": "Verifying",
    "unpacking": "Unpacking",
    "flushing": "Finishing writing to the drive",
}


# How long a mirror sends nothing before a row says so. A transfer reports only
# what arrives, and the last speed stood there for as long as the silence did.
STALLED_SECONDS = 5


def is_stalled(task: DownloadTask) -> bool:
    return getattr(task, "stalled_seconds", 0) > STALLED_SECONDS


def show_progress(bar: QProgressBar, meta: QLabel, task: DownloadTask,
                  lead: str = "Downloading"):
    """Put a transfer on a row: fill the bar and state the numbers in `meta`.

    A transfer reports progress only while bytes arrive, or with a note when
    it is between attempts - so this always says what is happening, and
    "Starting…" is left to the row before the first report. What cannot be
    known is said to be unknown: that the server sent no size, rather than no
    percentage at all, which read as if nothing were downloading. A small
    window cuts the end off, so what matters least stands there.

    Once every byte is here the file is still checked, unpacked or written
    out, which takes minutes on a slow stick. The bar then follows that phase:
    left on the last percentage it looked hung.
    """
    if isinstance(task, CopyTask):
        lead = "Copying"            # also where nothing else needs saying
    phase = getattr(task, "phase", "")
    overall = getattr(task, "overall", None)
    if overall is not None:
        # Several steps, one bar: started again for each, it looked as if the
        # image were downloaded a second time.
        pct = int(overall * 100)
        bar.setRange(0, 100)
        bar.setValue(pct)
        size = "" if phase or not task.total_bytes else amount(task.downloaded_bytes, task.total_bytes)
        speed = f"{task.speed_mbps:.1f} MB/s" if task.speed_mbps > 0 and not phase else ""
        waiting = "" if phase else task.note or (
            "Waiting for the mirror…" if is_stalled(task) else "")
        bits = [waiting or f"{task.step}: {task.doing}", f"{pct}%", size, "" if waiting else speed]
        meta.setText("  ·  ".join(b for b in bits if b))
        return
    if phase:
        text = task.note or PHASE_TEXT.get(phase, "Finishing")
        fraction = getattr(task, "phase_fraction", None)
        if fraction is None:
            bar.setRange(0, 0)
        else:
            pct = int(max(0.0, min(1.0, fraction)) * 100)
            bar.setRange(0, 100)
            bar.setValue(pct)
            if "%" not in text:
                text = f"{text}  ·  {pct}%"
        meta.setText(text)
        return

    size = amount(task.downloaded_bytes, task.total_bytes)
    speed = f"{task.speed_mbps:.1f} MB/s" if task.speed_mbps > 0 else ""
    if task.total_bytes > 0:
        pct = int(task.downloaded_bytes / task.total_bytes * 100)
        bar.setRange(0, 100)
        bar.setValue(pct)
        # The percentage is its own bit: glued to a lead that ends in a version
        # ("Updating to 2026.10.06 45%") it reads as part of the version.
        bits = [lead, f"{pct}%", time_left(task.eta_seconds or None), size, speed]
    else:
        # Unknown total: an indeterminate bar rather than a fake 0%.
        bar.setRange(0, 0)
        bits = [lead, size, speed, "size unknown"]
    note = task.note or ("Waiting for the mirror…" if is_stalled(task) else "")
    if note:
        # Between attempts: what is being waited for, not a speed of 0.
        bits = [note, size]
    meta.setText("  ·  ".join(b for b in bits if b))


class _NoSelectionOnHover(QObject):
    """Keeps a combo popup's selection where it was while the pointer moves.

    Fusion moves the selection - which marks the edition chosen now - along
    with the pointer, so the mark wandered off it and the hover was the
    selection's faint shade. The hover gets its own look instead
    (::item:hover, driven by hover events, which pass), and the current
    edition keeps its mark.

    A filter rather than a QProxyStyle overriding styleHint(), which Qt asks
    constantly. That made a fault of PySide6 6.12.0 on Linux show soonest:
    every call that returned None dropped a reference to it, and on Python
    before 3.12, where None is not immortal, the process ended with "Fatal
    Python error: deallocating None". 6.12.1 fixed it.
    """

    def eventFilter(self, watched, event):
        return (event.type() == QEvent.Type.MouseMove
                and event.buttons() == Qt.MouseButton.NoButton)


def _check_icon(colour: str, size: int) -> QIcon:
    """A check mark in `colour`, in every state an item can be drawn in."""
    icon = QIcon()
    for ratio in (1, 2, 3):
        pixmap = QPixmap(size * ratio, size * ratio)
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(colour), size / 7, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline([QPointF(size * x, size * y)
                        for x, y in ((0.16, 0.54), (0.40, 0.78), (0.84, 0.26))])
        p.end()
        # Selected too: an icon without that state is tinted by the style.
        icon.addPixmap(pixmap, QIcon.Mode.Normal)
        icon.addPixmap(pixmap, QIcon.Mode.Selected)
    return icon


class FlavorCombo(QComboBox):
    """Combo box whose dropdown shows every option at once, in a single box.

    Two things had to be undone. Qt wraps the list in a container frame that
    paints its own opaque background, so putting the border and rounded corners
    on the list left the container showing through as a dark square halo; the
    container cannot be made transparent (WA_TranslucentBackground is accepted
    and reported as set, but it still paints opaquely - checked by opening a
    popup over a magenta backdrop). So the container draws the frame and the
    list draws only its items, which is also what stops the two nesting into a
    visible box-in-a-box.

    Setting an explicit QListView also matters for looks rather than only for
    behaviour: the stylesheet's `QComboBox QAbstractItemView::item` rules do
    not reach the view Qt builds by default, so rows came out at the unstyled
    25px instead of the 44px the padding asks for. The menu-style popup is
    turned off (combobox-popup: 0), and _NoSelectionOnHover keeps the
    selection still under the pointer.

    This is a plain QComboBox underneath, and deliberately so - but it is drawn
    by the stylesheet, not by the platform. A widget under a stylesheet is
    painted by QStyleSheetStyle, so a natively drawn dropdown and an
    eight-theme palette are mutually exclusive for the same widget.
    """

    MARK = 14       # size of the check mark on an installed edition

    def __init__(self, parent=None):
        super().__init__(parent)
        # First: changeEvent() reads these, and styling below calls it.
        self._installed: set = set()
        self._mark_colour = ""
        view = QListView()
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setUniformItemSizes(True)
        # The item under the pointer answers it: without mouse tracking the
        # stylesheet's ::item:hover never fires, and the list looked inert
        # until clicked. A pointer cursor says the same as on every button.
        view.setMouseTracking(True)
        view.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover)
        view.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        # A plain list, not a menu-style popup: Qt's container then builds no
        # scrollers above and below the list, which scroll it on hover and
        # appear when the popup gets capped - wrong for at most seven flavors.
        # When the list will not fit below, Qt moves it instead. Set here, on
        # the combo, because setView() builds the container now, before the
        # window's stylesheet reaches this widget.
        self.setStyleSheet("QComboBox { combobox-popup: 0; }")
        self.setView(view)
        # After setView(): the container's own filter, which moves the
        # selection, was installed there, and the newest filter runs first.
        self._hover_filter = _NoSelectionOnHover(self)
        view.viewport().installEventFilter(self._hover_filter)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setIconSize(QSize(self.MARK, self.MARK))
        # Not the wheel's focus, which came before the event ignored below:
        # the next key typed then changed the edition.
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event):
        # Left to the list the combo sits in. Scrolling past a selector used
        # to change its edition, which the next Download then fetched.
        event.ignore()

    def changeEvent(self, event):
        super().changeEvent(event)
        # The mark is a picture in the theme's colour, so a new theme needs
        # a new one.
        if (event.type() == QEvent.Type.StyleChange and self._installed
                and theme_manager.current.success_fg != self._mark_colour):
            self._draw_marks()

    def set_installed(self, flavor_ids):
        """Give the items with these ids as their data a check mark."""
        installed = set(flavor_ids)
        if installed != self._installed:
            self._installed = installed
            self._draw_marks()

    def set_editions(self, flavors):
        """List these editions in place of the ones before."""
        self.clear()
        for f in flavors:
            self.addItem(f.name, f.id)
        self._draw_marks()

    def _draw_marks(self):
        self._mark_colour = theme_manager.current.success_fg
        mark = _check_icon(self._mark_colour, self.MARK)
        # An empty picture beside the others, so that the names line up.
        blank = QIcon()
        if self._installed:
            pixmap = QPixmap(self.MARK, self.MARK)
            pixmap.fill(Qt.GlobalColor.transparent)
            blank = QIcon(pixmap)
        for i in range(self.count()):
            self.setItemIcon(i, mark if self.itemData(i) in self._installed else blank)

    def paintEvent(self, event):
        # As QComboBox paints itself, less the current item's picture: that
        # belongs to the list, and closed it would mostly be an empty gap.
        p = QStylePainter(self)
        p.setPen(self.palette().color(QPalette.ColorRole.Text))
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        option.currentIcon = QIcon()
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
        p.end()

    def showPopup(self):
        # Every entry is shown; a dropdown that scrolls hides options behind
        # an interaction.
        self.setMaxVisibleItems(max(1, self.count()))

        colors = theme_manager.current
        container = self.view().window()
        # Target the container by name: a bare "QFrame" also matches the
        # QListView inside it, which then draws its own border inside the
        # container's - the double box.
        container.setObjectName("comboPopup")
        # Styled before Qt sizes the popup, so the border is part of the height
        # it computes. Styled after, the border took 2px from a list sized to
        # fit its rows exactly, and the list scrolled by a whole row to an empty
        # line (Linux, where the container has no frame of its own).
        container.setStyleSheet(
            "QFrame#comboPopup {"
            f"  background-color: {colors.bg_card};"
            f"  border: 1px solid {colors.border_focus};"
            "}"
        )
        super().showPopup()


class FlowLayout(QLayout):
    """Left-to-right layout that wraps onto a new line when it runs out of room.

    Qt ships no wrapping layout, so a row of category chips in a QHBoxLayout
    simply overflowed its viewport: at the app's minimum window width the chips
    needed 866px and had 632px, and the last two were cut off at the edge.
    This follows Qt's own FlowLayout example.
    """

    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 8,
                 v_spacing: int = 8):
        super().__init__(parent)
        self._items: list = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    # -- QLayout plumbing -------------------------------------------------

    def addItem(self, item):
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    # -- wrapping ---------------------------------------------------------

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect):
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(),
                            margins.top() + margins.bottom())

    def _arrange(self, rect: QRect, apply: bool) -> int:
        """Place items across as many lines as needed; return the total height."""
        margins = self.contentsMargins()
        left = rect.x() + margins.left()
        right = rect.right() - margins.right()
        x, y = left, rect.y() + margins.top()
        line_height = 0

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width()
            if next_x > right and line_height > 0:
                # Does not fit on this line - start another.
                x = left
                y += line_height + self._v_spacing
                next_x = x + hint.width()
                line_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x + self._h_spacing
            line_height = max(line_height, hint.height())

        return (y + line_height) - rect.y() + margins.bottom()


class ElidingLabel(QLabel):
    """A label that truncates to whatever width it is actually given.

    It replaced a helper that elided once, at a width given up front, measuring
    with the font the label carried at call time - which is the application
    default, not the larger one the stylesheet applies on polish. The result
    was a drive path that overflowed its container and was clipped mid-glyph.
    Re-eliding on resize uses the real width and the real font instead of
    guessing both.
    """

    changed = Signal()

    def __init__(self, text: str = "", mode=Qt.TextElideMode.ElideMiddle, parent=None):
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setFullText(text)

    def setFullText(self, text: str):
        self._full = text or ""
        self.setToolTip(self._full)
        # What is read aloud is the whole text, not what there was room for.
        self.setAccessibleName(self._full)
        self._relayout()
        self.changed.emit()

    def fullText(self) -> str:
        return self._full

    def setText(self, text: str):
        """Drop-in for QLabel.setText, so a Row's title can be one of these."""
        self.setFullText(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self):
        width = max(0, self.width() - 2)
        if width <= 0:
            super().setText(self._full)
            return
        # Line by line, for a text that has more than one.
        super().setText("\n".join(self.fontMetrics().elidedText(line, self._mode, width)
                                  for line in self._full.split("\n")))


class StatusLine(ElidingLabel):
    """A row's muted line: elided, or a wrapped paragraph.

    Progress changes twice a second and stays on one line. A reason for a
    failure is read once and must be readable whole, so setWordWrap(True)
    shows all of it. Neither asks for a width: one long message used to make
    the list wider than its page, with every row's buttons out of reach.

    text() is the whole text. The tooltip is `hint`, after the text itself
    where that is cut.
    """

    def __init__(self, text: str = "", parent=None):
        self.hint = ""
        super().__init__(text, Qt.TextElideMode.ElideRight, parent)

    def setElideMode(self, mode: Qt.TextElideMode):
        """Where a line too long is cut: a path keeps both its ends."""
        self._mode = mode
        self._relayout()

    def text(self) -> str:
        return self._full

    def setWordWrap(self, on: bool):
        super().setWordWrap(on)
        self._relayout()

    def _relayout(self):
        if self.wordWrap():
            QLabel.setText(self, self._full)
        else:
            super()._relayout()
        cut = QLabel.text(self) != self._full
        self.setToolTip("\n".join(t for t in (self._full if cut else "", self.hint) if t))


class IconChip(QLabel):
    """A distro logo on a rounded backdrop.

    Upstream logos are wildly inconsistent - Tails ships a baked white
    background, TUXEDO is black-on-transparent - so drawing them straight onto
    a dark card makes some invisible and others look like pasted stickers. A
    constant chip behind every icon normalises them.
    """

    # Fraction of the chip the logo occupies. The remainder reads as padding.
    FILL = 0.76

    def __init__(self, size: int = 44, parent=None):
        super().__init__(parent)
        self.setObjectName("iconChip")
        self._size = size
        self.setFixedSize(size, size)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setScaledContents(False)

    def set_backdrop(self, needs_plate: bool):
        """Pick the chip surface: themed by default, a light plate if required.

        Only a logo that is almost entirely dark gets the plate - see
        IconManager.needs_light_backdrop.
        """
        restyle(self, "iconChipPlate" if needs_plate else "iconChip")

    def set_icon(self, pixmap: Optional[QPixmap]):
        if pixmap is None or pixmap.isNull():
            self.clear()
            return

        # QPixmap.scaled() works in DEVICE pixels and carries the source's
        # devicePixelRatio onto the result, so a logical size comes out half
        # size on a 2x pixmap. Scale in device pixels, then restore the ratio.
        dpr = pixmap.devicePixelRatio() or 1.0
        inner = int(round(self._size * self.FILL * dpr))

        scaled = pixmap.scaled(
            inner, inner,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(dpr)
        self.setPixmap(scaled)

    def set_distro(self, key: str):
        """Load a distro's logo and choose the chip surface that suits it."""
        from src.core.icons import icon_manager
        self.set_backdrop(icon_manager.needs_light_backdrop(key))
        self.set_icon(icon_manager.get_pixmap(key, self._size))


class Pill(QLabel):
    """Small status badge. `tone` picks the stylesheet variant."""

    TONES = {"neutral": "statusPill", "ok": "okPill", "warn": "warnPill",
             "accent": "accentPill"}

    def __init__(self, text: str = "", tone: str = "neutral", parent=None):
        super().__init__(text, parent)
        self.set_tone(tone)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set_tone(self, tone: str):
        restyle(self, self.TONES.get(tone, "statusPill"))


class CapacityBar(QWidget):
    """Horizontal used/free indicator for a drive.

    A second, muted segment after the used one is space that downloads in
    flight are going to take: not used yet, not free either.
    """

    def __init__(self, height: int = 6, parent=None):
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._track = QFrame(self)
        self._track.setObjectName("capacityTrack")
        # Drawn first, so the used fill sits on top of it: the two together
        # read as one bar with a paler tail.
        self._reserved = QFrame(self._track)
        self._reserved.setObjectName("capacityReserved")
        self._reserved.hide()
        self._fill = QFrame(self._track)
        self._fill.setObjectName("capacityFill")
        self._ratio = 0.0
        self._reserved_ratio = 0.0

    def set_used_fraction(self, fraction: float, reserved: float = 0.0):
        self._ratio = max(0.0, min(1.0, fraction))
        self._reserved_ratio = max(0.0, min(1.0 - self._ratio, reserved))
        # Near-full drives read as a warning rather than "more blue is better".
        committed = self._ratio + self._reserved_ratio
        restyle(self._fill, "capacityFillWarn" if committed > 0.9 else "capacityFill")
        self._reserved.setVisible(self._reserved_ratio > 0)
        spoken = f"{self._ratio:.0%} of the drive used"
        if self._reserved_ratio > 0:
            spoken += f", {self._reserved_ratio:.0%} reserved for downloads"
        self.setAccessibleName(spoken)
        self._relayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self):
        width, height = self.width(), self.height()
        self._track.setGeometry(0, 0, width, height)
        self._fill.setGeometry(0, 0, int(width * self._ratio), height)
        self._reserved.setGeometry(
            0, 0, int(width * (self._ratio + self._reserved_ratio)), height)


def _gb_text(gb: float) -> str:
    return f"{gb:.1f} GB" if gb >= 1 else f"{gb * 1024:.0f} MB"


def _hue_distance(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


class DriveMap(QWidget):
    """The drive to scale, left to right: each managed ISO as a block the size
    of its file, the images VEIM leaves alone, everything else on the drive,
    the downloads in flight (what they have written, then what they still
    need), then free space.

    Each ISO's block takes the hue of its logo. Pointing at a block names it,
    and pointing at a row outlines that row's block. `clicked` carries the
    ident of the ISO whose block was pressed.
    """

    clicked = Signal(str)

    BAR = 24
    GAP = 2
    LEGEND_GAP = 10
    SWATCH = 10
    WRITTEN = "Downloaded so far"
    RESERVED = "Reserved for downloads"
    UNMANAGED = "Not managed by VEIM"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("driveMap")
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._isos: list = []           # (ident, distro key, name, bytes), in row order
        self._total = self._free = self._reserved = self._written = 0.0
        self._unmanaged = 0.0           # GB of images VEIM does not manage
        self._blocks: list = []         # (QRectF, tooltip) as last painted
        self._hovered = -1              # block under the pointer
        self._marked = None             # ident of the ISO whose row is under it
        self._pressed = -1              # block the mouse button went down on
        self.setAccessibleName("Drive map")
        self.hide()

    # -- data -------------------------------------------------------------

    def set_isos(self, isos):
        """(ident, distro key, name, size in bytes) for each managed ISO."""
        self._isos = list(isos)
        self._changed()

    def set_unmanaged(self, size_bytes: int):
        """Bytes of bootable images VEIM does not manage."""
        self._unmanaged = size_bytes / (1024 ** 3)
        self._changed()

    def set_drive(self, total_gb: float, free_gb: float, reserved_gb: float = 0.0,
                  written_gb: float = 0.0):
        """`reserved_gb` is what downloads in flight still have to write, and
        `written_gb` what they already have: used space, but no ISO yet."""
        self._total, self._free = total_gb, free_gb
        self._reserved = max(0.0, min(reserved_gb, free_gb))
        self._written = max(0.0, written_gb)
        self.setVisible(total_gb > 0)
        self._changed()

    def _changed(self):
        """Repaint, and say in words what the picture and its legend show."""
        labels = [label for _, label in self._legend(self.parts())]
        free, of = self._free_text()
        self.setAccessibleDescription(", ".join([*labels, free + of]))
        self.update()

    def mark(self, ident):
        """Outline one ISO's block, or none."""
        self._marked = ident
        self.update()

    def parts(self) -> list:
        """(name, GB, colour) of each block, left to right. Free space is what
        the blocks leave of the bar; `colour` None is drawn hatched."""
        from src.core.icons import icon_manager

        c = theme_manager.current
        base, alternate = (0.56, 0.70) if c.mode == "Dark" else (0.46, 0.34)
        parts = []
        previous, lightness = None, base
        for _, key, name, size in self._isos:
            hue = icon_manager.brand_hue(key)
            if hue is None:
                # Brighter than the other files' grey, so it is not read as them.
                colour = QColor(c.text_secondary)
            else:
                # Two blues side by side would read as one block.
                near = previous is not None and _hue_distance(hue, previous) < 25
                lightness = (alternate if lightness == base else base) if near else base
                colour = QColor.fromHslF(hue / 360, 0.55, lightness)
            previous = hue
            parts.append((name, size / (1024 ** 3), colour))

        if self._unmanaged > 0:
            parts.append((self.UNMANAGED, self._unmanaged, QColor(c.unmanaged)))
        known = sum(gb for _, gb, _ in parts)
        other = max(0.0, self._total - self._free - known - self._written)
        if other > 0:
            neutral = QColor(c.text_muted)
            neutral.setAlphaF(0.4)
            parts.append(("Other files", other, neutral))
        if self._written > 0:
            written = QColor(c.accent)
            written.setAlphaF(0.6)
            parts.append((self.WRITTEN, self._written, written))
        if self._reserved > 0:
            parts.append((self.RESERVED, self._reserved, None))
        return parts

    # -- geometry ---------------------------------------------------------

    def sizeHint(self) -> QSize:
        return QSize(400, self.BAR + self.LEGEND_GAP + self.fontMetrics().height() + 2)

    def minimumSizeHint(self) -> QSize:
        return QSize(120, self.sizeHint().height())

    # -- painting ---------------------------------------------------------

    def paintEvent(self, event):
        c = theme_manager.current
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = self.width()
        bar = QRectF(0.5, 0.5, width - 1, self.BAR - 1)

        # An empty well is the whole drive; whatever no block covers is free.
        outline = QPainterPath()
        outline.addRoundedRect(bar, 6, 6)
        p.fillPath(outline, QColor(c.bg_input))
        p.setClipPath(outline)

        parts = self.parts()
        marked = next((i for i, iso in enumerate(self._isos) if iso[0] == self._marked), -1)
        self._blocks = []
        scale = width / self._total if self._total > 0 else 0
        x = 0.0
        for index, (name, gb, colour) in enumerate(parts):
            # Never narrower than a sliver: a small ISO still has to be seen.
            w = max(3.0, gb * scale)
            rect = QRectF(x, 0, max(1.0, w - self.GAP), self.BAR)
            if colour is None:
                self._paint_reserved(p, rect, c)
            else:
                p.fillRect(rect, colour)
            if index in (self._hovered, marked):
                p.setPen(QPen(QColor(c.text_primary), 2))
                p.drawRect(rect.adjusted(1, 1, -1, -1))
            self._blocks.append((rect, f"{name}, {_gb_text(gb)}"))
            x += w

        p.setClipping(False)
        p.setPen(QPen(QColor(c.border), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(outline)

        self._paint_legend(p, c, parts)
        p.end()

    @staticmethod
    def _paint_reserved(p: QPainter, rect: QRectF, c):
        """Hatched: not written yet, but no longer free either."""
        tint = QColor(c.accent)
        tint.setAlphaF(0.25)
        p.fillRect(rect, tint)
        p.fillRect(rect, QBrush(QColor(c.accent_fg), Qt.BrushStyle.BDiagPattern))

    def _legend(self, parts) -> list:
        """(swatch colours, label) for each kind of block there is."""
        count = len(self._isos)
        items = []
        if count:
            isos_gb = sum(gb for _, gb, _ in parts[:count])
            plural = "ISO" if count == 1 else "ISOs"
            items.append(([colour for _, _, colour in parts[:min(count, 3)]],
                          f"{_gb_text(isos_gb)} in {count} {plural}"))
        for name, gb, colour in parts[count:]:
            if name == self.UNMANAGED:
                items.append(([colour], f"Not managed {_gb_text(gb)}"))
            elif name == "Other files":
                items.append(([colour], f"Other files {_gb_text(gb)}"))
        in_flight = self._written + self._reserved
        if in_flight > 0:
            items.append(([None], f"Downloads {_gb_text(in_flight)}"))
        return items

    def _free_text(self) -> tuple:
        """How much room is left, the question the map is here to answer."""
        return (f"{_gb_text(self._free - self._reserved)} free",
                f" of {self._total:.0f} GB")

    def _paint_legend(self, p: QPainter, c, parts):
        metrics = self.fontMetrics()
        baseline = self.BAR + self.LEGEND_GAP + metrics.ascent()
        mid = self.BAR + self.LEGEND_GAP + metrics.height() / 2

        items = self._legend(parts)
        free_text, of_text = self._free_text()
        bold = QFont(self.font())
        bold.setWeight(QFont.Weight.DemiBold)
        of_x = self.width() - metrics.horizontalAdvance(of_text)
        free_x = of_x - QFontMetrics(bold).horizontalAdvance(free_text)
        p.setPen(QColor(c.text_secondary))
        p.drawText(QPointF(of_x, baseline), of_text)
        p.setFont(bold)
        p.setPen(QColor(c.text_primary))
        p.drawText(QPointF(free_x, baseline), free_text)
        p.setFont(self.font())

        p.setPen(QColor(c.text_secondary))
        x = 0.0
        for colours, label in items:
            span = self.SWATCH + 6 + metrics.horizontalAdvance(label)
            if x + span > free_x - 16:
                break           # a narrow window keeps the free figure over these
            self._paint_swatch(p, QRectF(x, mid - self.SWATCH / 2, self.SWATCH, self.SWATCH),
                               colours, c)
            p.drawText(QPointF(x + self.SWATCH + 6, baseline), label)
            x += span + 18

    def _paint_swatch(self, p: QPainter, rect: QRectF, colours, c):
        path = QPainterPath()
        path.addRoundedRect(rect, 2, 2)
        p.save()
        p.setClipPath(path)
        if colours == [None]:
            self._paint_reserved(p, rect, c)
        else:
            # A stripe per colour: the ISOs are several hues, not one.
            step = rect.width() / len(colours)
            for i, colour in enumerate(colours):
                p.fillRect(QRectF(rect.x() + i * step, rect.y(), step + 0.5, rect.height()),
                           colour)
        p.restore()

    # -- pointer ----------------------------------------------------------

    def _block_at(self, pos: QPointF) -> int:
        return next((i for i, (rect, _) in enumerate(self._blocks)
                     if rect.adjusted(0, 0, self.GAP, 0).contains(pos)), -1)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._block_at(event.position())

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pressed, self._pressed = self._pressed, -1
        # The ISOs come first among the blocks, in the order they were given.
        if 0 <= pressed < len(self._isos) and self._block_at(event.position()) == pressed:
            self.clicked.emit(self._isos[pressed][0])

    def mouseMoveEvent(self, event):
        hovered = self._block_at(event.position())
        if hovered != self._hovered:
            self._hovered = hovered
            # A hand only where a click does something.
            if (0 <= hovered < len(self._isos)
                    and self.isSignalConnected(QMetaMethod.fromSignal(self.clicked))):
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.unsetCursor()
            self.update()
        if hovered >= 0:
            QToolTip.showText(event.globalPosition().toPoint(), self._blocks[hovered][1], self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, event):
        self._hovered = -1
        self.update()
        super().leaveEvent(event)


BUTTON_OBJECT_NAMES = {
    "primary": "primaryBtn", "tonal": "tonalBtn",
    "download-x86_64": "downloadX86", "download-arm64": "downloadArm", "ghost": "ghostBtn",
    "quiet": "quietBtn", "danger": "quietDanger", "subtle-danger": "subtleDanger",
}


class Button(QPushButton):
    """A push button that says what it acts on, and that Return presses.

    A list repeats "Download" once per row, which is all a screen reader heard.
    `subject` follows the label in the accessible name, also after the label
    has changed ("Cancel Debian Net Install"). `spoken` is the label of a
    button that shows a picture instead.
    """

    def __init__(self, text: str = "", parent=None, spoken: str = ""):
        super().__init__(text, parent)
        self._subject, self._spoken = "", spoken
        if spoken:
            self.setAccessibleName(spoken)

    def setText(self, text: str):
        super().setText(text)
        self._name()

    def set_subject(self, subject: str):
        self._subject = subject
        self._name()

    def _name(self):
        self.setAccessibleName(f"{(self._spoken or self.text()).rstrip('…')} {self._subject}"
                               if self._subject else self._spoken)

    def keyPressEvent(self, event):
        # Space alone pressed a button outside a dialog. In one, Return
        # belongs to the dialog's default button.
        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and not isinstance(self.window(), QDialog)):
            # Once however long it is held, as Space does: Download becomes
            # Cancel under the finger.
            if not event.isAutoRepeat():
                self.click()
            return
        super().keyPressEvent(event)


def make_button(text: str, kind: str = "ghost", on_click: Optional[Callable] = None,
                parent=None) -> QPushButton:
    """Create a themed button.

    kind: "primary" | "tonal" | "ghost" | "quiet" | "danger" | "subtle-danger"
    """
    btn = Button(text, parent)
    btn.setObjectName(BUTTON_OBJECT_NAMES.get(kind, "ghostBtn"))
    _dress(btn)
    if on_click:
        btn.clicked.connect(on_click)
    return btn


def _dress(btn: QPushButton):
    btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
    btn.setMinimumHeight(34)
    # Reachable with Tab, but a click leaves no focus ring behind.
    btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)


class MoreButton(Button):
    """Three dots, for what is not worth a button of its own. The menu is
    built each time, by `build`: what can be done changes with the row."""

    WIDTH = 30

    def __init__(self, build: Callable[[], QMenu], bordered: bool = False, parent=None):
        super().__init__("", parent, spoken="More")
        _dress(self)
        self.setObjectName("moreGhostBtn" if bordered else "moreBtn")
        self.setFixedWidth(34 if bordered else self.WIDTH)
        self.setToolTip("More")
        self._build = build
        self.clicked.connect(self._open)

    def _open(self):
        menu = self._build()
        # In line with the button's right edge: from its left, the menu would
        # hang out of the window.
        corner = self.mapToGlobal(self.rect().bottomRight())
        pop_up(menu, corner + QPoint(1 - menu.sizeHint().width(), 4))

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        c = theme_manager.current
        p.setBrush(QColor(c.text_primary if self.underMouse() else c.text_secondary))
        middle = QRectF(self.rect()).center()
        for x in (-5.5, 0, 5.5):
            p.drawEllipse(middle + QPointF(x, 0), 1.7, 1.7)
        p.end()


class CautionButton(Button):
    """A warning triangle, red for an automated installer and yellow for the
    rest. Its text comes up under the pointer, and in a window when pressed."""

    def __init__(self, on_click: Callable[[], None], parent=None):
        super().__init__("", parent, spoken="Warning about")
        _dress(self)
        self.setObjectName("moreBtn")
        self.setFixedWidth(MoreButton.WIDTH)
        self._erases = False
        self.clicked.connect(on_click)

    def show_for(self, caution):
        """Show a core.cautions.Caution; None hides the button."""
        if caution is not None:
            self._erases = caution.erases
            # As rich text, which is what makes a tooltip wrap.
            self.setToolTip(f"<p>{html.escape(caution.text)}</p>")
            self.setAccessibleDescription(caution.text)
            self.update()
        self.setVisible(caution is not None)

    def paintEvent(self, event):
        super().paintEvent(event)
        c = theme_manager.current
        colour = QColor(c.danger if self._erases else c.warning)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        middle = QRectF(self.rect()).center()
        triangle = QPainterPath(middle + QPointF(0, -7))
        triangle.lineTo(middle + QPointF(8, 7))
        triangle.lineTo(middle + QPointF(-8, 7))
        triangle.closeSubpath()
        # The pen in the same colour rounds the corners.
        p.setPen(QPen(colour, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.setBrush(colour)
        p.drawPath(triangle)
        mark = QColor("#ffffff" if colour.lightnessF() < 0.62 and self._erases else "#1b1b1b")
        p.setPen(QPen(mark, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(middle + QPointF(0, -2.4), middle + QPointF(0, 1.8))
        p.drawPoint(middle + QPointF(0, 5))
        p.end()


def with_key(text: str, keys: str) -> str:
    """A tooltip that names the key as this system writes it: "… (Ctrl+R)"."""
    return f"{text} ({QKeySequence(keys).toString(QKeySequence.SequenceFormat.NativeText)})"


def pop_up(menu: QMenu, at: QPoint):
    """Open a menu that was made for this one time."""
    menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    # A press outside only closes it. On the button that opened it, the same
    # press would otherwise open it again.
    menu.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
    menu.popup(at)


class SteadyFocus:
    """Keeps the keyboard where it can do no harm.

    When the button it is on is hidden or disabled, Qt moves it to the next
    one, and beside Check that is Remove: whoever pressed Space once more, for
    lack of an answer, was asked about deleting the ISO. In a `with` block it
    goes to `neutral` instead, and once one of `back` is there again, from
    there back to it.
    """

    def __init__(self, neutral: QWidget, back: Iterable[QWidget] = ()):
        self._neutral = neutral
        self._back = tuple(back)
        self._from: Optional[QWidget] = None

    @contextlib.contextmanager
    def kept(self, within: Iterable[QWidget]):
        """`within` are the buttons that may go away in the block."""
        # The window's own notion of it, which holds while another is in front.
        window = self._neutral.window()
        had = window.focusWidget()
        yield
        now = window.focusWidget()
        if had is not None and had is not now and had in within:
            self._neutral.setFocus()
            self._from = had if had in self._back else None
        elif self._from is not None:
            if now is not self._neutral:
                self._from = None       # the user has gone elsewhere
            elif not self._from.isHidden() and self._from.isEnabled():
                self._from.setFocus()
                self._from = None


def take_away(widget: QWidget, layout: QLayout):
    """Remove a row from its list for good.

    deleteLater() is deferred, and a widget that has only been removed from its
    layout keeps painting at its old geometry until then, so it is hidden as
    well. The keyboard goes to the list, not to a button of the next row.
    """
    focused = widget.window().focusWidget()
    if focused is not None and (focused is widget or widget.isAncestorOf(focused)):
        area = widget.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is not None:
            area.setFocus()
    layout.removeWidget(widget)
    widget.hide()
    widget.deleteLater()


def open_link(url: str, parent=None) -> bool:
    """Open a URL in the user's browser, and say where to go when that fails.

    Every caller is a button whose whole purpose is that link, so a click that
    quietly does nothing is the one outcome worth ruling out: if no browser can
    be started, the address goes on screen where it can be read and copied.
    """
    if browser.open_url(url):
        return True

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle("Open this page")
    box.setText("VEIM could not start a browser on this system.")
    box.setInformativeText(url)
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    box.exec()
    return False


def show_file(path: str, parent=None) -> bool:
    """Show a file in the file manager, and say where it is when that fails."""
    if browser.show_in_folder(path):
        return True
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle("Show in folder")
    box.setText("VEIM could not open a file manager. The file is here:")
    box.setInformativeText(path)
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    box.exec()
    return False


# What a row is at when its Cancel button is pressed: (its label, its look,
# what it does). Red is what deletes something.
WAITING = ("Cancel", "quiet", "Take it out of the line")
RUNNING = ("Cancel", "danger", "Stop, and delete what has arrived")
PAUSED = ("Discard", "danger", "Delete what has arrived so far from the drive")
VERIFYING = ("Cancel", "quiet", "Stop verifying this ISO")
FAILED = ("Dismiss", "quiet", "Hide this. Anything that has arrived stays on the drive, and is "
                              "offered again when you next open it.")


def call_off(button: QPushButton, at: tuple):
    """Dress the button that ends what a row is at."""
    text, kind, tip = at
    button.setText(text)
    button.setToolTip(tip)
    set_button_kind(button, kind)


def restyle(widget: QWidget, name: str):
    """Give a widget that already exists a new objectName, and its styling.

    Re-polishing is the part that matters: a widget the stylesheet has already
    seen keeps its old appearance until the style is told to look at the new
    objectName.
    """
    if widget.objectName() == name:
        return
    widget.setObjectName(name)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def set_button_kind(btn: QPushButton, kind: str):
    """Restyle a button that already exists."""
    restyle(btn, BUTTON_OBJECT_NAMES.get(kind, "ghostBtn"))


class EmptyState(QFrame):
    """Centred 'nothing here yet' panel with a call to action, and one more
    way to go on when there is one."""

    def __init__(self, title: str, body: str, action_text: str = "",
                 on_action: Optional[Callable] = None, parent=None):
        super().__init__(parent)
        self.setObjectName("emptyState")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 44, 40, 44)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.title = QLabel()
        self.title.setObjectName("emptyTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title)

        self.body = QLabel()
        self.body.setObjectName("emptyBody")
        self.body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.setWordWrap(True)
        layout.addWidget(self.body)

        self._on_action: Optional[Callable] = None
        self.btn = make_button("", "primary", lambda: self._on_action and self._on_action())
        self.btn.setMinimumWidth(230)
        # Takes no room, its margin included, while the button is hidden.
        holder = QHBoxLayout()
        holder.setContentsMargins(0, 8, 0, 0)
        holder.addStretch()
        holder.addWidget(self.btn)
        holder.addStretch()
        layout.addLayout(holder)
        self._on_other: Optional[Callable] = None
        self.btn_other = make_button("", "quiet", lambda: self._on_other and self._on_other())
        layout.addWidget(self.btn_other, 0, Qt.AlignmentFlag.AlignHCenter)

        self.set_content(title, body, action_text, on_action)

    def set_content(self, title: str, body: str, action_text: str = "",
                    on_action: Optional[Callable] = None, other_text: str = "",
                    on_other: Optional[Callable] = None):
        self.btn_other.setText(other_text)
        self.btn_other.setVisible(bool(other_text))
        self._on_other = on_other
        self.title.setText(title)
        self.body.setText(body)
        self.btn.setText(action_text)
        self.btn.setVisible(bool(action_text))
        self._on_action = on_action


class Row(QFrame):
    """Base horizontal list row: icon chip, text block, trailing actions.

    Rows are ~72px instead of the previous ~280px cards, so a full catalog is
    scannable instead of showing four entries per screen.

    The title elides rather than claiming its full width: a long filename
    as a title made that row - and with it the whole list - wider than the
    page, and every row's buttons ran off its right edge. The line below
    elides too; with `elide_meta` that is all it can do, otherwise a row may
    have it wrap a message.

    What a row's controls act on is part of their accessible names, taken from
    subject().
    """

    def __init__(self, parent=None, elide_meta: bool = False):
        super().__init__(parent)
        self.setObjectName("row")

        self.layout_main = QHBoxLayout(self)
        self.layout_main.setContentsMargins(14, 12, 14, 12)
        self.layout_main.setSpacing(14)

        self.icon = IconChip(44)
        self.layout_main.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self.text_col = QVBoxLayout()
        self.text_col.setSpacing(3)
        self.text_col.setContentsMargins(0, 0, 0, 0)

        # In the middle, so a filename keeps its extension.
        self.title = ElidingLabel(mode=Qt.TextElideMode.ElideMiddle)
        self.title.setObjectName("rowTitle")
        self.text_col.addWidget(self.title)

        self.meta = (ElidingLabel(mode=Qt.TextElideMode.ElideRight) if elide_meta
                     else StatusLine())
        self.meta.setObjectName("rowMeta")
        self.text_col.addWidget(self.meta)

        self.layout_main.addLayout(self.text_col, 1)

        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        self.layout_main.addLayout(self.actions, 0)

        self.title.changed.connect(self.name_controls)

    def add_action(self, widget: QWidget):
        """Before it is shown or hidden: a widget that is in no window yet
        opens one of its own for a moment, which takes the keyboard away."""
        self.actions.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)

    def buttons(self) -> List[QWidget]:
        """What there is to press, in the order it stands in."""
        widgets = [self.actions.itemAt(i).widget() for i in range(self.actions.count())]
        return [w for w in widgets if w.focusPolicy() != Qt.FocusPolicy.NoFocus]

    # -- accessible names -------------------------------------------------

    def subject(self) -> str:
        """What this row is about, as its controls should call it."""
        return self.title.fullText()

    def name_controls(self):
        subject = self.subject()
        for btn in self.findChildren(Button):
            btn.set_subject(subject)
        for combo in self.findChildren(QComboBox):
            combo.setAccessibleName(f"Edition of {self.title.fullText()}")
        for bar in self.findChildren(QProgressBar):
            bar.setAccessibleName(f"Progress of {subject}")

    def showEvent(self, event):
        super().showEvent(event)
        # Controls added after the title was set.
        self.name_controls()
