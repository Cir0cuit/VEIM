"""Row for a download that is not an ISO on the drive yet.

The old card drew the percentage twice - once as a pill and once as text
centred on the whole progress bar - so at 22% the number floated detached in
empty space to the right of the fill. Here the bar is a plain fill and the
numbers live in the meta line, stated once.
"""
from typing import Callable, Optional

from PySide6.QtWidgets import QProgressBar

from src.core.downloader import DownloadTask
from src.ui.components import (
    FAILED, PAUSED, RUNNING, WAITING, Row, call_off, make_button, restyle, show_progress)


class DownloadingCard(Row):
    """Waiting, running, paused or failed. `on_start` goes on with it."""

    def __init__(self, key: str, distro_name: str, flavor_name: str,
                 on_cancel: Optional[Callable] = None,
                 on_pause: Optional[Callable] = None,
                 on_start: Optional[Callable] = None, kind: str = "", parent=None):
        """`kind` stands in for the logo where there is none. Without an
        `on_pause` there is no going on later, and no button for it."""
        super().__init__(parent)

        self.icon.set_distro(key)
        if kind and not key:
            self.icon.setText(kind)
        self._can_pause = on_pause is not None
        self.error = ""             # why it failed, "" while it has not

        self.title.setText(f"{distro_name} ({flavor_name})" if flavor_name else distro_name)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.text_col.addWidget(self.progress)

        self.btn_start = make_button("", "tonal", lambda: on_start and on_start())
        self.add_action(self.btn_start)
        self.btn_pause = make_button("Pause", "ghost", lambda: on_pause and on_pause())
        self.btn_pause.setToolTip("Stop here, and keep what has arrived")
        self.add_action(self.btn_pause)
        # Also how a failed transfer is dismissed.
        self.btn_action = make_button("", "danger", lambda: on_cancel and on_cancel())
        self.add_action(self.btn_action)
        self.begin_download()

    def _offer(self, start: str = "", pause: bool = False):
        had_focus = self.btn_pause.hasFocus()
        self.btn_start.setText(start)
        self.btn_start.setVisible(bool(start))
        self.btn_pause.setVisible(pause)
        if had_focus and start:
            # Not on to Cancel, which would discard what has arrived.
            self.btn_start.setFocus()

    def set_waiting(self, text: str):
        restyle(self, "row")
        call_off(self.btn_action, WAITING)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.meta.setText(text)

    def begin_download(self):
        """The release is being looked up."""
        restyle(self, "rowActive")
        self.error = ""
        self._offer()
        call_off(self.btn_action, RUNNING)
        self.progress.setRange(0, 0)     # indeterminate until a size is known
        self.meta.setText("Starting…")

    def begin_transfer(self, can_pause: bool = True):
        """The release is known, and is being fetched."""
        self._offer(pause=self._can_pause and can_pause)

    def update_progress(self, task: DownloadTask):
        show_progress(self.progress, self.meta, task, lead="")

    def pause(self, text: str, percent: int):
        restyle(self, "row")
        self._offer(start="Resume")
        call_off(self.btn_action, PAUSED)
        self.progress.setRange(0, 100)
        self.progress.setValue(percent)
        self.meta.setText(text)

    def show_error(self, err_msg: str):
        restyle(self, "row")
        self._offer(start="Try Again")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()
        self.reword_error(err_msg)
        restyle(self.meta, "errorText")
        self.meta.setWordWrap(True)
        call_off(self.btn_action, FAILED)

    def reword_error(self, text: str):
        """There is news about it."""
        self.error = text
        self.meta.setText(text)
