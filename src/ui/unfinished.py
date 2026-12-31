"""Downloads that stopped part of the way: paused, failed, or left on the drive
by a VEIM that was closed. What had arrived is kept, and starting the download
again goes on from there.
"""
import os
import time
from dataclasses import dataclass, replace
from typing import Callable, Dict, List, Optional, Set, Tuple

from PySide6.QtWidgets import QProgressBar, QVBoxLayout

from src.core import definitions
from src.core.definitions import identify
from src.core.downloader import DownloadTask, Partial, discard_partial, find_partials, read_meta
from src.core.inventory import SETTLE_SECONDS
from src.core.logger import log
from src.core.recipe_base import is_older
from src.ui import file_watch
from src.ui.components import Row, amount, make_button, take_away
from src.ui.download_queue import GONE
from src.ui.editions import catalog_name, offered


def percent(done: int, total: int) -> int:
    return min(100, int(done / total * 100)) if total > 0 else 0


def how_far(word: str, done: int, total: int) -> str:
    """"Paused at 63%  ·  3.1 of 4.9 GB"."""
    if total <= 0:
        return f"{word}  ·  {amount(done)}"
    return f"{word} at {percent(done, total)}%  ·  {amount(done, total)}"


def arrived(task: DownloadTask) -> Tuple[int, int]:
    """How much of a transfer is there, and of how much. One that is still
    waiting for its mirror counts nothing yet, but may have a file to go on
    with."""
    done, total = task.downloaded_bytes, task.total_bytes
    try:
        done = max(done, os.path.getsize(task.part_path))
    except OSError:
        return done, total
    return done, total or (read_meta(task.meta_path) or {}).get("total", 0)


@dataclass(frozen=True)
class Leftover:
    """A partial file on the drive, and the edition it belongs to."""
    partial: Partial
    key: str = ""               # "" when that cannot be told
    flavor_id: str = ""
    name: str = ""
    version: str = ""
    outdated: bool = False      # the drive has this release, or a later one

    @property
    def edition(self) -> Tuple[str, str]:
        return self.key, self.flavor_id


def find_copies(folder: str) -> List[Leftover]:
    """What a VEIM that was killed while it copied a file into `folder` left."""
    if not os.path.isdir(folder):
        return []
    return [_a_copy(partial) for partial in find_partials(folder) if partial.is_copy]


def _a_copy(partial: Partial) -> Leftover:
    return Leftover(partial, partial.key, partial.flavor_id,
                    partial.display_name or partial.filename)


def _edition_of(partial: Partial) -> Tuple[str, str]:
    """As the catalog has it now: an edition can move to another entry while
    its download waits."""
    edition = partial.key, partial.flavor_id
    return definitions.get().moved_flavors.get(edition, partial.key), partial.flavor_id


def find_leftovers(folder: str) -> List[Leftover]:
    """What is there to go on with, or to discard."""
    return find_unfinished(folder)[0]


def find_unfinished(folder: str) -> Tuple[List[Leftover], List[Leftover]]:
    """find_leftovers() and find_copies(), having looked once."""
    found: List[Leftover] = []
    copies: List[Leftover] = []
    if not os.path.isdir(folder):
        return found, copies    # nothing was ever downloaded to this drive
    for partial in find_partials(folder):
        if partial.is_copy:
            copies.append(_a_copy(partial))
            continue
        (key, flavor_id), version = _edition_of(partial), partial.version
        if not key:
            # From a VEIM that wrote nothing down beside it - or a browser's,
            # which is not to be offered while it is still being written.
            try:
                if time.time() - os.path.getmtime(partial.path) < SETTLE_SECONDS:
                    continue
            except OSError:
                continue
            identity = identify(partial.filename)
            if identity is not None:
                key, flavor_id, version = identity.key, identity.flavor_id, identity.version
        recipe = offered(key, flavor_id) if key else None
        name = catalog_name(recipe, flavor_id) if recipe else partial.display_name
        found.append(Leftover(partial, key, flavor_id, name or partial.filename, version))
    return found, copies


@dataclass
class Failure:
    """What the row of a failed transfer tells. How much is kept changes while
    it stands there: the drive comes back, or a copy takes the file over."""
    reason: str
    target: Optional[Tuple[str, str]] = None
    task: Optional[DownloadTask] = None
    is_copy: bool = False       # which leaves nothing: what is there is a download's
    also: str = ""              # said last
    part: str = ""              # the partial file it left
    kept: bool = False          # and whether that is still there
    replaces: Optional[str] = None      # the ISO it was to replace, "" for none


