"""The automatic update check, and the dialog it raises.

Replaces the strip that used to sit across the top of the window. A strip is
easy to miss and easy to ignore, and ignoring it was the only thing you could
do with it: it came back every day until the release was installed.

So the check now interrupts once, properly, and every button on it is an
answer. Download takes it, Skip This Version retires that release for good,
and Remind Me in a Week stops the asking. Closing the dialog is the fourth
answer - not now - and it is asked again on the next run.

It opens by itself, over whatever its user was typing or about to press. So
Enter is Download, which can be taken back, and Space is nothing.
"""
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QVBoxLayout

from src import __version__
from src.core import app_update
from src.ui.components import make_button, open_link

# What the dialog says a release contains. Deliberately fixed text: the notes
# GitHub carries are the commit messages, which are written for whoever is
# reading the diff, not for somebody being asked whether to install this. The
# release page has them for anyone who wants them.
SUMMARY = "This update delivers new improvements and bug fixes."


class UpdatePrompt(QDialog):
    """"VEIM x.y.z is available" - with a way to say no that sticks."""

    def __init__(self, release, parent=None):
        super().__init__(parent)
        self.release = release
        self.setObjectName("updatePrompt")
        self.setWindowTitle("VEIM update")
        self.setModal(True)
        self.setMinimumWidth(460)
        # So that the keyboard can rest on the dialog rather than on a button.
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 24, 26, 20)
        root.setSpacing(6)

        title = QLabel(f"VEIM {release.version} is available")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        subtitle = QLabel(f"You are running {__version__}.")
        subtitle.setObjectName("pageSubtitle")
        root.addWidget(subtitle)

        self.lbl_summary = QLabel(SUMMARY)
        self.lbl_summary.setObjectName("rowDesc")
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setTextFormat(Qt.TextFormat.PlainText)
        # Beside what it is about, and out of the row of answers. Without a file
        # for this copy, Download opens the same page.
        self.btn_notes = make_button("What's New", "ghost", self._show_notes)
        self.btn_notes.setToolTip(f"Opens the {release.version} release page.")
        if not release.download_url:
            self.btn_notes.hide()
        about = QHBoxLayout()
        about.setSpacing(10)
        about.addWidget(self.lbl_summary, 1)
        about.addWidget(self.btn_notes)
        root.addSpacing(12)
        root.addLayout(about)

        # What comes after the download, said while there is still a VEIM open
        # to say it. Selectable: for some copies it is a command.
        self.lbl_step = QLabel(app_update.next_step(release))
        self.lbl_step.setObjectName("rowDesc")
        self.lbl_step.setWordWrap(True)
        self.lbl_step.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_step.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addSpacing(6)
        root.addWidget(self.lbl_step)

        root.addSpacing(20)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.btn_skip = make_button("Skip This Version", "ghost", self._skip)
        self.btn_skip.setToolTip(
            f"Stop offering {release.version}. A newer release is still offered.")
        actions.addWidget(self.btn_skip)

        self.btn_later = make_button("Remind Me in a Week", "ghost", self._snooze)
        self.btn_later.setToolTip("No update prompts for seven days.")
        actions.addWidget(self.btn_later)

        actions.addStretch()

        self.btn_download = make_button("Download", "primary", self._download)
        self.btn_download.setMinimumWidth(120)
        actions.addWidget(self.btn_download)
        root.addLayout(actions)

        for button in (self.btn_skip, self.btn_later, self.btn_notes):
            button.setAutoDefault(False)
        self.btn_download.setDefault(True)
        self.setFocus()

    def _download(self):
        # Only close on a browser that actually started: the dialog is the only
        # thing still offering this release, and dismissing it on a link that
        # went nowhere would take that away too.
        if open_link(self.release.download_url or self.release.url, self):
            self.accept()

    def _show_notes(self):
        # Reading about it is not an answer: the dialog stays.
        open_link(self.release.url, self)

    def _skip(self):
        app_update.skip_version(self.release.version)
        self.reject()

    def _snooze(self):
        app_update.snooze()
        self.reject()


class _Bridge(QObject):
    """Carries the worker thread's result back onto the UI thread."""
    found = Signal(object)          # app_update.Release


class UpdateNotifier(QObject):
    """The check that runs on its own, and raises the prompt when it should.

    Parented to the window so it dies with it, which is what keeps a reply
    arriving ten seconds late from reaching a window that has closed.
    """

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        self._bridge = _Bridge()
        self._bridge.found.connect(self._raise_prompt)

    def check_in_background(self):
        def _worker():
            if app_update.is_snoozed():
                # A week of no prompts is a week of no requests either; the
                # snooze covers whatever gets published in the meantime.
                return
            release = app_update.check()
            if not release or app_update.is_muted(release.version):
                return
            try:
                self._bridge.found.emit(release)
            except RuntimeError:
                # Quitting inside the ten seconds the request can take deletes
                # the notifier out from under this thread.
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _raise_prompt(self, release):
        UpdatePrompt(release, self._window).exec()
