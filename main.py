#!/usr/bin/env python3
"""
VEIM - Ventoy Easy ISO Manager

Keeps the Linux distributions and bootable utilities on a Ventoy USB drive
up to date.

    veim                the app
    veim --version      print the version
    veim --self-test    build every screen without showing one, and exit with
                        0 when nothing failed, 1 when something did
"""
import ctypes
import logging
import os
import platform
import shutil
import sys
import tempfile
import threading
from dataclasses import replace

from src import __version__
from src.core import definitions, logger, paths
from src.core.logger import log

# What Qt's xcb platform plugin loads beyond libxcb itself, and what stock
# desktops most often lack: Qt aborts with a core dump when one is missing.
XCB_LIBRARIES = {
    "libxcb-cursor.so.0": "libxcb-cursor0 / xcb-util-cursor",
    "libxcb-icccm.so.4": "libxcb-icccm4 / xcb-util-wm",
    "libxcb-image.so.0": "libxcb-image0 / xcb-util-image",
    "libxcb-keysyms.so.1": "libxcb-keysyms1 / xcb-util-keysyms",
    "libxcb-render-util.so.0": "libxcb-render-util0 / xcb-util-renderutil",
    "libxkbcommon-x11.so.0": "libxkbcommon-x11-0 / libxkbcommon-x11",
}


def missing_xcb_libraries(env=os.environ, platform=sys.platform, load=ctypes.CDLL):
    """The packages to install before Qt can open a window on X11, if any."""
    if not platform.startswith("linux"):
        return []
    requested = env.get("QT_QPA_PLATFORM", "").split(";")[0]
    if requested and not requested.startswith("xcb"):
        return []
    if not requested and env.get("XDG_SESSION_TYPE") == "wayland":
        return []
    missing = []
    for soname, package in XCB_LIBRARIES.items():
        try:
            load(soname)
        except OSError:
            missing.append(package)
    return missing


def say(text: str) -> None:
    """Print, also from the windowed Windows build, which starts without a
    terminal of its own but may have been started from one."""
    if sys.stdout is not None:
        print(text, flush=True)
    elif sys.platform == "win32" and ctypes.windll.kernel32.AttachConsole(-1):
        try:
            with open("CONOUT$", "w", encoding="utf-8") as console:
                console.write(text + "\n")
        except OSError:
            pass


def create_application():
    """The QApplication, dressed the way every window of VEIM expects it."""
    from PySide6.QtCore import QSysInfo, qVersion
    from PySide6.QtWidgets import QApplication
    from src.core.branding import app_icon, claim_taskbar_identity, load_fonts
    from src.ui.theme import theme_manager

    copy = "installed" if paths.is_frozen() else "checkout" if paths.is_checkout() else "pip"
    log.info(f"Starting VEIM {__version__} ({copy}) with Qt {qVersion()}, Python "
             f"{sys.version.split()[0]} on {QSysInfo.prettyProductName()} "
             f"{QSysInfo.kernelVersion()} {QSysInfo.currentCpuArchitecture()}")
    missing = missing_xcb_libraries()
    if missing:
        log.error(
            "Qt cannot open a window without these system libraries "
            "(Debian, Ubuntu, Mint / Fedora, Arch, openSUSE): "
            + ", ".join(missing))
    claim_taskbar_identity()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # No setApplicationDisplayName: Qt appends it to every window title,
    # which reads as "VEIM - Ventoy Easy ISO Manager - VEIM".
    app.setApplicationName("VEIM")
    app.setOrganizationName("VEIM")
    app.setApplicationVersion(__version__)
    app.setWindowIcon(app_icon())
    load_fonts()
    # Before there is a window: Windows gives one that is being made the title
    # bar that was asked for until then.
    theme_manager.dress_frame()
    return app


