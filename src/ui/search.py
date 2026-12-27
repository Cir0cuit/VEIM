"""Finding rows of a list by what is typed."""
from typing import List

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QLineEdit, QScrollArea

from src.core.recipe_base import FlavorInfo


def _squash(text: str) -> str:
    """Only the letters and digits: "Pop!_OS" and "pop os" are both "popos"."""
    return "".join(ch for ch in text if ch.isalnum())


class Query:
    """What was typed into the search field, word by word.

    Every word has to occur, anywhere: "fedora kde" names a distribution and
    a desktop, which no text about it has side by side. A `loose` query leaves
    out punctuation and spaces on both sides, so that "netinst" finds "Net
    Install". Used always, it would find words nobody wrote, across the gap
    between two others; it is the second try, when the first found nothing.
    """

    def __init__(self, text: str, loose: bool = False):
        self.loose = loose
        words = text.lower().split()
        self.words = [w for w in map(_squash, words) if w] if loose else words
        # Punctuation alone is still a question, and one without an answer.
        self.hopeless = bool(words) and not self.words

    def __bool__(self) -> bool:
        return bool(self.words) or self.hopeless

    def _plain(self, text: str) -> str:
        return _squash(text.lower()) if self.loose else text.lower()

    def matches(self, fields: List[str]) -> bool:
        if self.hopeless:
            return False
        haystack = "\n".join(self._plain(f) for f in fields)
        return all(w in haystack for w in self.words)

    def best_edition(self, name: str, flavors: List[FlavorInfo]) -> str:
        """The first edition most of the words name, "" when none does. Words
        of the distribution's own `name` ask for no edition: "kali" is not a
        request for Kali Purple."""
        name = self._plain(name)
        words = [w for w in self.words if w not in name]
        best, most = "", 0
        for flavor in flavors:
            text = self._plain(flavor.name)
            hits = sum(w in text for w in words)
            if hits > most:
                best, most = flavor.id, hits
        return best


def scroll_list(area: QScrollArea, direction: int, page: bool):
    """What SearchField.scroll_by asks of the list."""
    bar = area.verticalScrollBar()
    # An arrow key moves as far as one notch of the mouse wheel.
    bar.setValue(bar.value() + direction * (bar.pageStep() if page else 3 * bar.singleStep()))


class SearchField(QLineEdit):
    """A search field that keeps the keyboard in one place: Escape clears it,
    and the keys that move through a list move the one it searches."""

    scroll_by = Signal(int, bool)       # direction, whether by a page

    def __init__(self, parent=None):
        super().__init__(parent)
        # Files dragged across it are for the window, not to be typed in here.
        self.setAcceptDrops(False)

    MOVES = {Qt.Key.Key_Down: (1, False), Qt.Key.Key_Up: (-1, False),
             Qt.Key.Key_PageDown: (1, True), Qt.Key.Key_PageUp: (-1, True)}

    # On Linux a line edit claims this to clear itself, which Escape does here.
    FOR_THE_WINDOW = (QKeySequence("Ctrl+U"),)

    def event(self, event):
        if (event.type() == QEvent.Type.ShortcutOverride
                and QKeySequence(event.keyCombination()) in self.FOR_THE_WINDOW):
            event.ignore()
            return False
        return super().event(event)

    def keyPressEvent(self, event):
        plain = not (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
        if plain and event.key() == Qt.Key.Key_Escape and self.text():
            self.clear()
        elif plain and event.key() in self.MOVES:
            self.scroll_by.emit(*self.MOVES[event.key()])
        else:
            super().keyPressEvent(event)
