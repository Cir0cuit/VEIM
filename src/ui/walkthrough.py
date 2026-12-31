"""A walk through VEIM's screens for the self-test: each has to show its texts
and pictures. With a folder to put them in it leaves a picture of each there,
and with a drive it uses that one: finds it, copies an ISO to it and ejects it.

tools/look_at_build.py starts it with both on a screen, and takes pictures of
that screen as well.
"""
import json
import os
import time
from typing import Callable, List, Optional

from PySide6.QtCore import QPoint, QRect, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QAbstractButton, QLabel, QWidget

from src.core.definitions import registry
from src.core.drive import DriveDetector
from src.core.inventory import MANAGED_DIRNAME, InventoryManager
from src.ui.about_dialog import AboutDialog
from src.ui.drive_picker import DrivePickerView
from src.ui.editions import catalog_name
from src.ui.theme import theme_manager
from src.ui.workspace import Workspace

# How long whoever takes a picture of the screen may take for it.
PICTURE_SECONDS = 30
DRIVE_SECONDS = 90
LIGHT_THEME = "Clean Light"
# (distribution, edition, version, file name)
SAMPLES = [("arch", "standard", "2026.09.01", "archlinux-2026.09.01-x86_64.iso"),
           ("debian", "netinst", "13.1.0", "debian-13.1.0-amd64-netinst.iso")]
COPIED = "veim-self-test.iso"


def is_one_colour(image: QImage) -> bool:
    data = bytes(image.convertToFormat(QImage.Format.Format_RGB32).constBits())
    return data == data[:4] * (len(data) // 4)


def not_painted(widget: QWidget, image: QImage) -> List[str]:
    """The texts and pictures `widget` should show, of which `image`, taken of
    it, has nothing."""
    if image.isNull() or is_one_colour(image):
        return ["everything"]
    missing, ratio = [], image.devicePixelRatio()
    for child in widget.findChildren(QWidget):
        if isinstance(child, QLabel):
            what = child.text().strip() or (
                f"the picture in {child.objectName() or 'a label'}"
                if not child.pixmap().isNull() else "")
        else:
            what = child.text().strip() if isinstance(child, QAbstractButton) else ""
        if not what or not child.isVisible():
            continue
        seen = child.visibleRegion().boundingRect()
        if seen.width() < child.width() or seen.height() < child.height():
            continue            # cut off by a list that scrolls
        at = child.mapTo(widget, QPoint())
        part = QRect(int(at.x() * ratio), int(at.y() * ratio),
                     int(child.width() * ratio), int(child.height() * ratio))
        if is_one_colour(image.copy(part)):
            missing.append(what)
    return missing


class Walkthrough:
    def __init__(self, app, window, drive: str, pictures: str = "", real_drive: bool = False):
        self._app, self._window, self._drive = app, window, drive
        self._pictures, self._real_drive = pictures, real_drive
        self.problems: List[str] = []
        self._count = 0

    def run(self) -> List[str]:
        self._fill_drive()
        self._pick()
        workspace = self._window.centralWidget()
        if not isinstance(workspace, Workspace):
            self.problems.append("the drive did not open")
            return self.problems
        self._look("library")
        menu = workspace.library._page_menu()
        menu.popup(workspace.library.btn_more.mapToGlobal(QPoint(0, 0)))
        self._look("menu", menu)
        menu.close()
        about = AboutDialog(self._window)
        QTimer.singleShot(0, lambda: (self._look("about", about), about.close()))
        about.exec()
        workspace.go_to("catalog")
        self._look("catalog")
        before = theme_manager.current
        theme_manager.set_theme(LIGHT_THEME)
        self._look("catalog-light")
        theme_manager.set_theme(before.name)
        workspace.go_to("library")
        if self._real_drive:
            self._use_drive(workspace)
        return self.problems

    # -- the steps -------------------------------------------------------------

    def _fill_drive(self):
        manager = InventoryManager(self._drive)
        os.makedirs(manager.managed_dir, exist_ok=True)
        for key, flavor, version, filename in SAMPLES:
            with open(os.path.join(manager.managed_dir, filename), "wb") as f:
                f.write(b"iso" * 1000)
            manager.add_or_update(key, flavor, catalog_name(registry().get_recipe(key), flavor),
                                  version, filename, 3000)

    def _pick(self):
        """Open the drive the way a user does: from the list."""
        picker = self._window.centralWidget()
        picker.refresh()

        def card():
            return next((c for c in picker.cards
                         if os.path.normcase(os.path.realpath(c.drive.path))
                         == os.path.normcase(os.path.realpath(self._drive))), None)
        self._wait(card, DRIVE_SECONDS if self._real_drive else 10)
        if self._real_drive:
            info = DriveDetector.inspect_path(self._drive)
            if info is None or info.ventoy is not True:
                self.problems.append(f"the drive was not recognised as Ventoy's: {info}")
        self._look("drives")
        if card() is None:
            self.problems.append("the drive is not in the list")
            self._window.show_workspace(self._drive)
        else:
            card().btn.click()
        self._wait(lambda: isinstance(self._window.centralWidget(), Workspace),
                   30 if self._real_drive else 10)

    def _use_drive(self, workspace: Workspace):
        library = workspace.library
        source = os.path.join(self._pictures, COPIED)
        with open(source, "wb") as f:
            f.write(os.urandom(20 * 1024 * 1024))
        size, copy = os.path.getsize(source), os.path.join(self._drive, COPIED)
        library.add_files([source])
        if not self._wait(lambda: os.path.exists(copy) and os.path.getsize(copy) == size
                          and not library.active_tasks, DRIVE_SECONDS):
            self.problems.append("an ISO could not be copied to the drive")
        os.remove(source)
        self._look("copied")
        if not self._wait(lambda: workspace._can_eject, 30):
            self.problems.append("the drive cannot be ejected")
            return
        workspace._eject()
        if not self._wait(lambda: isinstance(self._window.centralWidget(), DrivePickerView)
                          and not os.path.ismount(self._drive), DRIVE_SECONDS):
            self.problems.append("the drive was not ejected")
        self._look("ejected")

    # -- looking ---------------------------------------------------------------

    def _wait(self, condition: Callable, seconds: float) -> bool:
        until = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > until:
                return False
            self._app.processEvents()
            time.sleep(0.01)
        return True

    def _look(self, name: str, widget: Optional[QWidget] = None):
        widget = widget or self._window
        self._wait(lambda: False, 0.5 if self._pictures else 0.1)
        image = widget.grab().toImage()
        self.problems += [f"{name}: not painted: {what!r}" for what in not_painted(widget, image)]
        if not self._pictures:
            return
        self._count += 1
        base = os.path.join(self._pictures, f"{self._count:02}-{name}")
        image.save(base + ".png")
        # Whoever takes a picture of the screen now deletes this when it has.
        at, screen = widget.mapToGlobal(QPoint()), widget.screen().geometry()
        with open(base + ".part", "w", encoding="utf-8") as f:
            json.dump({"at": [at.x() - screen.x(), at.y() - screen.y()],
                       "size": [widget.width(), widget.height()],
                       "screen": [screen.width(), screen.height()]}, f)
        os.replace(base + ".part", base + ".ready")
        if not self._wait(lambda: not os.path.exists(base + ".ready"), PICTURE_SECONDS):
            self.problems.append(f"{name}: nobody took a picture of the screen")
