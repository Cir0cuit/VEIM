"""Images from this computer, dropped on the window or picked: onto the drive.

Each is copied in its turn among the downloads and shown like one. What the
catalog recognises goes to Managed_ISOs and into the list; anything else goes
where Ventoy starts looking, and is the user's to name.
"""
import os
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Union

from PySide6.QtWidgets import QFileDialog

from src.core.definitions import identify
from src.core.downloader import (
    PART_SUFFIX, CopyTask, DownloadTask, describe_failure, looks_like_iso, too_large_for)
from src.core.inventory import UNREADABLE
from src.core.logger import log
from src.core.recipe_base import IsoIdentity
from src.core.ventoy_config import BOOTABLE_EXTS, is_bootable
from src.ui import questions, workers
from src.ui.downloading_card import DownloadingCard
from src.ui.editions import catalog_name, offered

KINDS = " ".join(BOOTABLE_EXTS)
FILE_FILTER = f"Bootable images ({' '.join('*' + ext for ext in BOOTABLE_EXTS)})"


@dataclass(frozen=True)
class Incoming:
    """One file to be copied, and what it is to become."""
    source: str
    dest_path: str
    size: int
    identity: Optional[IsoIdentity] = None      # None when VEIM is not to manage it
    name: str = ""                              # its edition's, or the filename

    @property
    def filename(self) -> str:
        return os.path.basename(self.dest_path)

    def task(self) -> CopyTask:
        found = self.identity
        about = {"display_name": self.name}
        if found is not None:
            about.update(key=found.key, flavor_id=found.flavor_id, version=found.version)
        task = CopyTask(self.source, self.dest_path, about=about)
        if found is not None:
            # No address and no published checksum: nobody has said what this
            # file should be. What it is, the task finds out, and verifying it
            # asks the catalog.
            task._distro_meta = {**about, "filename": self.filename, "url": "", "sha256": ""}
        return task


def is_on(drive: str, path: str) -> bool:
    """Whether `path` is somewhere on the drive, or in the folder opened as one."""
    root, real = os.path.realpath(drive), os.path.realpath(path)
    try:
        if os.path.commonpath([os.path.normcase(root), os.path.normcase(real)]) \
                == os.path.normcase(root):
            return True
    except ValueError:
        pass                    # on another letter
    try:
        # The same drive can be there under a second letter or mount point.
        return os.path.ismount(root) and os.stat(root).st_dev == os.stat(real).st_dev
    except OSError:
        return False