class LeftoverRow(Row):
    """A download that was under way when VEIM last let go of the drive."""

    def __init__(self, leftover: Leftover, on_resume: Callable[[Leftover], None],
                 on_discard: Callable[[Leftover], None], parent=None):
        super().__init__(parent)
        self.leftover = leftover
        self.icon.set_distro(leftover.key)
        if self.icon.pixmap().isNull():
            self.icon.setText("ISO")
        partial = leftover.partial
        self.title.setText(leftover.name)
        bits = [how_far("Copy interrupted" if partial.is_copy else "Interrupted",
                        partial.size_bytes, partial.total_bytes)]
        if partial.version:
            bits.append(f"Version {partial.version}")
        self.meta.hint = partial.filename + (
            "\nThe drive has this release already, or a later one." if leftover.outdated else "")
        self.meta.setText("  ·  ".join(bits))

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.setRange(0, 100)
        self.progress.setValue(percent(partial.size_bytes, partial.total_bytes))
        self.text_col.addWidget(self.progress)
        self.progress.setVisible(partial.total_bytes > 0)

        self.btn_resume = make_button("Resume", "tonal", lambda: on_resume(leftover))
        self.btn_resume.setToolTip(
            "Go on from where it stopped, or fetch the newer release if there is one"
            if partial.url else
            # Written by an older VEIM, which kept no record of what it is.
            "Go on from where it stopped. Without a checksum from the project, or with a newer "
            "release, it starts over.")
        self.add_action(self.btn_resume)
        self.btn_resume.setVisible(not partial.is_copy and not leftover.outdated
                                   and offered(leftover.key, leftover.flavor_id) is not None)
        self.btn_discard = make_button("Discard", "danger", lambda: on_discard(leftover))
        self.btn_discard.setToolTip("Delete what has arrived so far from the drive")
        self.add_action(self.btn_discard)


class Leftovers:
    """The rows of what was found on the drive, in a layout of their own."""

    def __init__(self, layout: QVBoxLayout, on_resume: Callable[[Leftover], None],
                 on_discard: Callable[[Leftover], None]):
        self.layout = layout
        self._on_resume, self._on_discard = on_resume, on_discard
        self.rows: Dict[str, LeftoverRow] = {}      # by the path of the partial file

    def show(self, leftovers: List[Leftover]):
        wanted = {found.partial.path: found for found in leftovers}
        for path, row in list(self.rows.items()):
            if wanted.get(path) != row.leftover:
                del self.rows[path]
                take_away(row, self.layout)
        for index, (path, found) in enumerate(wanted.items()):
            if path not in self.rows:
                self.rows[path] = LeftoverRow(found, self._on_resume, self._on_discard)
                self.layout.insertWidget(index, self.rows[path])


