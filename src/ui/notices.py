"""Lines above the library about the drive as a whole.

Each states one fact in a sentence, and stays until it stops being true or is
dismissed. They are not dialogs: none of them has to be answered.
"""
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from src.ui.components import make_button


class Notice(QFrame):
    """One sentence, what can be done about it, and Dismiss."""

    def __init__(self, on_dismiss: Callable[[], None], parent=None):
        super().__init__(parent)
        self.setObjectName("notice")
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 8, 8, 8)
        row.setSpacing(8)

        self.label = QLabel()
        self.label.setObjectName("rowDesc")
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.label, 1)
        row.addSpacing(6)

        self._on_action: Optional[Callable[[], None]] = None
        self.btn_action = make_button("", "ghost", lambda: self._on_action and self._on_action())
        row.addWidget(self.btn_action, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_dismiss = make_button("Dismiss", "quiet", on_dismiss)
        row.addWidget(self.btn_dismiss, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_content(self, text: str, action: str, on_action: Optional[Callable[[], None]],
                    dismissable: bool):
        self.label.setText(text)
        self.btn_action.setText(action)
        self.btn_action.setVisible(bool(action))
        self._on_action = on_action
        self.btn_dismiss.setVisible(dismissable)
        # There can be several, each with the same word on it.
        self.btn_action.setAccessibleName(f"{action}: {text}")
        self.btn_dismiss.setAccessibleName(f"Dismiss: {text}")


class NoticeBoard(QWidget):
    """The notices there are now, most important first. Takes no room when
    there are none."""

    # The order they stand in, whichever was found first.
    ORDER = ("inventory", "problem", "ventoy", "menu", "app")
    GAP = 14

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, self.GAP)
        self._layout.setSpacing(6)
        self._notices: Dict[str, Notice] = {}
        self._dismissed: set = set()        # sentences that were read
        self.hide()

    def show_notice(self, name: str, text: str, action: str = "",
                    on_action: Optional[Callable[[], None]] = None, dismissable: bool = True):
        """Say `text` in the place of `name`, or take it down when it is "".
        A sentence that was dismissed is not said again."""
        notice = self._notices.get(name)
        if not text or text in self._dismissed:
            if notice is not None:
                notice.hide()
        else:
            if notice is None:
                notice = self._notices[name] = Notice(lambda: self._dismiss(name))
                before = self.ORDER[:self.ORDER.index(name)]
                self._layout.insertWidget(sum(n in self._notices for n in before), notice)
            notice.set_content(text, action, on_action, dismissable)
            notice.show()
        self.setVisible(any(not n.isHidden() for n in self._notices.values()))

    def _dismiss(self, name: str):
        self._dismissed.add(self._notices[name].label.text())
        self.show_notice(name, "")

    def buttons(self) -> List[QWidget]:
        """In the order they stand in."""
        there = [self._notices[name] for name in self.ORDER if name in self._notices]
        return [button for n in there for button in (n.btn_action, n.btn_dismiss)]

    def text(self, name: str) -> str:
        """What is said in the place of `name` now."""
        notice = self._notices.get(name)
        return "" if notice is None or notice.isHidden() else notice.label.text()

    def notice(self, name: str) -> Notice:
        return self._notices[name]
