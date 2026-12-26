"""How far the downloads are, for whoever is not looking at them: in the
window's title and on its taskbar button. And the computer stays awake for
them, and while images are verified, since nobody is touching it either.
"""
from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget

from src.core import power, taskbar
from src.ui.download_queue import DownloadQueue

WINDOW_TITLE = "VEIM - Ventoy Easy ISO Manager"


class WindowProgress(QObject):
    """Follows `queue` for the window `view` is in."""

    def __init__(self, view: QWidget, queue: DownloadQueue):
        super().__init__(view)
        self._view = view
        self._queue = queue
        self._reading = False       # images are being verified
        self._failed = False        # said on the taskbar button until it is looked at
        queue.progressed.connect(self._show)
        queue.one_failed.connect(self._attention)
        queue.finished.connect(self._on_finished)
        QGuiApplication.instance().applicationStateChanged.connect(self._on_app_state)

    def set_reading(self, reading: bool):
        """Verifying takes as long as a download, and shows on no button: only
        its rows wait for it."""
        self._reading = reading
        self._stay_awake()

    def _stay_awake(self):
        power.keep_awake(bool(self._queue.running) or self._reading)

    def _show(self):
        running, fraction = self._queue.running, self._queue.fraction
        self._stay_awake()
        window = self._view.window()
        if not running:
            window.setWindowTitle(WINDOW_TITLE)
            taskbar.set_progress(window, None)
            return
        self._failed = False
        window.setWindowTitle(WINDOW_TITLE if fraction is None
                              else f"{int(fraction * 100)}%  ·  {WINDOW_TITLE}")
        taskbar.set_progress(window, fraction, "busy" if fraction is None else "normal")

    def _attention(self):
        window = self._view.window()
        if not window.isActiveWindow():
            QApplication.alert(window)

    def _on_finished(self, done: int, failed: int):
        if not done and not failed:
            return              # each was taken back, by somebody who is here
        self._attention()
        window = self._view.window()
        if failed and not window.isActiveWindow():
            self._failed = True
            taskbar.set_progress(window, 1.0, "error")

    def _on_app_state(self, state):
        if self._failed and state == Qt.ApplicationState.ApplicationActive:
            self._failed = False
            taskbar.set_progress(self._view.window(), None)
