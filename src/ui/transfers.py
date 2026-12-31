"""The library's downloads: from the button to the ISO in the inventory.

What touches the drive or the network for long runs on a thread and reports
back through a signal; everything that decides or deletes happens on the UI
thread, which is the only one that knows what the user has said meanwhile.
"""
import contextlib
import os
import threading
from dataclasses import dataclass
from typing import Callable, List, Optional, Set, Tuple, Union

from PySide6.QtWidgets import QMessageBox

from src.core.downloader import (
    DISCONNECTED, REPLACES, DownloadTask, describe_failure, free_for_download, going_first,
    probe_size, reserve, reserved_bytes, too_large_for)
from src.core.drive import FAT_FILESYSTEMS, FAT_MAX_FILE_BYTES
from src.core import settings
from src.core.definitions import registry
from src.core.inventory import MANAGED_DIRNAME
from src.core.logger import log
from src.core.recipe_base import DistroRecipe, ScrapeError, is_older
from src.core.torrent import TorrentTask
from src.core.unpacking import UnpackingTask
from src.core.windows_image import EsdTask
from src.ui import download_queue, questions, workers
from src.ui.components import is_stalled, take_away
from src.ui.distro_card import DistroCard
from src.ui.download_queue import DownloadQueue
from src.ui.downloading_card import DownloadingCard
from src.ui.editions import catalog_name, offered
from src.ui.explain import explain_lookup
from src.ui.library_summary import landed
from src.ui.unfinished import Failure

# Whoever gives addresses out one at a time is asked one at a time.
_resolving = threading.Lock()

ASIDE_TEXT = "Waiting for the others, needs the space of the old ISO"


@dataclass(frozen=True)
class SpacePlan:
    """An update that fits on the drive only once the ISO it replaces is gone."""
    needed: int         # bytes the new release still has to write
    free: int           # free bytes, less what other transfers will take
    old_path: str       # the ISO on the drive now
    old_size: int
    resumes: bool = True    # whether a failed download can be gone on with


class NoRoom(str):
    """Why an update does not fit, not even in place of its old ISO. That can
    change, while others are being downloaded."""


def _gb(n: int) -> str:
    return f"{n / (1024 ** 3):.2f} GB"


