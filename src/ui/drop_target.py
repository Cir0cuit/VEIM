"""Taking files that are dragged onto the window."""
from typing import List

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtWidgets import QVBoxLayout, QWidget

from src.ui.components import EmptyState


def files_in(mime: QMimeData) -> List[str]:
    """The files of this computer in what is being dragged."""
    return [url.toLocalFile() for url in mime.urls() if url.isLocalFile()] if mime.hasUrls() else []


def take_as_copy(event) -> bool:
    """Agree to a drag, but only to a copy: a file manager deletes what has
    been moved. False when whoever offers the files does not allow one."""
    if not files_in(event.mimeData()) \
            or not event.possibleActions() & Qt.DropAction.CopyAction:
        event.ignore()
        return False
    event.setDropAction(Qt.DropAction.CopyAction)
    event.accept()
    return True


class DropPage(QWidget):
    """Lies over the page while files are held above the window."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("dropPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # What is under the pointer stays the window: the drop is its to take.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        self.panel = EmptyState("", "")
        layout.addWidget(self.panel)
        self.hide()

    def offer(self, count: int, drive: str):
        what = "it" if count == 1 else f"{count} files"
        self.panel.set_content(
            f"Drop to copy {what} to {drive}",
            "An official ISO from the catalog is kept up to date from then on. Anything else "
            "Ventoy can boot goes on the drive as it is.")
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()
