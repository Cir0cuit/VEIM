"""The log file, and the errors nothing catches."""
import os
import sys
import threading

import pytest

from src.core import logger, paths
from src.core.logger import log


@pytest.fixture
def log_file(tmp_path):
    path = tmp_path / "veim.log"
    logger.close_log_file()
    yield path
    logger.close_log_file()


@pytest.fixture
def hooks(monkeypatch):
    """Both hooks are put back: pytest has its own."""
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)


def _raise(error):
    try:
        raise error
    except type(error):
        return sys.exc_info()


# ------------------------------------------------------------------- the file

def test_importing_veim_opens_no_log():
    """Every test and script imports it; only the app writes the log."""
    assert logger.log_file() == ""


def test_the_log_is_written_where_it_says(log_file):
    assert logger.open_log_file(str(log_file)) == str(log_file) == logger.log_file()
    log.debug("a line")

    assert "a line" in log_file.read_text(encoding="utf-8")


def test_a_place_that_cannot_be_written_falls_back_to_the_user_folder(log_file):
    log_file.write_text("")

    opened = logger.open_log_file(str(log_file / "veim.log"))

    assert opened == paths.state_path("veim.log")
    assert os.path.isfile(opened)


def test_a_long_log_is_set_aside_and_two_old_ones_kept(log_file, monkeypatch):
    monkeypatch.setattr(logger, "MAX_LOG_BYTES", 10)
    for text in ("first " * 5, "second " * 5, "third " * 5, "fourth " * 5):
        log_file.write_text(text)
        logger.rotate(str(log_file))

    assert not log_file.exists()
    assert (log_file.parent / "veim.log.1").read_text().startswith("fourth")
    assert (log_file.parent / "veim.log.2").read_text().startswith("third")
    assert sorted(os.listdir(log_file.parent)) == ["veim.log.1", "veim.log.2"]


def test_a_short_log_goes_on(log_file):
    log_file.write_text("yesterday\n")
    logger.open_log_file(str(log_file))
    log.info("today")

    assert log_file.read_text(encoding="utf-8").startswith("yesterday")
    assert "today" in log_file.read_text(encoding="utf-8")


def test_a_log_a_second_veim_holds_open_is_left_whole(log_file, monkeypatch):
    """Windows refuses to rename it. The older copies must not have moved up
    by the time that is found out."""
    monkeypatch.setattr(logger, "MAX_LOG_BYTES", 10)
    log_file.write_text("in use " * 5)
    old = log_file.parent / "veim.log.1"
    old.write_text("older")
    replace = os.replace

    def locked(source, target):
        if source == str(log_file):
            raise PermissionError("in use")
        replace(source, target)

    monkeypatch.setattr(os, "replace", locked)

    assert logger.open_log_file(str(log_file)) == str(log_file)
    assert log_file.read_text(encoding="utf-8").startswith("in use")
    assert old.read_text() == "older"


# ------------------------------------------------------------ uncaught errors

def test_an_uncaught_error_is_logged_with_its_traceback(log_file, hooks):
    logger.open_log_file(str(log_file))
    logger.catch_uncaught()

    sys.excepthook(*_raise(ValueError("the button's own")))

    text = log_file.read_text(encoding="utf-8")
    assert "Uncaught ValueError" in text
    assert "Traceback" in text and "the button's own" in text


def test_an_error_on_a_thread_is_logged_too(log_file, hooks):
    logger.open_log_file(str(log_file))
    told = []
    logger.catch_uncaught(lambda: told.append(1))

    def work():
        raise OSError("the mirror's own")

    worker = threading.Thread(target=work, name="checker")
    worker.start()
    worker.join()
    # The exception itself may be missing by the time the hook is called.
    threading.excepthook(threading.ExceptHookArgs((KeyError, None, None, None)))

    text = log_file.read_text(encoding="utf-8")
    assert "Uncaught OSError in checker" in text and "the mirror's own" in text
    assert "Uncaught KeyError" in text
    assert not told, "a thread may not open a window"


def test_the_user_is_told_once(hooks):
    """A timer that fails does so again on every tick."""
    told = []
    logger.catch_uncaught(lambda: told.append(1))

    sys.excepthook(*_raise(ValueError("first")))
    sys.excepthook(*_raise(ValueError("second")))

    assert told == [1]


def test_an_error_that_keeps_coming_back_does_not_fill_the_log(log_file, hooks):
    logger.open_log_file(str(log_file))
    logger.catch_uncaught()

    for tick in range(5000):
        sys.excepthook(*_raise(ValueError(f"tick {tick}")))
    for error in (KeyError("another kind"), ValueError("and one from elsewhere")):
        try:
            raise error
        except (KeyError, ValueError):
            sys.excepthook(*sys.exc_info())

    text = log_file.read_text(encoding="utf-8")
    assert text.count("Traceback") == logger.FULL_TRACEBACKS + 2
    assert "another kind" in text and "and one from elsewhere" in text
    for times in (10, 100, 1000):
        assert f"for the {times}th time" in text and f"tick {times - 1}\n" in text
    assert len(text) < 10_000


def test_ctrl_c_is_not_an_error(log_file, hooks, monkeypatch):
    logger.open_log_file(str(log_file))
    monkeypatch.setattr(sys, "__excepthook__", lambda *_: None)
    told = []
    logger.catch_uncaught(lambda: told.append(1))

    sys.excepthook(*_raise(KeyboardInterrupt()))

    assert not told and log_file.read_text(encoding="utf-8") == ""
