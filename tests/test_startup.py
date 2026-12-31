"""What main() does before there is a window, and instead of one."""
import os
import subprocess
import sys

import pytest

import main
from main import XCB_LIBRARIES, missing_xcb_libraries
from src import __version__
from src.core import paths


def _load_without(absent):
    def load(soname):
        if soname in absent:
            raise OSError(soname)
    return load


def test_names_the_package_for_a_missing_xcb_library():
    missing = missing_xcb_libraries(
        env={"XDG_SESSION_TYPE": "x11"}, platform="linux",
        load=_load_without({"libxcb-cursor.so.0"}))
    assert missing == [XCB_LIBRARIES["libxcb-cursor.so.0"]]


def test_checks_only_when_qt_would_use_xcb():
    load = _load_without(set(XCB_LIBRARIES))
    assert missing_xcb_libraries({}, "win32", load) == []
    assert missing_xcb_libraries({"XDG_SESSION_TYPE": "wayland"}, "linux", load) == []
    assert missing_xcb_libraries({"QT_QPA_PLATFORM": "offscreen"}, "linux", load) == []
    assert missing_xcb_libraries({"QT_QPA_PLATFORM": "xcb"}, "linux", load)
    assert missing_xcb_libraries({}, "linux", load)


def test_nothing_missing_when_everything_loads():
    assert missing_xcb_libraries({}, "linux", _load_without(set())) == []


# ------------------------------------------------- the command line's answers

def _run(*arguments, patch=""):
    """main() in a process of its own, as an installed copy: a checkout would
    write its log beside main.py."""
    script = ("import sys\n"
              "from src.core import paths\n"
              "paths.is_checkout = lambda: False\n"
              f"{patch}\n"
              "import main\n"
              "main.main()\n")
    return subprocess.run([sys.executable, "-c", script, *arguments],
                          env=dict(os.environ, PYTHONPATH=paths.resource_dir()),
                          capture_output=True, text=True, timeout=120)


def _log():
    with open(paths.state_path("veim.log"), encoding="utf-8") as handle:
        return handle.read()


def test_the_version_is_printed_without_starting_anything():
    result = _run("--version", patch="sys.modules['PySide6'] = None")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"VEIM {__version__}"


def test_the_title_bar_is_asked_for_before_there_is_a_window():
    """Windows gives a window that is being made the one asked for until then."""
    pytest.importorskip("PySide6")

    result = _run("--self-test", patch="""
from PySide6.QtWidgets import QApplication
from src.ui.theme import ThemeManager
import src.ui.app
said, whole = [], src.ui.app.VEIMMainWindow.__init__
ThemeManager.dress_frame = lambda self: said.append(1)
def init(self):
    print("asked for in time:", bool(said) and not QApplication.topLevelWidgets()[1:])
    whole(self)
src.ui.app.VEIMMainWindow.__init__ = init""")

    assert "asked for in time: True" in result.stdout, result.stdout + result.stderr


def test_the_self_test_passes_and_touches_nothing_of_the_users():
    pytest.importorskip("PySide6")
    network = ("import requests\n"
               "requests.sessions.Session.request = lambda *a, **k: 1 / 0")

    result = _run("--self-test", patch=network)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "self-test passed" in result.stdout
    assert "Self-test of VEIM" in _log()
    assert sorted(os.listdir(paths.user_data_dir())) == ["veim.log"]


@pytest.mark.parametrize("patch, says", [
    ("import src.core.branding as b; b.FONT_DIR = 'nowhere'", "typeface"),
    ("import src.core.icons as i; i.icon_manager._icon_path = lambda key: None", "no logo"),
    ("import src.ui.workspace as w\n"
     "def boom(*a, **k): raise ImportError('left out')\n"
     "w.Workspace.__init__ = boom", "left out"),
    # Raised in a slot, where Qt swallows it: only the hook gets to see it.
    ("import src.ui.workspace as w\n"
     "from PySide6.QtCore import QTimer\n"
     "whole = w.Workspace.__init__\n"
     "def late(self, *a, **k):\n"
     "    whole(self, *a, **k)\n"
     "    QTimer.singleShot(0, lambda: 1 / 0)\n"
     "w.Workspace.__init__ = late", "ZeroDivisionError"),
])
def test_the_self_test_fails_on_what_a_bundle_can_lack(patch, says):
    pytest.importorskip("PySide6")

    result = _run("--self-test", patch=patch)

    assert result.returncode == 1, result.stdout + result.stderr
    assert says in result.stdout


def test_a_normal_start_logs_and_reports_what_nothing_caught():
    """Raised in a slot of the running app, as a button's handler would."""
    pytest.importorskip("PySide6")

    result = _run(patch="""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget
from src.core import definitions
import src.ui.app
import main

class Window(QWidget):
    def __init__(self):
        super().__init__()
        QTimer.singleShot(0, lambda: {}["pressed"])
        QTimer.singleShot(20_000, lambda: QApplication.exit(3))     # nobody was told

def show_error(text):
    print("shown:", text)
    QApplication.exit(0)

definitions.start = lambda: None
src.ui.app.VEIMMainWindow = Window
main.show_error = show_error
""")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "shown: Something went wrong" in result.stdout
    assert "Uncaught KeyError" in _log() and "Traceback" in _log()


# --------------------------------------------------- telling about an error

@pytest.fixture
def shown(monkeypatch):
    boxes = []
    monkeypatch.setattr(main, "show_error", boxes.append)
    return boxes


def test_an_error_while_starting_is_reported_at_once(qapp, shown):
    main.report_error()

    assert shown == ["VEIM could not start."]


def test_an_error_in_a_running_app_is_reported_from_the_event_loop(qapp, shown):
    """Not from the hook, which may be running inside a paint event."""
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    at_once = []

    def fail():
        main.report_error()
        at_once.extend(shown)
        QTimer.singleShot(0, loop.quit)

    QTimer.singleShot(0, fail)
    loop.exec()

    assert at_once == []
    assert len(shown) == 1 and "went wrong" in shown[0]


def test_the_message_names_the_log(qapp, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QMessageBox
    boxes = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: boxes.append(box))
    monkeypatch.setattr(main.logger, "log_file", lambda: str(tmp_path / "veim.log"))

    main.show_error("Something went wrong.")

    assert str(tmp_path / "veim.log") in boxes[0].informativeText()


# ---------------------------------------------------------- a copy from pip

def test_a_missing_typeface_does_not_stop_the_start(qapp, monkeypatch, tmp_path):
    from src.core import branding
    monkeypatch.setattr(branding, "FONT_DIR", str(tmp_path / "gone"))

    branding.load_fonts()
