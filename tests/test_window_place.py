"""The window opens where, and as large as, it was closed."""
import pytest

pytest.importorskip("PySide6")

from src.core import settings


@pytest.fixture
def window(qapp, monkeypatch):
    from src.ui import app
    monkeypatch.setattr(app.UpdateNotifier, "check_in_background", lambda self: None)
    opened = []

    def open_it():
        opened.append(app.VEIMMainWindow())
        opened[-1].show()
        qapp.processEvents()
        return opened[-1]
    yield open_it
    for w in opened:
        w.close()
        w.deleteLater()


def test_size_and_place_are_those_of_the_last_time(window):
    first = window()
    # The offscreen screen is 800x800, and Qt fits a window to its screen.
    first.resize(first.minimumWidth(), first.minimumHeight() + 30)
    first.move(0, 34)
    size, place = first.size(), first.pos()
    first.close()

    assert settings.get("window")
    again = window()
    assert again.size() == size and again.pos() == place


def test_a_maximized_window_is_that_again(window, qapp):
    first = window()
    first.showMaximized()
    qapp.processEvents()
    first.close()
    assert window().isMaximized()


@pytest.mark.parametrize("saved", ["", "nonsense", "AAAA", 7])
def test_what_makes_no_sense_opens_as_the_first_time(window, saved):
    plain = window().size()
    settings.set("window", saved)
    assert window().size() == plain


def test_a_close_that_was_called_off_saves_nothing(window, monkeypatch, tmp_path):
    from src.ui.workspace import Workspace
    first = window()
    first.show_workspace(str(tmp_path))
    monkeypatch.setattr(Workspace, "leave", lambda self, yes, ask=True: False)
    first.close()
    assert first.isVisible() and settings.get("window") is None
    monkeypatch.undo()