class Transfers:
    """The half of DashboardView that downloads. Its state, signals and rows
    are the view's; it is apart only to be read apart."""

    def _look_ahead(self, task: DownloadTask):
        """Ask the drive on a worker thread what the window has to know before
        `task` starts, and would wait for while others write."""
        there = os.path.lexists(task.dest_path)
        task.seen = there, self.free_bytes() + reserved_bytes(device=task.device)

    def free_bytes(self) -> int:
        """Free space for one more download. Raises OSError without a drive."""
        return free_for_download(self.drive_path)

    # ------------------------------------------------- one window at a time

    def free_as_seen(self) -> int:
        """free_bytes() without asking the drive: as of the last look at it.
        Good enough to say whether something fits. OSError when not known."""
        info = self.drive_info
        if info is None or self.away:
            raise OSError("not known")
        return info.free_bytes - reserved_bytes()

    def is_too_large(self, size: int) -> bool:
        """For one file on this drive, as FAT32 has it."""
        info = self.drive_info
        return (info is not None and info.filesystem.lower() in FAT_FILESYSTEMS
                and size > FAT_MAX_FILE_BYTES)

    def _ask_in_turn(self, ask: Callable[[], None]):
        """Run `ask`, which opens a window nobody pressed a button for: now, or
        when the one that is open has been answered."""
        self._to_ask.append(ask)
        self._ask_next()

    def _ask_next(self):
        if self._asking:
            return
        self._asking = True
        try:
            while self._to_ask:
                self._to_ask.pop(0)()
        finally:
            self._asking = False

    def ask_first(self, leaving: Callable[[], bool]) -> bool:
        """The answer to the question whether to leave this drive. Whatever
        else there is to ask waits for it: what `leaving` says is lost has to
        stay true while it is read. After a yes it is not asked at all."""
        with self._window_of_the_users():
            yes = leaving()
            if yes:
                self._to_ask.clear()
        return yes

    @contextlib.contextmanager
    def _window_of_the_users(self):
        """In this block a window may be open that the user asked for. What
        wants to ask of its own accord waits until that is dealt with."""
        before, self._asking = self._asking, True
        try:
            yield
        finally:
            self._asking = before
            self._ask_next()

    # -------------------------------------------------------- whose turn it is

    is_queueing = False         # more are about to be put in line: see _several()

    def _new_queue(self) -> DownloadQueue:
        queue = DownloadQueue(ready=self._drive_is_there, parent=self)
        queue.turns_changed.connect(self._show_turns)
        queue.progressed.connect(self._show_stalls)
        queue.finished.connect(self._on_round_finished)
        queue.only_aside.connect(lambda: self._ask_in_turn(self._settle_aside))
        return queue

    @property
    def is_writing(self) -> bool:
        """Whether a transfer is at work, also one that was called off and has
        not stopped yet. The drive then takes its time to answer."""
        return any(not task.done.is_set() for task in self._threads)

    def names_in_use(self) -> Set[str]:
        """The files downloads are writing, or have written just now."""
        return {os.path.basename(task.dest_path) for task in self._threads}

    def _show_stalls(self):
        """A transfer whose mirror has gone silent says nothing itself."""
        for ck, task in self.active_tasks.items():
            if task is not None and is_stalled(task):
                self._on_progress_slot(ck, task)

    def _on_round_finished(self, done: int, failed: int):
        # Each was flushed before it was reported. That leaves the inventory,
        # without which the drive does not know what it holds.
        copies, self._copies_landed = self._copies_landed, 0
        if done and not self.inventory_mgr.unrecorded:
            self._tell_result(landed(done - copies, copies, failed))
        self._refresh_subtitle()

    def _show_turns(self):
        for position, ck in enumerate(self.queue.waiting, start=1):
            self._show_waiting(ck, download_queue.waiting_text(position))

    def _show_waiting(self, ck: str, text: str):
        row = self._row_of(ck)
        if row is not None:
            row.set_waiting(text)
        target = self.download_targets.get(ck)
        if target:
            self.download_waiting.emit(*target, text)

    def running_downloads(self) -> List[str]:
        """The keys of those that have had their turn: what leaving would stop."""
        return [ck for ck in self.active_tasks if not self.queue.is_waiting(ck)]

    def _busy_editions(self) -> Set[Tuple[str, str]]:
        """The editions being downloaded, as (distro key, flavor id)."""
        return {self.download_targets[ck] for ck in self.active_tasks
                if ck in self.download_targets}

    def _on_catalog_install_request(self, recipe: DistroRecipe, flavor_id: str,
                                    ck: str = ""):
        """Put a download in line. `ck` names the installed row it replaces.

        The catalog knows only a distro and a flavor, which is the plain
        composite key. A row passes its own key, because a second ISO of the
        same distro and flavor is filed under a longer one - and its update
        used to run on, and then overwrite, the first ISO's row instead.
        """
        ck = ck or self.inventory_mgr._composite_key(recipe.key, flavor_id)

        if ck in self.active_tasks:
            # Already running; the row is showing its progress already.
            return
        if not self._drive_is_there():
            return
        if not self.is_writing:         # else it waits, and is read again to record it
            self.inventory_mgr.load()
        if ck in self.cards and ck not in self.inventory_mgr.items:
            self._refresh_rows()        # its file is gone, and so is its row
        if self.inventory_mgr.unreadable:
            # Before gigabytes arrive that could not be recorded.
            self._refresh_rows()
            self.download_ended.emit(
                recipe.key, flavor_id, False,
                "VEIM's list of the ISOs on this drive could not be read. The Downloaded "
                "page has the way out.")
            return
        self._enqueue(recipe, flavor_id, ck)

    def _updatable(self) -> List[str]:
        """The rows Update All is about. Of several ISOs of one edition only the
        newest, and none once one has the new release: the others would each
        fetch the same file again."""
        there = {(c.item.key, c.item.flavor_id, c.item.version) for c in self.cards.values()}
        coming, newest = self._unfinished_editions(), {}
        for ck, card in self.cards.items():
            item = card.item
            edition = item.key, item.flavor_id
            if (not card.wants_update or card.is_checking or edition in coming
                    or (*edition, card.latest) in there):
                continue
            other = newest.get(edition)
            if other is None or is_older(self.cards[other].item.version, item.version):
                newest[edition] = ck
        return list(newest.values())

    def _handle_update_all(self):
        if not self._drive_is_there():
            return
        if not self.is_writing:         # else each is read again to record it
            self.inventory_mgr.load()   # once for all of them
        self._refresh_rows()            # which also says so when that failed
        if self.inventory_mgr.unreadable:
            return
        with self._several():
            for ck in self._updatable():
                item = self.cards[ck].item
                recipe = offered(item.key, item.flavor_id)
                if recipe:
                    self._enqueue(recipe, item.flavor_id, ck, unattended=True)

    @contextlib.contextmanager
    def _several(self):
        """Many downloads are put in line in this block. What each would bring
        up to date - the turns, the partial files on the drive, the counts, the
        drive's free space - is done once, at the end."""
        self.is_queueing = True
        try:
            with self.queue.several():
                yield
        finally:
            self.is_queueing = False
        self._refresh_leftovers()
        self._refresh_subtitle()
        self.drive_changed.emit()

    def _enqueue(self, recipe: DistroRecipe, flavor_id: str, ck: str, unattended: bool = False):
        # A failed or paused attempt stays on screen. Asking again goes on with
        # it, and used to be swallowed because that row still held the key.
        self._next_action()
        before = self._was_to_replace(ck)
        place = self._remove_download_card(ck)
        self._paused.pop(ck, None)
        self._failures.pop(ck, None)

        item, row = self.inventory_mgr.items.get(ck), self.cards.get(ck)
        if (place >= 0 and item is not None and before is not None
                and item.filename.lower() != before.lower()):
            # It had a row of its own, and since then another ISO has come by
            # this key: adopted, say. That one is not this download's to replace.
            ck, item, row = self.inventory_mgr.spare_key(recipe.key, flavor_id), None, None
            if ck in self.active_tasks:
                return
        self._stop_verifying(ck)
        self._replaces[ck] = item.filename if item else ""
        if row is not None and row.wants_replacement:
            self._again.add(ck)
        self.download_targets[ck] = (recipe.key, flavor_id)
        self.active_tasks[ck] = None
        token = self._download_tokens[ck] = object()
        self.download_started.emit(recipe.key, flavor_id)

        if row is not None:
            # Replacing an ISO that has a row: the row is the progress display.
            row.begin_download()
            if not self.is_queueing:
                self._refresh_subtitle()
        else:
            # Named as its row will be once it lands: "Ubuntu Desktop", not
            # "Ubuntu (Ubuntu Desktop)".
            self._add_download_card(recipe, flavor_id, ck, place)
        if not self.is_queueing:
            self._refresh_leftovers()   # it goes on with one of them, perhaps

        self.queue.add(ck, lambda: self._begin(recipe, flavor_id, ck, token),
                       expected=item.size_bytes if item else 0, unattended=unattended)

    def _was_to_replace(self, ck: str) -> Optional[str]:
        """The file that the last attempt under this key set out to replace,
        "" for none; None when there was no attempt."""
        if ck in self._paused:
            return self._paused[ck].about.get(REPLACES)
        return self._failures[ck].replaces if ck in self._failures else None

    def _begin(self, recipe: DistroRecipe, flavor_id: str, ck: str, token: object):
        """Its turn has come: find out what the release is, and fetch it. Also
        for one that had it before, since what was found then may be hours old."""
        row = self._row_of(ck)
        if row is not None:
            row.begin_download()
        self.download_waiting.emit(recipe.key, flavor_id, "")
        flavor_name = next((f.name for f in recipe.get_flavors() if f.id == flavor_id),
                           flavor_id.title())
        workers.start(self.bridge, self._worker_fetch_and_start_download, recipe, flavor_id,
                      flavor_name, catalog_name(recipe, flavor_id), ck, token,
                      ck in self._agreed)

    # ------------------------------------------------------ worker threads

    def _space_plan(self, ck: str, task: DownloadTask) -> Union[None, str, SpacePlan]:
        """Whether the transfer fits, before it starts.

        None when it does, or when the size cannot be learned - the transfer
        then checks itself once it knows. A SpacePlan when it fits only with
        the ISO it replaces deleted first. A message when it fits either way not.
        """
        size = (task.size() if isinstance(task, (TorrentTask, UnpackingTask, EsdTask))
                else probe_size(task.url, session=task.session))
        if size <= 0:
            return None
        # Before any talk of making room: none would help.
        too_large = too_large_for(self.drive_path, size)
        if too_large:
            return too_large
        already = os.path.getsize(task.part_path) if os.path.exists(task.part_path) else 0
        (self._from_zero.discard if task.can_pause else self._from_zero.add)(ck)
        # What the UI thread then plans again with, and reserves.
        task.needed_bytes = size - already
        return self._plan_now(ck, task.needed_bytes)

    def _plan_now(self, ck: str, needed: int,
                  free: Optional[int] = None) -> Union[None, str, SpacePlan]:
        """_space_plan() once it is known how much there is to write. On either
        thread: what is free changes with every transfer that is let in. `free`
        is how much there is, when that is known."""
        free = self.free_bytes() if free is None else free
        if needed <= free:
            return None
        item = self.inventory_mgr.items.get(ck)
        old_path = os.path.join(self.inventory_mgr.managed_dir, item.filename) if item else ""
        old_size = os.path.getsize(old_path) if old_path and os.path.exists(old_path) else 0
        if old_size and needed <= free + old_size:
            return SpacePlan(needed=needed, free=free, old_path=old_path, old_size=old_size,
                             resumes=ck not in self._from_zero)
        problem = (f"Not enough space on the drive: {_gb(needed)} needed, "
                   f"{_gb(max(free, 0))} free.")
        return NoRoom(problem) if old_size else problem

    def _not_newer(self, ck: str, version: str) -> str:
        """Why `version` is no update for the ISO on the drive, "" when it is.

        A project's mirrors can be out of step on release day: one answered the
        check, and another, still behind, answers now.
        """
        item = self.inventory_mgr.items.get(ck)
        if item is None:
            # It replaces none, but one of its kind can have turned up since.
            there = {(i.key, i.flavor_id, str(i.version).strip())
                     for i in self.inventory_mgr.get_all_items()}
            if (*self.download_targets.get(ck, ()), str(version).strip()) in there:
                return f"{version} is on the drive already."
            return ""
        if is_older(version, item.version):
            return (f"The mirror offers {version} now, which is older than the "
                    f"{item.version} on the drive. Try again later.")
        if str(version).strip() == str(item.version).strip() and ck not in self._again:
            return f"The mirror offers {version} now, which is on the drive already."
        return ""

    def _report_setup_error(self, ck: str, token: object, message: str):
        """Worker thread: a transfer cancelled meanwhile has nowhere to say it."""
        if self._download_tokens.get(ck) is token:
            self.bridge.error_signal.emit(ck, message)

    def _worker_fetch_and_start_download(self, recipe: DistroRecipe, flavor_id: str,
                                         flavor_name: str, dname: str, ck: str,
                                         token: object = None, may_delete: bool = False):
        """`may_delete`: the old ISO goes first if there is no other way, so
        nothing short of the mirror sending the new one will do."""
        try:
            log.info(f"Fetching download info for {recipe.name} ({flavor_id})...")
            info = recipe.fetch_download_info(flavor_id)
        except Exception as e:
            # The recipe refused to guess, or tripped. Surface why, so the user
            # knows this is an upstream problem and not a silent stale download.
            if isinstance(e, ScrapeError):
                log.warning(f"Could not resolve a current download for {recipe.name}: {e.reason}")
            else:
                log.exception(f"Looking up {recipe.name} failed: {e}")
            self._report_setup_error(ck, token, explain_lookup(e))
            return
        try:
            problem = self._not_newer(ck, info.version)
            if problem:
                self._report_setup_error(ck, token, problem)
                return
            if info.resolve is not None:
                try:
                    with _resolving:
                        if self._download_tokens.get(ck) is not token:
                            return      # called off meanwhile: nothing is asked for it
                        info.url = info.resolve()
                except ScrapeError as e:
                    log.warning(f"No address for {recipe.name}: {e.reason}")
                    self._report_setup_error(ck, token, str(e.reason))
                    return
            if not info.url:
                self._report_setup_error(ck, token,
                                         f"Could not resolve download URL for {recipe.name}")
                return

            fname = info.filename or f"{recipe.key}_{flavor_id}.iso"
            about = {"key": recipe.key, "flavor_id": flavor_id, "display_name": dname,
                     "version": info.version}
            # Pass the published checksum through so the finished file is
            # verified before it is promoted to a bootable .iso.
            details = dict(url=info.url,
                           dest_path=os.path.join(self.inventory_mgr.managed_dir, fname),
                           sha256=info.sha256, archive=info.archive, about=about)
            task = (TorrentTask(**details) if info.torrent
                    else EsdTask(sha1=info.sha1, **details) if info.esd
                    else UnpackingTask(member=info.member, sha1=info.sha1, **details) if info.archive
                    else DownloadTask(**details))
            task._distro_meta = {**about, "filename": fname, "url": info.url,
                                 "sha256": info.sha256}
            plan = self._space_plan(ck, task)
            if isinstance(plan, str) and not isinstance(plan, NoRoom):
                self._report_setup_error(ck, token, plan)
                return
            problem = task.try_out() if may_delete else ""
            if problem:
                self._report_setup_error(ck, token, problem)
                return
            self._look_ahead(task)
            # Started on the UI thread, which is the only one that knows whether
            # this transfer was cancelled while the recipe was still resolving.
            if plan is None:
                self.bridge.ready_signal.emit(ck, token, task)
            else:
                self.bridge.space_signal.emit(ck, token, task, plan)
        except Exception as e:
            log.exception(f"Download setup failed for {recipe.name}: {e}")
            self._report_setup_error(ck, token, describe_failure(e)
                                     if self.inventory_mgr.present() else DISCONNECTED)

    # --------------------------------------- thread-safe slots (main loop)

    def _updating_row(self, ck: str) -> Optional[DistroCard]:
        """The installed row showing this transfer, if it is shown on one."""
        row = self.cards.get(ck)
        return row if row is not None and (row.is_downloading or row.is_paused) else None

    def _row_of(self, ck: str) -> Union[None, DistroCard, DownloadingCard]:
        """Where this transfer is shown."""
        return self.download_cards.get(ck) or self._updating_row(ck)

    def _add_download_card(self, recipe: DistroRecipe, flavor_id: str,
                           ck: str, place: int = -1) -> DownloadingCard:
        card = DownloadingCard(
            key=recipe.key,
            distro_name=catalog_name(recipe, flavor_id),
            flavor_name="",
            on_cancel=lambda: self._cancel_download(ck),
            on_pause=lambda: self._pause_download(ck),
            on_start=lambda: self._on_catalog_install_request(recipe, flavor_id, ck=ck),
        )
        self._show_download_card(ck, card, place)
        return card

    def _show_download_card(self, ck: str, card: DownloadingCard, place: int = -1):
        self.download_cards[ck] = card
        self.download_layout.insertWidget(place, card)
        self._sync_downloads_heading()
        self._show_list(True)

    def _move_to_downloads(self, ck: str):
        """The ISO this update was to replace is gone from the drive, and its
        row with it. The transfer is not, and must stay in reach."""
        key, flavor_id = self.download_targets[ck]
        recipe = registry().get_recipe(key)
        if recipe is None:
            return
        card = self._add_download_card(recipe, flavor_id, ck)
        if self.active_tasks[ck] is not None:
            card.begin_transfer(self.active_tasks[ck].can_pause)
        elif ck in self._aside:
            self._show_waiting(ck, ASIDE_TEXT)
        self._show_turns()

    def _remove_download_card(self, ck: str) -> int:
        """Returns where it was, -1 when there was none."""
        place, dcard = -1, self.download_cards.pop(ck, None)
        if dcard:
            place = self.download_layout.indexOf(dcard)
            take_away(dcard, self.download_layout)
        self._sync_downloads_heading()
        return place

    def _sync_downloads_heading(self):
        self.lbl_downloads.setVisible(bool(self.download_cards or self.leftovers.rows))

    def _may_start(self, ck: str, token: object, task: DownloadTask) -> bool:
        """Whether this transfer is still wanted and possible. When it is
        not possible, its row says why."""
        if self._closed or self._download_tokens.get(ck) is not token:
            # Cancelled during "Starting…". Starting it anyway ran a whole
            # download nobody could see or stop.
            return False
        if any(other is not None and other.dest_path == task.dest_path
               for other in self.active_tasks.values()):
            # Two rows of one distro resolve to the same file. A second writer
            # on its .part would corrupt both.
            self._on_error_slot(ck, "This ISO is already being downloaded.")
            return False
        if not self._drive_is_there():
            self._on_error_slot(ck, DISCONNECTED)
            return False
        name = os.path.basename(task.dest_path)
        taken = (task.seen[0] if self._was_seen(task)
                 else not self.is_copy(task) and os.path.lexists(task.dest_path))
        if (taken and not self.is_copy(task)
                and not self.inventory_mgr.may_overwrite(name)):
            # Said now, not after gigabytes, and before an old ISO goes for it.
            self._on_error_slot(ck, f"{MANAGED_DIRNAME} has a file named {name} already, which "
                                    "VEIM does not manage. It was not replaced.")
            return False
        return True

    def _was_seen(self, task: DownloadTask) -> bool:
        """Whether _look_ahead() has to do: nobody waits for a busy drive. The
        transfer looks again itself."""
        return self.is_writing and getattr(task, "seen", None) is not None

    def _plan_again(self, ck: str, needed: int,
                    task: Optional[DownloadTask] = None) -> Union[None, str, SpacePlan]:
        """_plan_now() for a slot, where an error has nowhere to go."""
        try:
            free = (task.seen[1] - reserved_bytes(device=task.device)
                    if task is not None and self._was_seen(task) else None)
            return self._plan_now(ck, needed, free)
        except OSError as e:
            return describe_failure(e)

    def _on_ready_slot(self, ck: str, token: object, task: DownloadTask):
        if (not self._may_start(ck, token, task) or self._ask_if_kept(ck, token, task)
                or self._ask_to_share(ck, token, task)):
            return
        needed = getattr(task, "needed_bytes", 0)
        # Another transfer may have been let in since the worker looked.
        plan = self._plan_again(ck, needed, task) if needed else None
        if plan is None:
            self._start(ck, task, needed)
        elif isinstance(plan, str) and not isinstance(plan, NoRoom):
            self._on_error_slot(ck, plan)
        else:
            self._on_space_slot(ck, token, task, plan)

    _shares = False         # agreed to, also where that could not be saved

    def _agreed_to_share(self) -> bool:
        return self._shares or settings.get("bittorrent", False)

    def _ask_to_share(self, ck: str, token: object, task: DownloadTask) -> bool:
        """BitTorrent shows strangers the user's address and has them give
        parts of the image on, which is asked about before the first time.
        True when the transfer is not to go on for now."""
        if not isinstance(task, TorrentTask) or self._agreed_to_share():
            return False
        self._ask_in_turn(lambda: self._settle_sharing(ck, token, task))
        return True

    def _settle_sharing(self, ck: str, token: object, task: DownloadTask):
        if not self._may_start(ck, token, task):
            return
        # Another one may have asked while this waited for its turn.
        yes = self._agreed_to_share() or questions.ask_bittorrent(
            self, task.about.get("display_name") or "This ISO")
        if yes:
            self._shares = True
            settings.set("bittorrent", True)
        if self._may_start(ck, token, task):
            if yes:
                self._on_ready_slot(ck, token, task)
            else:
                self._cancel_download(ck)

    def _start(self, ck: str, task: DownloadTask, needed: int):
        self._stop_verifying_file(task.dest_path)
        if not self.is_copy(task):
            # Another file of that name can still turn up while it runs.
            task.overwrites = self.inventory_mgr.may_overwrite(os.path.basename(task.dest_path))
        self.active_tasks[ck] = task
        self.queue.attach(ck, task)
        if needed:
            # Before the thread does it: the next plan is made on this one.
            reserve(task, needed)

        self._threads[task] = task.about[REPLACES] = self._replaces.get(ck, "")
        row = self._row_of(ck)
        if row is not None:
            row.begin_transfer(task.can_pause)

        def _completed(success: bool, msg: str):
            # Here and not in the window, which would stand still meanwhile.
            with self._ends:
                closed = self._closed
                if success:
                    self._record_here(ck, task)
            if not closed:
                self.bridge.complete_signal.emit(ck, success, msg, task)

        workers.keep(self.bridge, task.done.is_set)
        task.start_async(
            progress_callback=lambda t: self.bridge.progress_signal.emit(ck, t),
            completion_callback=_completed,
        )
        self._ask_about_list(ck, task)

    def _on_progress_slot(self, ck: str, task: DownloadTask):
        # A report can still be on its way when the user pauses or cancels.
        if self._closed or task.halted or self.active_tasks.get(ck) is not task:
            return
        if task.speed_mbps > 0 and not self.is_copy(task):
            self._got_through()
        row = self._row_of(ck)
        if row is not None:
            row.update_progress(task)

        target = self.download_targets.get(ck)
        if target:
            # The transfer itself, so the catalog says exactly what the rows here do.
            self.download_progress.emit(target[0], target[1], task)

    def _on_error_slot(self, ck: str, err_msg: str):
        """The transfer is over without an image."""
        if self._closed:
            return
        target, task = self.download_targets.pop(ck, None), self.active_tasks.get(ck)
        self._failures[ck] = Failure(err_msg, target, task, is_copy=ck in self._incoming,
                                     replaces=self._replaces.get(ck))
        # While others write, how much of it is kept is said once a thread has
        # looked: _refresh_leftovers() below has one look.
        told = self._failure_text(ck, [] if self.is_writing else self._find_leftovers())
        self._let_go_of(ck)

        dcard = self.download_cards.get(ck)
        if dcard:
            dcard.show_error(told)
        row = self._updating_row(ck)
        if row:
            row.end_download(False, told)
            self._refresh_subtitle()

        if target:
            self.download_ended.emit(target[0], target[1], False, err_msg)
        else:
            self.drive_changed.emit()       # the catalog has nothing to hear
        self._forget_reclaimed(ck, failed=True)
        if self.inventory_mgr.unreadable:
            self._refresh_rows()
        self._refresh_leftovers()
        self.queue.end(ck, download_queue.FAILED)

    def _let_go_of(self, ck: str):
        """The key is free again. Leaving it behind made a retry look like a
        download that was already running."""
        self.active_tasks.pop(ck, None)
        self._download_tokens.pop(ck, None)
        self._replaces.pop(ck, None)
        self._aside.pop(ck, None)
        for said in (self._agreed, self._again, self._may_replace):
            said.discard(ck)
        self._incoming.pop(ck, None)

    def _record(self, ck: str, task: Optional[DownloadTask],
                replaces: Optional[str]) -> Tuple[str, str]:
        """Put an image that has arrived into the inventory, on any thread.
        Returns why it is not in there, "" when it is, and what else the drive
        did not take."""
        with self.inventory_mgr.lock, going_first(task):
            problem, trouble = self._put_on_record(ck, task, replaces)
            if not problem:
                path = self._path_on_drive(task) if task is not None else ""
                if path and self._add_to_list and self._can_be_listed(path):
                    self.inventory_mgr.show_in_menu(path)
                    trouble = " ".join(filter(None, (trouble, self.inventory_mgr.last_error)))
                self._discard_outdated(task)
        return problem, trouble

    def _put_on_record(self, ck: str, task: Optional[DownloadTask],
                       replaces: Optional[str]) -> Tuple[str, str]:
        meta = getattr(task, "_distro_meta", None)
        if not meta:
            return "", ""
        manager = self.inventory_mgr
        size = os.path.getsize(task.dest_path) if os.path.exists(task.dest_path) else 0
        problem = manager.add_or_update(
            key=meta["key"],
            flavor_id=meta["flavor_id"],
            display_name=meta["display_name"],
            version=meta["version"],
            filename=meta["filename"],
            size_bytes=size,
            sha256=meta["sha256"],
            url=meta["url"],
            digest=task.digest,
            replaces=replaces,
            # The record this transfer set out to replace, which for a second
            # ISO of one distro is not the distro-and-flavor one.
            ck=ck if ck in manager.items else "",
        )
        if not any(i.filename == meta["filename"] for i in manager.items.values()):
            return problem or "It could not be added to VEIM's list.", manager.last_error
        return "", manager.last_error

    def _path_on_drive(self, task: DownloadTask) -> str:
        """Where its image goes, as Ventoy and ventoy.json know it."""
        path = os.path.relpath(task.dest_path, self.inventory_mgr.ventoy_root)
        return "/" + path.replace(os.sep, "/")

    def _record_here(self, ck: str, task: DownloadTask):
        """_record() on the thread of the transfer, also when the view is closed
        by now: the drive would otherwise hold an ISO nobody knows."""
        try:
            self._recorded[task] = result = self._record(ck, task, self._threads.get(task))
        except Exception as e:      # then once more, from _complete()
            log.exception(f"Could not record {task.dest_path}: {e}")
            return
        if result[0]:
            log.warning(f"{task.dest_path} is on the drive, but not in the inventory: "
                        f"{result[0]}")

    def _on_complete_slot(self, ck: str, success: bool, msg: str,
                          task: Optional[DownloadTask] = None):
        """A transfer has ended. Without `task` it is the one running as `ck`."""
        if self._closed:
            return              # recorded by its own thread
        with going_first(task or self.active_tasks.get(ck)):
            self._complete(ck, success, msg, task)

    def _complete(self, ck: str, success: bool, msg: str, task: Optional[DownloadTask]):
        running = self.active_tasks.get(ck)
        task = task or running
        replaces = self._threads.pop(task, self._replaces.get(ck))
        recorded = self._recorded.pop(task, None)
        late = task is not running
        if late:
            # Cancelled, and cleared away then. By now the same key may belong
            # to a new attempt, which this must not be mistaken for.
            if not success:
                self._refresh_leftovers()       # some of its files are gone only now
                self._refresh_subtitle()
                if not self._threads:
                    self.all_stopped.emit()
                return
            # The cancel came too late, so this is an update like any other -
            # and what a new attempt would only fetch again.
            if running is not None:
                running.cancel()
        if success:
            problem, trouble = recorded or self._record(ck, task, replaces)
            success, msg = not problem, problem or msg
            if success:
                self._note_problem(trouble)
                if self._add_to_list is None and task is not None:
                    self._list_later(self._path_on_drive(task))
        if not success:
            self._on_error_slot(ck, msg or "Download interrupted")
            if late:
                self._note_problem()    # there may be no row to say it on
            return

        self._let_go_of(ck)
        self._paused.pop(ck, None)      # when the pause came too late
        self._reclaimed.discard(ck)
        meta = getattr(task, "_distro_meta", None)
        if self.is_copy(task):
            self._copy_landed(ck, task)
        elif meta:
            # As good an answer as a check's.
            self._got_through()
            self._remember(meta["key"], meta["flavor_id"], meta["version"])
        row = self._updating_row(ck)
        self._remove_download_card(ck)
        if row:
            row.end_download(True, version=getattr(task, "_distro_meta", {}).get("version", ""))

        # Report the outcome before refreshing: a row still marked as
        # downloading would ignore the refresh and keep its progress bar.
        target = self.download_targets.pop(ck, None)
        if target:
            self.download_ended.emit(target[0], target[1], True, msg)

        if trouble or not meta:
            # An old ISO may still be there, or there is one VEIM does not manage.
            self.refresh_installed_list()
        else:
            self._refresh_rows(about=ck)
        self.queue.end(ck, download_queue.DONE)

    def cancel_by_flavor(self, key: str, flavor_id: str):
        """Cancel a transfer addressed the way the catalog knows it."""
        # Whichever rows are fetching this flavor: the catalog shows one
        # progress bar for it, and its Cancel has to stop what that bar shows.
        running = [ck for ck, target in self.download_targets.items()
                   if target == (key, flavor_id)]
        for ck in running or [self.inventory_mgr._composite_key(key, flavor_id)]:
            self._cancel_download(ck)

    def _cancel_download(self, ck: str):
        # One still in line has no task: what an earlier attempt left on the
        # drive is not discarded by calling this one off.
        task = self.active_tasks.get(ck) or self._paused.pop(ck, None)
        if task:
            with self._first_on_drive():        # a paused one deletes its files here
                task.cancel()
            if not task.is_cancelled:
                return          # too late: it is on the drive, and about to be recorded
        self._let_go_of(ck)

        target = self.download_targets.pop(ck, None)
        if target:
            # Without a message: the user knows, and it is not a failure.
            self.download_ended.emit(target[0], target[1], False, "")
        failure = self._failures.pop(ck, None)
        if failure is not None and isinstance(failure.task, EsdTask):
            # What it keeps is on this computer, where no row would tell of it.
            failure.task.cancel()
        if failure is not None and failure.kept:
            # It is told about again when the drive is opened.
            self._dismissed.add(failure.part)
        self._remove_download_card(ck)
        row = self._updating_row(ck)
        if row:
            row.end_download(False)
        # Cancelled on purpose, after being told what that would leave.
        self._forget_reclaimed(ck)
        self._refresh_rows(about=ck)
        self.queue.end(ck, download_queue.GONE)

    # ----------------------------------------------- the user's image_list

    def _ask_about_list(self, ck: str, task: DownloadTask):
        """With an image_list in ventoy.json, Ventoy shows nothing that is not
        in it. Asked with the first new download on such a drive, once it runs:
        the user is still here, and nothing waits for the answer."""
        if (self._replaces.get(ck) or self._add_to_list is not None
                or not self._can_be_listed(self._path_on_drive(task))):
            return              # an update goes where the ISO it replaces was
        self._ask_in_turn(self._settle_list)

    def _settle_list(self):
        if self._add_to_list is not None:
            return              # answered while this one waited
        self._add_to_list = self._ask_list()
        waiting, self._unlisted = self._unlisted, []
        waiting = [path for path in waiting if self._can_be_listed(path)]
        if waiting and self._add_to_list:
            with self._first_on_drive():
                self.inventory_mgr.show_in_menu(*waiting)
            self._note_problem()
        if waiting and not self._closed:
            self._refresh_rows()

    def _ask_list(self) -> bool:
        return questions.ask(
            self, "Boot menu", "Add new ISOs to the boot menu?",
            "ventoy.json on this drive has an image_list, and Ventoy shows only the images "
            "in it. VEIM can add each ISO it puts on the drive to that list. Otherwise it is "
            "on the drive, but not in the boot menu.",
            "Add to Boot Menu", "Leave It Out", QMessageBox.Icon.Question)

    def _list_later(self, path: str):
        """An image has landed before it was answered what to do with it."""
        if self._can_be_listed(path):
            self._unlisted.append(path)
