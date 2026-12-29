"""How the library's list is sorted and filtered, and finding a row in it."""
from typing import Callable, Dict, Iterable, List

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QActionGroup, QCursor
from PySide6.QtWidgets import QMenu, QWidget

from src.core import settings
from src.ui.components import Button
from src.ui.distro_card import DistroCard
from src.ui.search import Query, scroll_list

NAME, SIZE, UPDATES = "name", "size", "updates"
SORTS = {NAME: "Name", SIZE: "Size", UPDATES: "Updates First"}

# From how many rows on the list can be filtered without asking for it: about
# two screens of them.
FILTER_FROM = 12


def arranged(cards: Dict[str, DistroCard], how: str, first: Iterable[str] = ()) -> List[str]:
    """The keys of the rows, top to bottom. `first` are those with an update,
    as of when that was last looked at."""
    names = {ck: ((card.item.display_name or card.item.key).casefold(), ck)
             for ck, card in cards.items()}
    if how == SIZE:
        return sorted(cards, key=lambda ck: (-cards[ck].item.size_bytes, names[ck]))
    if how == UPDATES:
        return sorted(cards, key=lambda ck: (ck not in first, names[ck]))
    return sorted(cards, key=lambda ck: names[ck])


class SortButton(Button):
    """Names the order the list is in, and offers the others."""

    def __init__(self, how: str, on_choice: Callable[[str], None], parent=None):
        super().__init__("", parent)
        self.setObjectName("sortBtn")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setMinimumHeight(34)
        menu = QMenu(self)
        group = QActionGroup(menu)
        for key, text in SORTS.items():
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(key == how)
            action.triggered.connect(lambda _=False, key=key: (self._name_it(key), on_choice(key)))
            group.addAction(action)
        self.setMenu(menu)
        self._name_it(how)

    def _name_it(self, how: str):
        self.setText(f"Sort: {SORTS[how]}")


class Arranging:
    """The part of DashboardView that sorts and filters. Apart only to be read
    apart, as Transfers is."""

    def _saved_sort(self) -> str:
        how = settings.get("sort", NAME)
        return how if how in SORTS else NAME

    def _choose_sort(self, how: str):
        settings.set("sort", how)
        self._sort, self._first = how, None
        self._draw_rows()
        self.scroll.verticalScrollBar().setValue(0)

    def _rows_in_order(self) -> List[DistroCard]:
        return [self.cards[ck] for ck in arranged(self.cards, self._sort, self._first or ())]

    def _look_for_updates_again(self):
        """With updates first, put the rows in that order anew. Not whenever
        one has changed: the row somebody is about to press something on would
        be gone from under the pointer."""
        self._first = None
        if self._sort == UPDATES:
            self._draw_rows()

    def _draw_rows(self):
        """Put the rows in order, and the blocks of the drive map with them."""
        if self._first is None:
            self._first = {ck for ck, card in self.cards.items() if card.wants_update}
        order = arranged(self.cards, self._sort, self._first)
        for index, ck in enumerate(order):
            card = self.cards[ck]
            if self.installed_layout.indexOf(card) != index:
                self.installed_layout.removeWidget(card)
                self.installed_layout.insertWidget(index, card)
        awaiting = self.inventory_mgr.awaiting
        self.drive_map.set_isos(
            # One deleted to make room takes none any more.
            (ck, item.key, item.display_name or item.key,
             0 if item.filename in awaiting else item.size_bytes)
            for ck, item in ((ck, self.cards[ck].item) for ck in order))

    def chain_tabs(self):
        """Tab goes through the page as it stands, not as it was made. Asked
        for with every Tab: rows come, go and change places all the time."""
        def rows(layout) -> List[QWidget]:
            return [button for i in range(layout.count())
                    for button in layout.itemAt(i).widget().buttons()]
        over_list = [self.filter, self.btn_sort, self.btn_update_all]
        order = [self.btn_adopt, self.btn_check_all, self.btn_add, self.btn_more,
                 *self.notices.buttons(), self.scroll,
                 *rows(self.download_layout), *rows(self.leftovers.layout),
                 *over_list, *rows(self.installed_layout), *rows(self.unmanaged_layout)]
        for before, after in zip(order, order[1:]):
            QWidget.setTabOrder(before, after)

    # -- filtering -------------------------------------------------------------

    def focus_filter(self) -> bool:
        """Put the keyboard into the filter, also in a list too short to have
        shown one. False when there is none worth searching: a few images VEIM
        does not manage are not."""
        if self.away or self.scroll.isHidden() or not self.cards and self.filter.isHidden():
            return False
        self._filter_asked = True
        self._refresh_filter()
        self.filter.setFocus()
        self.filter.selectAll()
        return True

    def _refresh_filter(self):
        """Show the rows that answer what is typed, all of them when nothing is."""
        rows = [*self.cards.values(), *self.unmanaged_rows.values()]
        if not rows:
            self.filter.clear()         # it would hide the next one to come
        text = self.filter.text().strip()
        self._house_filter()
        self.filter.setVisible(self._filter_asked or bool(text) or len(rows) >= FILTER_FROM)
        found = set()
        for loose in (False, True):
            query = Query(text, loose)
            found = {row for row in rows if query.matches(row.words())}
            if found:
                break
        for row in rows:
            row.setVisible(row in found)
        self.lbl_nothing.setText(f"Nothing in this list matches “{text}”.")
        self.lbl_nothing.setVisible(bool(text) and not found)
        if text:
            self.lbl_unmanaged.setVisible(
                not self.cards or any(row in found for row in self.unmanaged_rows.values()))
        elif rows:
            self.lbl_unmanaged.setVisible(bool(self.unmanaged_rows) or not self.listing.known)

    def _house_filter(self):
        """The filter stands over the first list there is. Its place used to go
        with the last managed ISO, and what it had hidden stayed hidden."""
        home = self.lbl_installed if self.cards else self.lbl_unmanaged
        if self.filter.parentWidget() is not home:
            focused = self.filter.hasFocus()
            home.add_action(self.filter, first=True)
            if focused:
                self.filter.show()
                self.filter.setFocus()

    def _on_filter(self):
        self._refresh_filter()
        self.scroll.verticalScrollBar().setValue(0)

    def _scroll_by(self, direction: int, page: bool):
        scroll_list(self.scroll, direction, page)

    # -- from the drive map ----------------------------------------------------

    def show_row(self, ck: str):
        """Bring the row of this ISO into view, and point it out."""
        card = self.cards.get(ck)
        if card is not None:
            self._bring_into_view(card)
            card.point_out()

    def show_downloads(self):
        """Bring what is running into view: the topmost of it, or of what
        waits when nothing runs. An update runs on its ISO's row, which can be
        anywhere in the list."""
        for cks in (self.running_downloads(), self.queue.waiting):
            rows = [row for row in map(self._row_of, cks) if row is not None]
            if rows:
                body = self.scroll.widget()
                self._bring_into_view(min(
                    rows, key=lambda row: (row.isHidden(), row.mapTo(body, QPoint()).y())))
                return

    def _bring_into_view(self, row: QWidget):
        if row.isHidden():
            self.filter.clear()
        # Where the row is after that is not known before it is laid out.
        self.scroll.widget().layout().activate()
        self.scroll.ensureWidgetVisible(row, 0, 24)
