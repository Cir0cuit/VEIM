"""What the self-test makes of screens that do not show what they should."""
import json
import os
import sys

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from src.core import paths
from src.ui.walkthrough import not_painted

sys.path.insert(0, os.path.join(paths.resource_dir(), "tools"))


@pytest.fixture
def screen(qapp):
    widget = QWidget()
    column = QVBoxLayout(widget)
    picture = QPixmap(20, 20)
    picture.fill(QColor("red"))
    logo = QLabel(objectName="logo")
    logo.setFixedSize(40, 40)
    logo.setPixmap(picture)
    widget.title, widget.button, widget.logo = QLabel("A title"), QPushButton("Press"), logo
    for child in (widget.title, widget.button, logo):
        column.addWidget(child)
    widget.show()
    yield widget
    widget.deleteLater()


def _missing(widget):
    return not_painted(widget, widget.grab().toImage())


def test_a_screen_that_shows_everything(screen):
    assert _missing(screen) == []


def test_text_and_pictures_that_cannot_be_seen_are_named(screen):
    screen.title.setStyleSheet("color: transparent")
    empty = QPixmap(20, 20)
    empty.fill(QColor("transparent"))
    screen.logo.setPixmap(empty)
    assert _missing(screen) == ["A title", "the picture in logo"]


def test_what_is_hidden_is_not_missed(screen):
    screen.title.setStyleSheet("color: transparent")
    screen.title.hide()
    assert _missing(screen) == []


def test_an_empty_window_is_not_taken_for_a_picture(screen):
    blank = QImage(200, 100, QImage.Format.Format_RGB32)
    blank.fill(QColor("black"))
    assert not_painted(screen, blank) == ["everything"]


def test_the_screen_is_compared_with_what_was_painted(tmp_path, monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    import look_at_build
    painted = Image.effect_noise((200, 100), 90).convert("RGB").resize((20, 10)).resize((200, 100))
    painted.save(tmp_path / "01-x.png")
    screen = Image.new("RGB", (800, 600), "black")       # twice as many pixels as points
    screen.paste(painted.resize((400, 200)), (100, 60))
    monkeypatch.setattr(look_at_build.ImageGrab, "grab", lambda: screen)
    ready = tmp_path / "01-x.ready"
    ready.write_text(json.dumps({"at": [50, 30], "size": [200, 100], "screen": [400, 300]}))
    assert look_at_build.look(str(ready)) == ""
    screen.paste("white", (0, 0, 800, 600))
    assert "not what is on the screen" in look_at_build.look(str(ready))
    assert (tmp_path / "01-x-screen.png").exists()
