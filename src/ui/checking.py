"""The library's update checks: asking, counting, and what was found before."""
import time
from typing import Iterable, List

from src.core import check_memory, settings
from src.core.check_memory import Found
from src.core.inventory import InventoryItem
from src.ui.distro_card import DistroCard
from src.ui.editions import offered
from src.ui.library_summary import OFFLINE, checks_found
from src.ui.update_checks import Answer

CHECK_ALL_TEXT = "Check All Updates"
CHECK_ALL_BUSY_TEXT = "Checking…"

# With "check when a drive opens", answers younger than this will do.
FRESH_SECONDS = 6 * 3600


class Checking:
    """The part of DashboardView that looks for updates. Apart only to be read
    apart, as Transfers is."""

    # -- asking ------------------------------------------------------------------

    def _handle_single_check(self, item: InventoryItem, card: DistroCard):
        ck = self._key_of(card)
        self._next_action()
        self._offline = False
        self._refresh_subtitle()
        recipe = offered(item.key, item.flavor_id)
        if not recipe:
            self._on_check_slot(ck, "Unknown", "")
            return
        self.checks.request(ck, recipe, item.flavor_id)

    def _handle_check_all(self):
        self._check(self.cards)

    def _check(self, cks: Iterable[str]):
        """Check these rows, going through the row so it shows that it is asking.

        This used to call the check directly. The rows kept whatever they said
        last time, so a second press changed nothing on screen until - and
        unless - an answer came back different.
        """
        self._next_action()
        asked: List[DistroCard] = []
        for ck in cks:
            card = self.cards[ck]
            if card.is_downloading or card.is_paused or card.retired:
                continue
            # All of them registered first: a row with no recipe answers at once.
            self._pending_checks.add(ck)
            asked.append(card)
        self._checks_asked = len(self._pending_checks)
        for card in asked:
            card.start_check()      # a row already checking just keeps waiting
        self._sync_check_all()
        self._refresh_subtitle()

    def _sync_check_all(self):
        """The header button is its own busy indicator, like each row's pill."""
        busy = bool(self._pending_checks)
        if busy and self.btn_check_all.isVisible():
            # Hold the width so the shorter label does not shift the header.
            self.btn_check_all.setMinimumWidth(self.btn_check_all.width())
        with self._check_focus.kept([self.btn_check_all]):
            self.btn_check_all.setText(CHECK_ALL_BUSY_TEXT if busy else CHECK_ALL_TEXT)
            self.btn_check_all.setEnabled(
                not busy and any(not c.retired for c in self.cards.values()))

    # -- answers -----------------------------------------------------------------

    def _on_answer(self, ck: str, answer: Answer):
        self._on_check_slot(ck, answer.version, answer.reason, answer.offline)

    def _on_check_slot(self, ck: str, version: str, reason: str = "", offline: bool = False):
        if self._closed:
            return
        self._offline = offline
        card = self.cards.get(ck)
        if card:
            card.set_status_result(version, reason, offline)
            if not card.check_failed:
                self._remember(card.item.key, card.item.flavor_id, version)
        if ck in self._pending_checks:
            self._pending_checks.discard(ck)
            if not self._pending_checks:
                self._look_for_updates_again()
                self._add_to_result()
        self._sync_check_all()
        self._refresh_subtitle()

    def _add_to_result(self):
        """A round of checks is over, and the line under the heading is about
        something else that ended meanwhile: it says both."""
        if self._landed_text:
            self._landed_text = "  ·  ".join(t for t in (
                self._landed_text, OFFLINE if self._offline else "",
                checks_found(self.cards.values(), len(self._updatable()), self._offline)) if t)

    def _got_through(self):
        """A download has shown that there is a connection after all."""
        if self._offline:
            self._offline = False
            self._refresh_subtitle()

    # -- what was found before ---------------------------------------------------

    def _remember(self, key: str, flavor_id: str, version: str):
        found = Found(str(version), time.time())
        self._found[(key, flavor_id)] = found
        check_memory.remember([((key, flavor_id), found)])

    def _recall(self, card: DistroCard):
        """Give a new row the last answer about its edition."""
        found = self._found.get((card.item.key, card.item.flavor_id))
        if found:
            card.recall(found.version, found.at)

    def _check_on_open(self):
        """Look for updates by itself, where the user has asked for that."""
        if self._closed or self.away or not settings.get("check_on_open", False):
            return
        now = time.time()
        stale = [ck for ck, card in self.cards.items() if now - card.checked_at > FRESH_SECONDS]
        if stale:
            self._check(stale)
