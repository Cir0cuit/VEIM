"""The log, and what gets an error into it that nothing caught.

Importing this module only sets the logger up for the terminal. The file is
opened by open_log_file(), which main() calls: a test or a script that imports
VEIM leaves the log of the VEIM somebody uses alone.
"""
import logging
import os
import sys
import threading
from typing import Callable, Optional

from src.core import paths

MAX_LOG_BYTES = 1024 * 1024
OLD_LOGS = 2
FULL_TRACEBACKS = 3         # of one error that keeps coming back

FORMATTER = logging.Formatter(
    fmt="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def setup_logger() -> logging.Logger:
    logger = logging.getLogger("VEIM")
    logger.setLevel(logging.DEBUG)
    # A windowed build has no terminal, and no stdout either.
    if not logger.handlers and sys.stdout is not None:
        ch = logging.StreamHandler(sys.stdout)
        ch.setLevel(logging.INFO)
        ch.setFormatter(FORMATTER)
        logger.addHandler(ch)
    return logger


log = setup_logger()


def rotate(path: str) -> None:
    """Set a log that has grown past MAX_LOG_BYTES aside: veim.log becomes
    veim.log.1, that one veim.log.2, and the oldest goes.

    Done once, before the file is opened, and not while it is being written
    to: Windows does not rename a file a second VEIM holds open, and a handler
    that rotates in passing loses lines when that happens. Here the log simply
    goes on growing until a start finds it free.
    """
    aside = path + ".old"
    try:
        if os.path.getsize(path) <= MAX_LOG_BYTES:
            return
        # The one that can fail comes first, so a failure moves nothing.
        os.replace(path, aside)
        for n in range(OLD_LOGS, 1, -1):
            if os.path.exists(f"{path}.{n - 1}"):
                os.replace(f"{path}.{n - 1}", f"{path}.{n}")
        os.replace(aside, f"{path}.1")
    except OSError:
        pass


_file_handler: Optional[logging.FileHandler] = None


def open_log_file(path: str = "") -> str:
    """Write the log to a file as well from here on, and say which: `path`,
    or the usual place, or the per-user folder where that one is not writable.
    "" when neither can be written to."""
    global _file_handler
    if _file_handler is not None:
        return _file_handler.baseFilename
    for candidate in (path or paths.log_path(), paths.state_path("veim.log")):
        rotate(candidate)
        try:
            handler = logging.FileHandler(candidate, encoding="utf-8")
        except OSError as e:
            log.warning(f"Cannot write the log to {candidate}: {e}")
            continue
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(FORMATTER)
        log.addHandler(handler)
        _file_handler = handler
        return handler.baseFilename
    return ""


def close_log_file() -> None:
    global _file_handler
    if _file_handler is not None:
        log.removeHandler(_file_handler)
        _file_handler.close()
        _file_handler = None


def log_file() -> str:
    """The file being written to, "" when there is none."""
    return _file_handler.baseFilename if _file_handler is not None else ""


def catch_uncaught(report: Optional[Callable[[], None]] = None) -> None:
    """Log every error nothing caught, wherever it was raised.

    Without this an error in a button's handler or on a worker thread is
    printed to a terminal an installed VEIM does not have, and lost. `report`
    is called for the first one on the main thread, and only that one: whoever
    pressed the button should know that something went wrong, but not be told
    again by every timer tick that fails the same way. For the same reason only
    the first few of one error are logged in full, and after them its 10th,
    100th and so on in a line: the log is cut to size only at a start.
    """
    reported = False
    seen = {}

    def write(what, exc_type, value, traceback):
        last = traceback
        while last is not None and last.tb_next is not None:
            last = last.tb_next
        where = (f"{last.tb_frame.f_code.co_filename}:{last.tb_lineno}"
                 if last is not None else "an unknown place")
        times = seen[exc_type, where] = seen.get((exc_type, where), 0) + 1
        if times <= FULL_TRACEBACKS:
            log.critical(f"Uncaught {what}", exc_info=(exc_type, value, traceback))
        elif str(times).strip("0") == "1":
            log.critical(f"Uncaught {what} for the {times}th time at {where}: {value}")

    def uncaught(exc_type, value, traceback):
        nonlocal reported
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, value, traceback)
            return
        write(exc_type.__name__, exc_type, value, traceback)
        if (report is not None and not reported
                and threading.current_thread() is threading.main_thread()):
            reported = True
            report()

    def uncaught_in_thread(args):
        if issubclass(args.exc_type, SystemExit):
            return
        name = args.thread.name if args.thread is not None else "a thread that has gone"
        # exc_value may be None, by the documentation of threading.excepthook.
        write(f"{args.exc_type.__name__} in {name}",
              args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = uncaught
    threading.excepthook = uncaught_in_thread
