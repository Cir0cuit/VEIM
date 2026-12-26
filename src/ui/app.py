import time
from typing import Optional

from PySide6.QtCore import QByteArray, QSize
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QMainWindow
from src.core import settings
from src.ui.theme import theme_manager, generate_stylesheet, ThemeColors
from src.ui.drive_picker import DrivePickerView, remember_drive
from src.ui.workspace import Workspace
from src.ui.update_prompt import UpdateNotifier
from src.ui.window_progress import WINDOW_TITLE

# How long after the system has said that the session ends VEIM believes it.
SESSION_END_SECONDS = 60


class VEIMMainWindow(QMainWindow):
    """Root window: the drive picker, then the workspace."""

    # Room for the library's three parts at once - a download on its way, the
    # installed rows, and "Not managed by VEIM" below them. A fixed 1100x760
    # cut the last off, and on a small screen opened partly off it.
    PREFERRED = QSize(1240, 1000)
    MINIMUM = QSize(920, 620)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.setMinimumSize(self.MINIMUM)
        if not self._restore_place():
            self._fit_to_screen()

        # The automatic check raises a dialog rather than a strip across the
        # top: every button on it is an answer, including the two that stop it
        # coming back.
        self.update_notifier = UpdateNotifier(self)
        self.update_notifier.check_in_background()

        theme_manager.follow_system()
        self.apply_theme(theme_manager.current)
        theme_manager.add_listener(self.apply_theme)

        # When the system last said that the session is ending.
        self._session_ended: Optional[float] = None
        QGuiApplication.instance().commitDataRequest.connect(self._on_session_ending)

        self.show_drive_picker()

    def _fit_to_screen(self):
        """Open at the preferred size, or as much of it as nine tenths of the
        screen's free area allows, and centred on that area."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(self.PREFERRED)
            return
        area = screen.availableGeometry()
        room = QSize(int(area.width() * 0.9), int(area.height() * 0.9))
        self.resize(self.PREFERRED.boundedTo(room).expandedTo(self.MINIMUM))
        frame = self.frameGeometry()
        frame.moveCenter(area.center())
        self.move(frame.topLeft())

    def _restore_place(self) -> bool:
        """Open where VEIM was closed last. Qt moves it onto a screen where it
        was on one that is not there any more."""
        saved = settings.get("window", "")
        return bool(saved) and self.restoreGeometry(QByteArray.fromBase64(saved.encode()))

    # setCentralWidget() hides the view it replaces and deletes it later.
    def show_drive_picker(self, message: str = ""):
        """`message` is said above the list, about the drive just left."""
        self.setCentralWidget(DrivePickerView(on_drive_selected=self.show_workspace,
                                              message=message))

    def show_workspace(self, drive_path: str):
        self.setCentralWidget(Workspace(drive_path, on_change_drive=self.show_drive_picker))
        remember_drive(drive_path)

    def apply_theme(self, colors: ThemeColors):
        qss = generate_stylesheet(colors)
        self.setStyleSheet(qss)

    # -- closing ------------------------------------------------------------

    def _on_session_ending(self, _manager):
        self._session_ended = time.monotonic()

    def _session_is_ending(self) -> bool:
        """The user is logging off or shutting down, and a question would hold
        that up. Not for long: another program can call it off."""
        said = self._session_ended
        return (QGuiApplication.instance().isSavingSession()
                or said is not None and time.monotonic() - said < SESSION_END_SECONDS)

    def closeEvent(self, event):
        # Before anything is hidden, which a maximized window is not any more.
        place = bytes(self.saveGeometry().toBase64()).decode()
        workspace = self.centralWidget()
        if isinstance(workspace, Workspace):
            if not workspace.leave("Quit", ask=not self._session_is_ending()):
                event.ignore()
                return
            # Not in front of a window that no longer answers.
            self.hide()
            workspace.library.wait_until_stopped(hurry=self._session_is_ending())
        settings.set("window", place)
        super().closeEvent(event)
