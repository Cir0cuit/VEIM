"""What can be set, and where to go when something is wrong."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QActionGroup, QCursor
from PySide6.QtWidgets import QMenu, QPushButton

from src.core import about, logger, paths, settings
from src.ui.about_dialog import AboutDialog
from src.ui.components import open_link, show_file
from src.ui.download_queue import PARALLEL_MAX, parallel_limit


class OptionsButton(QPushButton):
    """Menu button beside Theme, and dressed as that."""

    parallel_changed = Signal()

    def __init__(self, parent=None):
        super().__init__("Options", parent)
        self.setObjectName("themeBtn")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(34)
        self.setFixedWidth(96)
        self._build_menu()

    def _build_menu(self):
        menu = QMenu(self)
        self.act_check = menu.addAction("Check for Updates When a Drive Opens")
        self.act_check.setCheckable(True)
        self.act_check.triggered.connect(lambda on: settings.set("check_on_open", bool(on)))

        parallel = menu.addMenu("Downloads at Once")
        group = QActionGroup(parallel)
        self.act_parallel = []
        for n in range(1, PARALLEL_MAX + 1):
            action = parallel.addAction(str(n))
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, n=n: self._set_parallel(n))
            group.addAction(action)
            self.act_parallel.append(action)

        menu.addSeparator()
        menu.addAction("Open Log Folder", self._open_log)
        menu.addAction("Report a Problem", lambda: open_link(about.report_url(), self.window()))
        menu.addSeparator()
        menu.addAction("About VEIM", lambda: AboutDialog(self.window()).exec())
        # Another window may have changed them since.
        menu.aboutToShow.connect(self._show_settings)
        self._show_settings()
        self.setMenu(menu)

    def _show_settings(self):
        self.act_check.setChecked(settings.get("check_on_open", False))
        self.act_parallel[parallel_limit() - 1].setChecked(True)

    def _set_parallel(self, n: int):
        settings.set("parallel_downloads", n)
        self.parallel_changed.emit()

    def _open_log(self):
        show_file(logger.log_file() or paths.log_path(), self.window())