def show_error(headline: str) -> None:
    """The one message about an error nothing caught, naming the log."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    box = QMessageBox(QApplication.activeWindow())
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("VEIM")
    box.setText(headline)
    box.setInformativeText(f"The details are in the log:\n{logger.log_file()}" if logger.log_file()
                           else "The log could not be written, so there are no details.")
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    box.exec()


def report_error() -> None:
    """Called for the first uncaught error on the UI thread."""
    from PySide6.QtCore import QThread, QTimer
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        return
    if QThread.currentThread().loopLevel():
        # Not from in here: the error may have come out of a paint event, and
        # a window opened in the middle of one brings Qt down.
        QTimer.singleShot(0, lambda: show_error(
            "Something went wrong, and what you just did may not have worked."))
    else:
        show_error("VEIM could not start.")


def old_macos() -> bool:
    """Whether this is a macOS the bundled libtorrent does not start on."""
    return sys.platform == "darwin" and int(platform.mac_ver()[0].split(".")[0] or 0) < 15


def self_test(pictures: str = "", real_drive: str = "") -> bool:
    """Whether this build can do what every start needs.

    A bundle can lack a module, a logo or a typeface that the source it was
    built from has, and dies only on the machine of whoever installs it. This
    builds each screen, offscreen and without the network, a real drive or
    anything of the user's.

    With a folder for `pictures` it does so on the screen, and with a
    `real_drive` it uses that; see ui/walkthrough.py.
    """
    folder = tempfile.mkdtemp(prefix="veim_self_test_")
    drive = real_drive or os.path.join(folder, "drive")
    os.makedirs(drive, exist_ok=True)
    paths.isolate(os.path.join(folder, "user"))
    if not pictures:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    problems = []
    watcher = logging.Handler(logging.CRITICAL)
    watcher.emit = lambda record: problems.append(record.getMessage())
    log.addHandler(watcher)
    app = window = None
    try:
        app = create_application()
        from PySide6.QtGui import QFontDatabase
        from src.core import app_update, bt_library, wim
        from src.core.branding import FONT_FAMILY
        from src.core.drive import DriveDetector
        from src.core.icons import icon_manager
        from src.ui.app import VEIMMainWindow
        from src.ui.walkthrough import Walkthrough

        try:
            definitions.get()
        except RuntimeError:
            # A copy from pip has none until its first check has downloaded some.
            definitions.sync()
        recipes = definitions.registry().get_all_recipes()
        for recipe in recipes:
            if icon_manager.get_pixmap(recipe.key) is None:
                problems.append(f"no logo for {recipe.name}")
        if FONT_FAMILY not in QFontDatabase.families():
            problems.append(f"the typeface {FONT_FAMILY} did not load")
        # Left out by a build without a word, and then missed by nobody: VEIM
        # does without it where it cannot be had.
        if paths.is_frozen() and not bt_library.available() and not old_macos():
            problems.append("BitTorrent support did not load")
        if paths.is_frozen() and not wim.can_make_iso():
            problems.append("wimlib did not load")
        if app.windowIcon().isNull():
            problems.append("the window icon did not load")

        app_update.snooze()     # no question to GitHub, and no dialog
        if not real_drive:
            DriveDetector.get_drives = staticmethod(lambda: [replace(
                DriveDetector.inspect_path(drive), is_system=False)])
        window = VEIMMainWindow()
        window.show()
        problems += Walkthrough(app, window, drive, pictures, bool(real_drive)).run()
    except Exception as e:
        log.exception(f"The self-test stopped: {e}")
        problems.append(f"{type(e).__name__}: {e}")
    finally:
        log.removeHandler(watcher)
        if window is not None:
            window.close()
        shutil.rmtree(folder, ignore_errors=True)

    for problem in problems:
        log.error(f"Self-test: {problem}")
    result = "failed" if problems else f"passed, {len(recipes)} catalog entries"
    log.info(f"Self-test of VEIM {__version__} {result}")
    say("\n".join([f"VEIM {__version__} self-test {result}", *problems]))
    return not problems


def main():
    arguments = sys.argv[1:]
    if "--version" in arguments:
        say(f"VEIM {__version__}")
        return
    logger.open_log_file()
    if "--self-test" in arguments:
        logger.catch_uncaught()
        def value(name: str) -> str:
            return os.path.abspath(arguments[arguments.index(name) + 1]) if name in arguments else ""
        sys.exit(0 if self_test(value("--pictures"), value("--drive")) else 1)
    logger.catch_uncaught(report_error)
    # A thread that is at work lets the window have its turn this often. With
    # the default of 5 ms, some of them together make it crawl.
    sys.setswitchinterval(0.001)

    # First: the check for newer definitions then has the whole of startup,
    # and the time spent choosing a drive, to finish in. Everything that takes
    # time to import comes after it.
    definitions.start()
    # Windows is slow to answer this once, and the answer is kept.
    threading.Thread(target=platform.uname, name="uname", daemon=True).start()
    app = create_application()

    from src.core import windows_image
    from src.ui.app import VEIMMainWindow
    threading.Thread(target=windows_image.tidy, daemon=True).start()
    window = VEIMMainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
