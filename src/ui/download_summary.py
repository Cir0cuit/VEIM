"""The downloads in the sidebar, where they are seen from every page."""
from typing import List

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout

from src.ui.components import time_left
from src.ui.download_queue import DownloadQueue


def summary_bits(queue: DownloadQueue) -> List[str]:
    """"2 of 5 done" and, last, "12 min left" or "". One alone is not worth
    counting."""
    bits = []
    if queue.total > 1:
        bits.append(f"{queue.done} of {queue.total} done")
        if queue.failed:
            bits.append(f"{queue.failed} failed")
    elif queue.fraction is not None:
        bits.append(f"{int(queue.fraction * 100)}% done")
    else:
        bits.append("Copying" if queue.only_copies else "Downloading")
    return [*bits, time_left(queue.seconds_left)]


class DownloadSummary(QPushButton):
    """How far all of them are together. A click goes to where they are."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("downloadSummary")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip("Show the downloads")
        # A button is as high as its own text, and this one has none.
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)
        self.label = QLabel()
        self.label.setObjectName("rowDesc")
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        layout.addWidget(self.bar)
        for part in (self.label, self.bar):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def follow(self, queue: DownloadQueue):
        """Say how `queue` is doing; nothing while nothing runs."""
        self.setVisible(bool(queue.running))
        if not queue.running:
            return
        *bits, left = summary_bits(queue)
        # The time has a line to itself: there is not always room beside it.
        self.label.setText("\n".join(filter(None, ("  ·  ".join(bits), left))))
        self.setAccessibleName("  ·  ".join(filter(None, (*bits, left))))
        if queue.fraction is None:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, 100)
            self.bar.setValue(int(queue.fraction * 100))

    def sizeHint(self):
        return self.layout().sizeHint()

    def minimumSizeHint(self):
        return self.layout().minimumSize()
