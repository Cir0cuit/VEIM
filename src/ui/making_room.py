"""Updates that fit on the drive only once the ISO they replace is gone.

Whoever has just pressed Update is asked at once. One that had to wait for its
turn, or came with Update All, is set aside: the others go first, which may
make the room for it, and what still does not fit then is asked about in one
question. Those run one at a time, because each needs what the one before it
has freed.
"""
from typing import Dict, List, Tuple, Union

from PySide6.QtWidgets import QApplication

from src.core.definitions import registry
from src.core.downloader import DownloadTask
from src.core.inventory import InventoryItem
from src.ui import questions
from src.ui.transfers import SpacePlan, _gb

ASIDE_TEXT = "Waiting for the others, needs the space of the old ISO"


class MakingRoom:
    """The part of DashboardView that deletes an old ISO ahead of its
    replacement. Apart only to be read apart, as Transfers is."""

    # -- one update, asked for just now --------------------------------------

    def _on_space_slot(self, ck: str, token: object, task: DownloadTask,
                       plan: Union[str, SpacePlan]):
        """The new release does not fit beside the old one."""
        if self.queue.is_unattended(ck):
            if self._may_start(ck, token, task):
                self._set_aside(ck, token, task, task.needed_bytes)
        elif isinstance(plan, str):
            if self._may_start(ck, token, task):
                self._on_error_slot(ck, plan)
        else:
            self._ask_in_turn(lambda: self._make_room(ck, token, task, plan.needed))

    def _make_room(self, ck: str, token: object, task: DownloadTask, needed: int):
        """Ask whether the old ISO may go first, and start the transfer.

        The plan is made again before the question and before the deletion:
        with two updates on a full drive, the second old ISO used to be deleted
        although the first update had taken the room by then.
        """
        if not self._may_start(ck, token, task):
            return
        plan = self._plan_again(ck, needed)
        if isinstance(plan, SpacePlan):
            agreed = self._ask_reclaim(self.inventory_mgr.items[ck], plan)
            if not self._may_start(ck, token, task):
                return
            if not agreed:
                self._on_error_slot(ck, self._declined(plan))
                return
            plan = self._plan_again(ck, needed)
        self._start_by(plan, ck, task, needed)

    def _start_by(self, plan: Union[None, str, SpacePlan], ck: str, task: DownloadTask,
                  needed: int):
        """Start the transfer, deleting the old ISO where `plan` says so."""
        if isinstance(plan, str):
            self._on_error_slot(ck, plan)
            return
        if plan is not None:
            error = self.inventory_mgr.make_room(ck)
            if error:
                self._on_error_slot(ck, error)
                return
            self._note_problem()
            self._reclaimed.add(ck)
        self._start(ck, task, needed)
        if plan is not None:
            self._refresh_rows()        # the drive map still has the old ISO

    @staticmethod
    def _declined(plan: SpacePlan) -> str:
        return (f"Not enough space for the new release beside the current one: "
                f"{_gb(plan.needed)} needed, {_gb(max(plan.free, 0))} free.")

    def _ask_reclaim(self, item: InventoryItem, plan: SpacePlan) -> bool:
        """Delete the old ISO first, so the new one fits? Its terms are plain:
        a failed download then leaves neither on the drive."""
        return questions.ask(
            self, "Low space on drive",
            f"Not enough space to download the new {item.display_name} beside the current one.",
            f"The update needs {_gb(plan.needed)} and the drive has {_gb(max(plan.free, 0))} "
            f"free. Deleting {item.filename} ({_gb(plan.old_size)}) first would make room.\n\n"
            "If the download then fails or is cancelled, neither the old ISO nor the "
            "new one will be on the drive. A failed download keeps its partial file "
            "and resumes when started again; a cancelled one is discarded.",
            "Delete Old ISO and Download")

    # -- the ones set aside ---------------------------------------------------

    def _set_aside(self, ck: str, token: object, task: DownloadTask, needed: int):
        self._aside[ck] = (token, task, needed)
        self._show_waiting(ck, ASIDE_TEXT)
        self.queue.set_aside(ck)

    def _settle_aside(self):
        """Nothing else is left. Whatever fits by now runs without a question;
        the rest is asked about once."""
        if not self.queue.is_only_aside or not self._drive_is_there():
            return              # something was started since, which goes first
        plans: Dict[str, SpacePlan] = {}
        failures: Dict[str, str] = {}
        for ck, (_token, _task, needed) in self._aside.items():
            plan = self._plan_again(ck, needed)
            if plan is None:
                self.queue.take_back(ck, lambda ck=ck: self._run_aside(ck))
                return          # and then the others are looked at again
            if isinstance(plan, SpacePlan):
                plans[ck] = plan
            else:
                failures[ck] = plan
        if plans:
            QApplication.alert(self.window())       # nothing goes on without an answer
            if self._ask_reclaim_all(plans):
                self._agreed |= set(plans)
            else:
                failures.update((ck, self._declined(plan)) for ck, plan in plans.items())
        # Less what is over since: the drive may have been left under the question.
        for ck in plans:
            if ck in self._agreed and ck in self._aside:
                self.queue.take_back(ck, lambda ck=ck: self._run_aside(ck))
        for ck, failure in failures.items():
            if ck in self._aside:
                self._on_error_slot(ck, failure)

    def _run_aside(self, ck: str):
        """The turn of one that was set aside."""
        token, task, needed = self._aside.pop(ck)
        if not self._may_start(ck, token, task):
            return
        plan = self._plan_again(ck, needed)
        if isinstance(plan, SpacePlan) and ck not in self._agreed:
            # It fitted a moment ago, and nobody has agreed to a deletion.
            self._set_aside(ck, token, task, needed)
            return
        self._start_by(plan, ck, task, needed)

    def _ask_reclaim_all(self, plans: Dict[str, SpacePlan]) -> bool:
        items = self.inventory_mgr.items
        if len(plans) == 1:
            [(ck, plan)] = plans.items()
            return self._ask_reclaim(items[ck], plan)
        lines: List[Tuple[str, str]] = [
            (items[ck].display_name, f"{items[ck].filename} ({_gb(plan.old_size)})")
            for ck, plan in plans.items()]
        return questions.ask_reclaim_all(self, lines)

    # -- when it did not work out ---------------------------------------------

    def _forget_reclaimed(self, ck: str, reason: str = ""):
        """After a transfer whose old ISO was deleted up front ended without a
        new one: there is no file behind its row any more, and the row goes.
        The `reason` of a failure stays, among the downloads."""
        item = self.inventory_mgr.items.get(ck)
        if ck not in self._reclaimed or item is None:
            self._reclaimed.discard(ck)
            return
        self.inventory_mgr.remove_entry(ck, delete_file=False)
        if not self.inventory_mgr.present():
            return              # set_away() does it, once the drive is back
        self._reclaimed.discard(ck)
        self._refresh_rows()
        recipe = registry().get_recipe(item.key)
        if reason and recipe is not None:
            self._add_download_card(recipe, item.flavor_id, ck).show_error(
                f"{reason} The old ISO had been deleted to make room, so {item.display_name} "
                "is no longer on the drive.")
