"""The line a list on the library page starts with."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget


class SectionHeader(QWidget):
    """A list's name, with room at the right for what acts on the whole list.

    As high as a button with or without one, so nothing below moves when one
    appears.
    """

    HEIGHT = 40

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(8)
        self.label = QLabel(text)
        self.label.setObjectName("sectionLabel")
        self._row.addWidget(self.label, 1, Qt.AlignmentFlag.AlignBottom)

    def add_action(self, widget: QWidget, first: bool = False):
        self._row.insertWidget(1 if first else -1, widget, 0, Qt.AlignmentFlag.AlignBottom)