class BringingIn:
    """The part of DashboardView that copies files onto the drive. Apart only
    to be read apart, as Transfers is."""

    _picked_from = ""           # the folder the last file was picked from

    def _add_file_dialog(self):
        with self._window_of_the_users():
            paths = self._ask_files()
            if paths:
                self._picked_from = os.path.dirname(paths[0])
                self.add_files(paths)
                self.show_downloads()

    def _ask_files(self) -> List[str]:
        start = self._picked_from or os.path.join(os.path.expanduser("~"), "Downloads")
        paths, _ = QFileDialog.getOpenFileNames(self, "Add File", start, FILE_FILTER)
        return paths

    def add_files(self, paths: List[str]):
        """Copy these onto the drive, and say which of them cannot be."""
        if self._closed or not self._drive_is_there():
            return
        self._next_action()
        if not self.is_writing:         # else it is read again to record them
            self.inventory_mgr.load()
        if self.inventory_mgr.unreadable:
            self._refresh_rows()
            self._say("Could not add it", UNREADABLE)
            return
        if not self.is_writing:
            self._take_in(map(self._incoming_from, paths))
            return
        # The drive takes its time to answer.
        workers.start(self.bridge, lambda: self.bridge.files_signal.emit(
            [self._incoming_from(path) for path in paths]))

    def _take_in(self, files: Iterable[Union[Incoming, str]]):
        """Put what add_files() was given in line."""
        if self._closed:
            return
        refused = []
        with self._several():
            for incoming in files:
                problem = incoming if isinstance(incoming, str) else self._claimed(incoming)
                if problem:
                    refused.append(problem)
                else:
                    self._enqueue_copy(incoming)
        self._refresh_rows()
        if refused:
            self._say("Not copied to the drive", questions.in_full(refused))

    def _incoming_from(self, path: str) -> Union[Incoming, str]:
        """What is to become of a file, or why nothing is."""
        name = os.path.basename(os.path.normpath(path))
        if os.path.isdir(path):
            return f"{name} is a folder. Add the images in it instead."
        if not is_bootable(name):
            return f"{name} is not an image Ventoy boots ({KINDS})."
        if is_on(self.drive_path, path):
            return f"{name} is on this drive already."
        try:
            size = os.path.getsize(path)
        except OSError as e:
            return f"Could not read {name}: {e.strerror or e}."
        if not size:
            return f"{name} is empty."

        identity = identify(name)
        recipe = offered(identity.key, identity.flavor_id) if identity else None
        if recipe is not None and name.lower().endswith(".iso"):
            # A browser saves the login page of a network under that name too.
            try:
                if not looks_like_iso(path):
                    return f"{name} is not an ISO image, although its name says so."
            except OSError as e:
                return f"Could not read {name}: {e.strerror or e}."
        manager = self.inventory_mgr
        if recipe is None or self._folder_problem() and self._boots_from_menu_root():
            # Not into Managed_ISOs either where Ventoy does not look.
            incoming = Incoming(path, os.path.join(manager.menu_root(), name), size, None, name)
        else:
            incoming = Incoming(path, os.path.join(manager.managed_dir, name), size, identity,
                                catalog_name(recipe, identity.flavor_id))
        return self._claimed(incoming) or self._taken(incoming) or incoming

    def _boots_from_menu_root(self) -> bool:
        """Whether Ventoy looks in the folder that is there for the rest. With
        a search root set for one boot mode alone it does not, and then an ISO
        would lose its updates for nothing."""
        manager = self.inventory_mgr
        folder = os.path.relpath(manager.menu_root(), manager.ventoy_root).replace(os.sep, "/")
        return not manager.ventoy_config.folder_problem("/" if folder == "." else f"/{folder}")

    @staticmethod
    def _taken(incoming: Incoming) -> str:
        """Asks the drive whether there is a file of that name, and says so."""
        return (f"The drive has a file named {incoming.filename} already, which was not "
                "replaced." if os.path.lexists(incoming.dest_path) else "")

    def _claimed(self, incoming: Incoming) -> str:
        """What of VEIM's own keeps it from being copied now, "" for nothing."""
        name, dest = incoming.filename, os.path.normcase(incoming.dest_path)
        if any(os.path.normcase(other.dest_path) == dest for other in self._incoming.values()):
            return f"{name} is being copied already."
        if incoming.identity is not None:
            found = incoming.identity
            if (found.key, found.flavor_id) in self._unfinished_editions():
                return (f"{incoming.name} is being downloaded. Cancel that first, or add {name} "
                        "when it has finished.")
        return ""

    def _unfinished_editions(self) -> set:
        """What is being downloaded, paused downloads included: those still
        have an ISO to replace, and may have deleted it."""
        paused = [task.about for task in self._paused.values()]
        return self._busy_editions() | {(a.get("key"), a.get("flavor_id")) for a in paused}

    # -- in its turn -------------------------------------------------------------

    @staticmethod
    def _copy_key(dest_path: str) -> str:
        return f"copy::{os.path.normcase(dest_path)}"

    def _enqueue_copy(self, incoming: Incoming):
        # Never the key of a record: an ISO that is there already stays, and
        # what arrives gets a row of its own.
        ck = self._copy_key(incoming.dest_path)
        place = self._remove_download_card(ck)      # of an attempt that failed
        self._failures.pop(ck, None)
        self._incoming[ck] = incoming
        self.active_tasks[ck] = None
        token = self._download_tokens[ck] = object()
        self._add_copy_card(ck, incoming, place)
        self.queue.add(ck, lambda: self._begin_copy(ck, token), expected=incoming.size)

    def _add_copy_card(self, ck: str, incoming: Incoming, place: int):
        card = DownloadingCard(
            key=incoming.identity.key if incoming.identity else "",
            distro_name=incoming.name, flavor_name="",
            on_cancel=lambda: self._cancel_download(ck),
            on_start=lambda: self._copy_again(incoming),
            kind=os.path.splitext(incoming.filename)[1][1:].upper())
        self._show_download_card(ck, card, place)

    def _copy_again(self, incoming: Incoming):
        """Try Again on one that failed."""
        if not self._drive_is_there():
            return
        self._next_action()
        problem = self._claimed(incoming)
        if not problem and not self.is_writing:     # else asked when its turn comes
            problem = self._taken(incoming)
        if problem:
            self._say("Not copied to the drive", problem)
            return
        self._enqueue_copy(incoming)
        self._refresh_rows()

    def _begin_copy(self, ck: str, token: object):
        incoming = self._incoming[ck]
        self.download_cards[ck].begin_download()
        # Others have had their turn since it was asked for.
        if self.is_writing:
            workers.start(self.bridge, lambda: self._prepare_copy(ck, token, incoming))
        else:
            self._prepare_copy(ck, token, incoming)

    def _prepare_copy(self, ck: str, token: object, incoming: Incoming):
        """On either thread; the drive is asked."""
        problem = self._taken(incoming) or too_large_for(self.drive_path, incoming.size)
        if problem:
            self._report_setup_error(ck, token, problem)
            return
        try:
            task = incoming.task()
            task.needed_bytes = incoming.size
            self._look_ahead(task)
        except Exception as e:
            log.exception(f"Could not prepare the copy of {incoming.source}: {e}")
            self._report_setup_error(ck, token, describe_failure(e))
            return
        self.bridge.ready_signal.emit(ck, token, task)

    @staticmethod
    def is_copy(task: Optional[DownloadTask]) -> bool:
        return isinstance(task, CopyTask)

    def running_copies(self) -> List[str]:
        return [ck for ck in self.running_downloads() if ck in self._incoming]

    def _copy_landed(self, ck: str, task: CopyTask):
        """What a download of the same file had left gave way to it."""
        if self.queue.holds(ck):        # not one that was cancelled too late
            self._copies_landed += 1
        for ck in [ck for ck, f in self._failures.items()
                   if f.part == task.dest_path + PART_SUFFIX]:
            if ck in self.download_cards and self._failed_row(ck):
                del self._failures[ck]
                self._remove_download_card(ck)

    def _new_incoming(self) -> Dict[str, Incoming]:
        self._copies_landed = 0     # of this round
        return {}
