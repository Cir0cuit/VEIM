"""The versions of everything VEIM consists of, to read or to copy."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout

from src.core import about, app_update
from src.ui.components import make_button, open_link


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("About VEIM")
        self.setMinimumWidth(440)

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 24, 26, 20)
        root.setSpacing(6)
        title = QLabel("VEIM")
        title.setObjectName("pageTitle")
        root.addWidget(title)
        subtitle = QLabel("Ventoy Easy ISO Manager")
        subtitle.setObjectName("pageSubtitle")
        root.addWidget(subtitle)
        root.addSpacing(14)

        table = QGridLayout()
        table.setHorizontalSpacing(18)
        table.setVerticalSpacing(8)
        table.setColumnStretch(1, 1)
        for row, (what, version) in enumerate(about.versions()):
            name, value = QLabel(what), QLabel(version)
            name.setObjectName("rowMeta")
            value.setObjectName("rowDesc")
            value.setWordWrap(True)
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            table.addWidget(name, row, 0, Qt.AlignmentFlag.AlignTop)
            table.addWidget(value, row, 1)
        root.addLayout(table)
        root.addSpacing(20)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.btn_page = make_button("Project Page", "ghost", self._open_page)
        self.btn_page.setToolTip("Opens VEIM's page on GitHub.")
        self.btn_copy = make_button("Copy", "ghost", self._copy)
        self.btn_copy.setToolTip("Copy the versions, to paste them into a report.")
        self.btn_close = make_button("Close", "primary", self.accept)
        actions.addWidget(self.btn_page)
        actions.addStretch()
        actions.addWidget(self.btn_copy)
        actions.addWidget(self.btn_close)
        root.addLayout(actions)
        for button in (self.btn_page, self.btn_copy):
            button.setAutoDefault(False)
        self.btn_close.setDefault(True)
        self.btn_close.setFocus()

    def _open_page(self):
        open_link(f"https://github.com/{app_update.REPO}", self)

    def _copy(self):
        QGuiApplication.clipboard().setText(about.as_text())
        self.btn_copy.setText("Copied")
