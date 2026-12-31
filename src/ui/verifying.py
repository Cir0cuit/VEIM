"""The library's part in reading images back: which can be, and what comes of it."""
import os
import threading
from collections import Counter
from typing import Iterable, List

from PySide6.QtWidgets import QApplication

from src.ui import verdicts
from src.ui.distro_card import DistroCard
from src.ui.editions import offered
from src.ui.verifier import Job, Verdict, Verifier


class Verifying:
    """The part of DashboardView that verifies. Apart only to be read apart, as
    Transfers is."""

    def _new_verifier(self) -> Verifier:
        verifier = Verifier()
        verifier.progressed.connect(self._on_verify_progress)
        verifier.answered.connect(self._on_verdict)
        verifier.finished.connect(self._on_verify_finished)
        self._verdicts: Counter = Counter()     # of this round
        return verifier

    def _being_written(self) -> set:
        """The names of the files downloads are writing, or have just written."""
        tasks = [t for t in self.active_tasks.values() if t is not None]
        return {os.path.basename(t.dest_path).lower() for t in [*tasks, *self._threads]}

    def _can_verify(self, card: DistroCard) -> bool:
        filename = card.item.filename
        return not (card.is_downloading or card.is_paused or card.is_verifying
                    or self.inventory_mgr.unreadable
                    or filename in self.inventory_mgr.awaiting      # deleted to make room
                    or filename.lower() in self._being_written())

    def _verifiable(self) -> List[str]:
        pending = self.verifier.pending
        return [self._key_of(card) for card in self._rows_in_order()
                if self._can_verify(card) and self._key_of(card) not in pending]

    def _verify(self, cks: Iterable[str]):
        if not self._drive_is_there():
            return
        self._next_action()
        for ck in cks:
            card = self.cards.get(ck)
            if card is None or ck in self.verifier.pending or not self._can_verify(card):
                continue
            if not self.verifier.is_busy:
                self._verdicts.clear()
            item = card.item
            card.await_verify()
            self.verifier.add(Job(
                ck, os.path.join(self.inventory_mgr.managed_dir, item.filename), item.filename,
                item.version, item.vouched_digest, offered(item.key, item.flavor_id),
                item.flavor_id, own=item.digest))
        self._refresh_subtitle()

    def _verify_all(self):
        self._verify(self._verifiable())

    def _stop_verifying(self, *cks: str):
        """Leave these out, those of them that are to be verified at all."""
        for ck in cks:
            known, card = self.verifier.drop(ck), self.cards.get(ck)
            if card is not None and (known or card.is_verifying):
                card.end_verify()
            if known:
                self._refresh_subtitle()

    def _stop_all_verifying(self) -> List[threading.Event]:
        """Each event is set once a file is closed."""
        pending = self.verifier.pending
        closed = self.verifier.stop()
        for ck in pending:
            if ck in self.cards:
                self.cards[ck].end_verify()
        self._refresh_subtitle()
        return closed

    def _stop_verifying_file(self, path: str):
        """A download is about to write this file."""
        name = os.path.basename(path).lower()
        cks = [ck for ck, card in self.cards.items() if card.item.filename.lower() == name]
        if cks:
            self._stop_verifying(*cks)

    # -- what comes back -------------------------------------------------------

    def _on_verify_progress(self, ck: str, fraction: object):
        # The last one of a reading that was broken off may still be on its way.
        if ck in self.cards and self.verifier.pending[:1] == [ck]:
            started = not self.cards[ck].is_verifying
            self.cards[ck].show_verify(fraction)
            if started:
                self._refresh_subtitle()

    def _on_verdict(self, job: Job, verdict: Verdict):
        card, item = self.cards.get(job.ck), self.inventory_mgr.items.get(job.ck)
        if card is None:
            return
        # Asked of the drive itself, also while downloads write to it: pulled
        # out, it is the drive that could not be read, and not this ISO.
        there = self.inventory_mgr.present()
        if not there:
            self.check_drive.emit()
        if item is None or item.filename != job.filename or not there or self.away:
            # There is another file behind that row by now, or none at all,
            # which the page says.
            card.end_verify()
            return
        manager = self.inventory_mgr
        if verdict.problem:
            self._verdicts["problem"] += 1
            card.end_verify(problem=verdict.problem)
        elif verdict.intact is False:
            self._verdicts["damaged"] += 1
            with self._first_on_drive():
                manager.set_damaged(job.ck)
            card.end_verify(damaged=True)
        elif verdict.intact is None and manager.size_problem(item):
            # Not the file that was recorded: its checksum is worth nothing.
            self._verdicts["unknown"] += 1
            card.end_verify(note=verdicts.NOTHING_TO_COMPARE)
        else:
            how, note = (("unchanged", verdicts.UNCHANGED) if verdict.unchanged
                         else ("intact", verdicts.INTACT) if verdict.intact
                         else ("unknown", verdicts.NONE_KNOWN))
            self._verdicts[how] += 1
            with self._first_on_drive():
                manager.set_verified(job.ck, verdict.digest, verdict.published,
                                     verdict.size_bytes)
            card.end_verify(note=note)
        self._note_problem()
        self._refresh_rows(about=job.ck)

    def _on_verify_finished(self):
        """Say what came of many; of one alone its row does."""
        if self.verifier.asked > 1 and self._verdicts:
            self._tell_result(verdicts.of_many(self._verdicts))
            window = self.window()
            if not window.isActiveWindow():
                QApplication.alert(window)
        self._refresh_subtitle()

    def _verify_text(self) -> str:
        """How far a round of more than one is, for the line under the heading."""
        asked, left = self.verifier.asked, len(self.verifier.pending)
        if not left or asked < 2:
            return ""
        text = f"Verifying {asked - left + 1} of {asked}"
        damaged = self._verdicts["damaged"]
        return f"{text}  ·  {damaged} damaged" if damaged else text