class Unfinished:
    """The part of DashboardView that stops downloads and goes on with them.
    Apart only to be read apart, as Transfers is."""

    def _pause_download(self, ck: str):
        task, row = self.active_tasks.get(ck), self._row_of(ck)
        if task is None or row is None:
            return
        task.stop()
        if not task.is_stopped:
            return              # too late: it is on the drive, and about to be recorded
        self._let_go_of(ck)
        self._paused[ck] = task
        if task.overall is not None:
            row.pause(f"Paused at {int(task.overall * 100)}%", int(task.overall * 100))
        else:
            # Its own count where the drive would keep the answer waiting.
            done, total = ((task.downloaded_bytes, task.total_bytes) if self.is_writing
                           else arrived(task))
            row.pause(how_far("Paused", done, total), percent(done, total))
        target = self.download_targets.pop(ck, None)
        if target:
            self.download_ended.emit(target[0], target[1], False, "")
        self._refresh_rows()
        self.queue.end(ck, GONE)

    def _find_leftovers(self) -> List[Leftover]:
        if self.away:
            return []
        return [replace(found, outdated=self._is_outdated(found))
                for found in find_leftovers(self.inventory_mgr.managed_dir)]

    def _is_outdated(self, found: Leftover) -> bool:
        """Whether going on with it could only end in _not_newer()."""
        for ck, item in self.inventory_mgr.items.items():
            if (item.key, item.flavor_id) != found.edition or not found.version:
                continue
            if is_older(found.version, item.version):
                return True
            card = self.cards.get(ck)
            if item.version == found.version and not (card and card.wants_replacement):
                return True
        return False

    def _failure_text(self, ck: str, leftovers: List[Leftover]) -> str:
        """Why it failed, and what is there to go on with as of now."""
        failure = self._failures[ck]
        if failure.is_copy:
            leftovers = []
        elif failure.task is not None:
            leftovers = [f for f in leftovers if f.partial.path == failure.task.part_path]
        else:
            # It never got as far as a file: that of an earlier attempt.
            leftovers = [f for f in leftovers
                         if f.edition == failure.target and not f.outdated]
        kept = max((f.partial for f in leftovers), key=lambda p: p.size_bytes, default=None)
        failure.kept = kept is not None
        failure.part = kept.path if kept else failure.part
        return " ".join(text for text in (
            failure.reason, f"{amount(kept.size_bytes, kept.total_bytes)} kept." if kept else "",
            failure.also) if text)

    def _failed_row(self, ck: str):
        """The row that tells about this failure, None once it has gone or is
        about something else."""
        row = self.download_cards.get(ck) or self.cards.get(ck)
        return row if row is not None and row.error else None

    def _spoken_for(self) -> Set[str]:
        """Partial files a row already tells about, or was told not to."""
        return (self._dismissed | {task.part_path for task in self._paused.values()}
                | {failure.part for ck, failure in self._failures.items()
                   if failure.kept and self._failed_row(ck)})

    def _refresh_leftovers(self):
        """List the partial files no transfer of this window accounts for:
        now, or while the drive is being written to, once it has answered."""
        if not self.away:
            manager = self.inventory_mgr
            parts = [failure.part for failure in self._failures.values() if failure.kept]
            if self.is_writing:
                items = {ck: replace(item) for ck, item in manager.items.items()}
                self.files.request(lambda: file_watch.look(
                    manager, find_unfinished, find_copies, parts, items))
            else:
                self._show_leftovers(file_watch.look(manager, find_unfinished, find_copies, parts, {}))
        self._sync_downloads_heading()

    def _show_leftovers(self, files: file_watch.Files):
        leftovers = [replace(found, outdated=self._is_outdated(found)) for found in files.leftovers]
        for ck, failure in self._failures.items():
            row = self._failed_row(ck)
            if row and not (failure.kept and failure.part in files.there):
                row.reword_error(self._failure_text(ck, leftovers))
        paths, busy = self._spoken_for(), self._busy_editions()
        paths |= {task.part_path for task in self._threads          # begun since the look
                  if not task.done.is_set()}
        # One pulled out with the drive has a row of its own that says so.
        copies = [found for found in files.copies
                  if self._copy_key(found.partial.dest_path) not in self.download_cards]
        self.leftovers.show([
            found for found in [*leftovers, *copies]
            if found.partial.path not in paths and found.edition not in busy])

    def _on_files_seen(self, files: file_watch.Files):
        """What a thread has found while downloads were writing."""
        if self._closed or self.away:
            return
        self._show_leftovers(files)
        written = self._being_written()
        for ck, problem in files.problems.items():
            card = self.cards.get(ck)
            if (card is not None and card.item.filename.lower() not in written
                    and card.item == files.items.get(ck)):
                card.set_size_problem(problem)
        self._sync_downloads_heading()
        self._refresh_empty(bool(self.cards or self.unmanaged_rows or self.download_cards
                                 or self.leftovers.rows or not self.listing.known))

    def _resume_leftover(self, leftover: Leftover):
        recipe = offered(leftover.key, leftover.flavor_id)
        if recipe is None:
            return
        self._on_catalog_install_request(recipe, leftover.flavor_id,
                                         ck=self._key_to_go_on_with(leftover))

    def _key_to_go_on_with(self, leftover: Leftover) -> str:
        """An update goes on on the row of the ISO it set out to replace. With
        none to replace, or with that one gone, it replaces nothing: another
        of the same edition may be there because somebody wants it there."""
        manager, named = self.inventory_mgr, leftover.partial.replaces
        if named is not None:
            return manager.key_for_file(named) or manager.spare_key(*leftover.edition)
        # Not written down by older versions. Then as Update All chooses.
        best = ""
        for ck, item in manager.items.items():
            if (item.key, item.flavor_id) != leftover.edition:
                continue
            other = manager.items.get(best)
            if other is None or other.held and not item.held or (
                    other.held == item.held and is_older(other.version, item.version)):
                best = ck
        return best

    def _discard_leftover(self, leftover: Leftover):
        if not self._drive_is_there():
            return
        with self._first_on_drive():
            error = discard_partial(leftover.partial)
            self._refresh_rows()
        self._say("Could not discard", error)

    def _discard_outdated(self, task: DownloadTask):
        """A release has arrived: what older attempts at the same edition left
        is of no use to anybody. Only what VEIM is known to have written."""
        about = getattr(task, "about", None) or {}
        if not about.get("key"):
            return
        paused = {t.part_path for t in list(self._paused.values())}
        for partial in find_partials(self.inventory_mgr.managed_dir):
            if (not partial.is_copy and _edition_of(partial) == (about["key"],
                                                                about.get("flavor_id"))
                    and partial.path not in paused
                    and not is_older(about.get("version", ""), partial.version)):
                error = discard_partial(partial)
                if error:
                    log.warning(error)
                else:
                    log.info(f"Discarded {partial.path}: {about.get('version')} has arrived")
