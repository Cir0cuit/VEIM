"""Choosing what to download from a list of ISOs saved earlier."""
from dataclasses import dataclass
from typing import Callable, List

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget
)

from src.core.iso_list import Listed
from src.ui.components import Row, StatusLine, make_button, restyle
from src.ui.distro_card import human_size
from src.ui.theme import theme_manager


@dataclass(frozen=True)
class Choice:
    """One edition of the list that the catalog has."""
    listed: Listed
    name: str           # what the catalog calls it now
    here: str = ""      # why it is not to be downloaded, "" when it can be


class TickBox(QCheckBox):
    """A check box in the colours of the theme."""

    SIZE = 20

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.SIZE + 4, self.SIZE + 4)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, event):
        c, on = theme_manager.current, self.isChecked()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(3, 3, self.SIZE - 2, self.SIZE - 2)
        if not self.isEnabled():
            p.setOpacity(0.45)
        edge = c.text_primary if self.hasFocus() else c.accent if on else c.text_muted
        p.setPen(QPen(QColor(edge), 2 if self.hasFocus() else 1.4))
        p.setBrush(QColor(c.accent if on else c.bg_input))
        p.drawRoundedRect(box, 5, 5)
        if on:
            tick = QPainterPath(QPointF(box.left() + 4.4, box.top() + 9.4))
            tick.lineTo(box.left() + 7.8, box.top() + 12.7)
            tick.lineTo(box.left() + 13.6, box.top() + 5.6)
            p.setPen(QPen(QColor(c.accent_text), 2, Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(tick)
        p.end()


class ChoiceRow(Row):
    """One edition with its tick. A click anywhere on the row sets it."""

    def __init__(self, choice: Choice, parent=None):
        super().__init__(parent, elide_meta=True)
        self.choice = choice
        listed = choice.listed
        self.icon.set_distro(listed.key)
        self.title.setText(choice.name)
        bits = [choice.here, f"Was version {listed.version}" if listed.version else "",
                human_size(listed.size_bytes) if listed.size_bytes else ""]
        self.meta.setText("  ·  ".join(b for b in bits if b))
        self.box = TickBox()
        self.box.setAccessibleName(f"Download {choice.name}")
        self.box.setChecked(not choice.here)
        self.box.setEnabled(not choice.here)
        self.layout_main.insertWidget(0, self.box)
        if not choice.here:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.box.isEnabled() \
                and self.rect().contains(event.position().toPoint()):
            self.box.toggle()


class ListDialog(QDialog):
    """`free_bytes` is asked each time the choice changes: downloads that are
    running take room meanwhile."""

    def __init__(self, choices: List[Choice], missing: List[str],
                 free_bytes: Callable[[], int], parent=None):
        super().__init__(parent)
        self._free_bytes = free_bytes
        self.setWindowTitle("Download from List")
        self.setModal(True)
        self.setMinimumSize(720, 420)
        self.resize(760, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 24, 26, 20)
        root.setSpacing(6)
        title = QLabel("Download from List")
        title.setObjectName("pageTitle")
        root.addWidget(title)
        subtitle = QLabel("Each is downloaded in its current release.")
        subtitle.setObjectName("pageSubtitle")
        root.addWidget(subtitle)
        root.addSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        host = QWidget()
        rows = QVBoxLayout(host)
        rows.setContentsMargins(0, 0, 6, 0)
        rows.setSpacing(2)
        self.rows: List[ChoiceRow] = []
        for choice in choices:
            row = ChoiceRow(choice)
            row.box.toggled.connect(self._sync)
            self.rows.append(row)
            rows.addWidget(row)
        rows.addStretch()
        scroll.setWidget(host)
        root.addWidget(scroll, 1)

        self.lbl_missing = QLabel()
        self.lbl_missing.setObjectName("rowMeta")
        self.lbl_missing.setWordWrap(True)
        self.lbl_missing.setTextFormat(Qt.TextFormat.PlainText)
        if missing:
            shown = ", ".join(missing[:6])
            more = f" and {len(missing) - 6} more" if len(missing) > 6 else ""
            self.lbl_missing.setText(
                f"{len(missing)} {'is' if len(missing) == 1 else 'are'} no longer in the "
                f"catalog: {shown}{more}.")
        root.addSpacing(8)
        root.addWidget(self.lbl_missing)
        self.lbl_missing.setVisible(bool(missing))

        self.lbl_total = StatusLine()
        root.addWidget(self.lbl_total)
        root.addSpacing(12)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.btn_all = make_button("", "ghost", self._tick_all)
        # It has two labels, and what stands beside it stays where it is.
        self.btn_all.setMinimumWidth(120)
        self.btn_all.setAutoDefault(False)
        actions.addWidget(self.btn_all)
        actions.addStretch()
        self.btn_cancel = make_button("Cancel", "ghost", self.reject)
        actions.addWidget(self.btn_cancel)
        self.btn_download = make_button("", "primary", self.accept)
        self.btn_download.setMinimumWidth(130)
        actions.addWidget(self.btn_download)
        root.addLayout(actions)
        self.btn_download.setDefault(True)
        self.btn_download.setFocus()
        self._sync()

    def _open_rows(self) -> List[ChoiceRow]:
        return [row for row in self.rows if row.box.isEnabled()]

    def _tick_all(self):
        rows = self._open_rows()
        on = not all(row.box.isChecked() for row in rows)
        self._ticking = True            # and then say once what it comes to
        try:
            for row in rows:
                row.box.setChecked(on)
        finally:
            self._ticking = False
        self._sync()

    _ticking = False

    def _sync(self, *_):
        if self._ticking:
            return
        chosen, rows = self.chosen(), self._open_rows()
        self.btn_download.setText(f"Download {len(chosen)}" if chosen else "Download")
        self.btn_download.setEnabled(bool(chosen))
        self.btn_all.setText("Select None" if rows and len(chosen) == len(rows)
                             else "Select All")
        self.btn_all.setEnabled(bool(rows))
        self._say_total(chosen)

    def _say_total(self, chosen: List[Listed]):
        """How much it comes to, going by the sizes these had."""
        size, known = sum(i.size_bytes for i in chosen), sum(1 for i in chosen if i.size_bytes)
        try:
            free = max(self._free_bytes(), 0)
        except OSError:
            free = None
        bits = [f"{len(chosen)} selected"]
        if known:
            about = "about" if known == len(chosen) else "at least"
            bits.append(f"{about} {human_size(size)}")
        if free is not None:
            bits.append(f"{human_size(free)} free")
        tight = free is not None and size > free
        if not self._open_rows():
            bits = ["All of these are on the drive or on their way already"]
        elif tight:
            bits.append("probably not enough for all of them")
        self.lbl_total.setText("  ·  ".join(bits))
        restyle(self.lbl_total, "errorText" if tight else "rowMeta")

    def chosen(self) -> List[Listed]:
        return [row.choice.listed for row in self.rows if row.box.isChecked()]
