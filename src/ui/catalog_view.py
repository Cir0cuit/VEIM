"""Distribution catalog.

Previously a modal dialog of ~280px cards, which showed roughly four of the 34
distributions per screen and offered no way to narrow the list even though the
registry has always exposed categories. Now a first-class page: search,
category chips, and rows compact enough to scan.
"""
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea,
    QFrame, QComboBox, QButtonGroup, QPushButton, QProgressBar, QMenu
)
from PySide6.QtCore import QObject, Qt, Signal

from src.core.cautions import caution_for
from src.core.downloader import DownloadTask, probe_size
from src.core.torrent import TorrentTask
from src.core.unpacking import UnpackingTask
from src.core.windows_image import EsdTask
from src.core.logger import log
from src.core.recipe_base import X86_64, DistroRecipe, FlavorInfo
from src.core.definitions import registry
from src.ui import questions
from src.ui.components import (
    CautionButton, Row, FlowLayout, FlavorCombo, StatusLine, SteadyFocus, make_button, EmptyState, restyle,
    set_button_kind, show_progress, with_key)
from src.ui.editions import ARCH_MACHINES, ARCH_NAMES, ARCH_STYLES, ARCH_WORDS, catalog_name, default_arch, for_arch
from src.ui.explain import explain_lookup
from src.ui.search import Query, SearchField, scroll_list

ALL = "All"
# A filter of the view's own, beside the registry's categories.
ON_DRIVE = "On this drive"

LOOK_UP_HINT = "Click to look up the current version and size"


def _size_text(size_bytes: int) -> str:
    gb = size_bytes / (1024 ** 3)
    return f"{gb:.1f} GB" if gb >= 1 else f"{size_bytes / (1024 ** 2):.0f} MB"


@dataclass
class Release:
    """The answer to a lookup, or the lack of one yet (`pending`)."""
    version: str = ""
    size_bytes: int = 0         # 0 when the mirror does not say
    error: str = ""
    pending: bool = False
    at: float = 0.0


class ReleaseLookup(QObject):
    """Finds out what an edition's current release is, one at a time.

    Only when asked: each answer costs requests to the project's servers, and
    asking for every row to fill in a line nobody reads would be rude.
    """

    KEEP_SECONDS = 600

    # From the worker thread; Qt delivers it on the thread of the view.
    _answered = Signal(str, str, object)
    changed = Signal(str)       # recipe key

    def __init__(self, parent=None):
        super().__init__(parent)
        self._releases: Dict[tuple, Release] = {}
        self._queue: list = []
        self._running = False
        self._lock = threading.Lock()
        self._answered.connect(self._keep)

    def get(self, key: str, flavor_id: str) -> Optional[Release]:
        release = self._releases.get((key, flavor_id))
        if release and not release.pending and time.monotonic() - release.at > self.KEEP_SECONDS:
            del self._releases[(key, flavor_id)]
            return None
        return release

    def request(self, recipe: DistroRecipe, flavor_id: str):
        known = self.get(recipe.key, flavor_id)
        if known and not known.error:
            return              # known, or being looked up
        self._releases[(recipe.key, flavor_id)] = Release(pending=True)
        with self._lock:
            self._queue.append((recipe, flavor_id))
            start = not self._running
            self._running = True
        if start:
            threading.Thread(target=self._work, daemon=True).start()
        self.changed.emit(recipe.key)

    def _keep(self, key: str, flavor_id: str, release: Release):
        release.at = time.monotonic()
        self._releases[(key, flavor_id)] = release
        self.changed.emit(key)

    # -- on the worker thread ---------------------------------------------

    def _work(self):
        while True:
            with self._lock:
                if not self._queue:
                    self._running = False
                    return
                recipe, flavor_id = self._queue.pop(0)
            release = self._look_up(recipe, flavor_id)
            try:
                self._answered.emit(recipe.key, flavor_id, release)
            except RuntimeError:
                return          # the view was closed in the meantime

    @staticmethod
    def _look_up(recipe: DistroRecipe, flavor_id: str) -> Release:
        try:
            info = recipe.fetch_download_info(flavor_id)
            size = (TorrentTask(info.url, "").size() if info.torrent
                    else EsdTask(info.url, "").size() if info.esd
                    else UnpackingTask(info.url, "", archive=info.archive, member=info.member).size()
                    if info.archive else probe_size(info.url) if info.url else 0)
            return Release(info.version, size)
        except Exception as e:
            log.warning(f"Could not look up {recipe.name} ({flavor_id}): {e}")
            return Release(error=explain_lookup(e))


class CatalogRow(Row):
    """One distribution, with an optional flavor selector."""

    def __init__(self, recipe: DistroRecipe,
                 on_install: Callable[[DistroRecipe, str], None],
                 installed_flavors: Optional[set] = None,
                 on_cancel: Optional[Callable[[DistroRecipe, str], None]] = None,
                 parent=None, lookup: Optional[ReleaseLookup] = None,
                 on_adopt: Optional[Callable[[DistroRecipe, str], None]] = None,
                 free_bytes: Optional[Callable[[], int]] = None,
                 too_large: Callable[[int], bool] = lambda size: False,
                 arch: str = X86_64):
        super().__init__(parent)
        self.recipe = recipe
        self.on_install = on_install
        self.on_cancel = on_cancel or (lambda r, f: None)
        self.on_adopt = on_adopt
        self.free_bytes, self.too_large = free_bytes, too_large
        self.lookup = lookup or ReleaseLookup(self)
        self._installed = installed_flavors or set()
        # flavor id -> a copy on the drive that VEIM does not manage
        self._on_drive: Dict[str, str] = {}

        # Before the title: setting it names the controls after subject().
        self._arch = arch
        # arch -> the edition last shown for it, to come back to
        self._shown_for: Dict[str, str] = {}
        # The editions for that processor: none hides the row.
        self.flavors: List[FlavorInfo] = self.flavors_for(arch)
        self.combo: Optional[FlavorCombo] = None

        self.icon.set_distro(recipe.key)
        self.title.setText(recipe.name)

        self.desc = QLabel(recipe.description)
        self.desc.setObjectName("rowDesc")
        self.desc.setWordWrap(True)
        self.text_col.addWidget(self.desc)
        self.meta.hide()

        if any(len(self.flavors_for(a)) > 1 for a in ARCH_NAMES):
            # As wide as its longest edition and no wider: a floor of 210px
            # left a three-letter list padded out to a field.
            self.combo = FlavorCombo()
            self.combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            self.combo.set_editions(self.flavors)
            self.combo.currentIndexChanged.connect(self._sync_state)
            # Only a choice made by hand, not one the search makes.
            self.combo.activated.connect(self._on_picked)
            self.add_action(self.combo)
            self.combo.setHidden(len(self.flavors) < 2)

        self.caution = CautionButton(self._tell_caution)
        self.add_action(self.caution)
        self.caution.hide()

        # What you already have should stand out in a long list.
        self.badge = QLabel("Downloaded")
        self.badge.setObjectName("installedBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.hide()
        self.add_action(self.badge)

        self.btn = make_button("Download", f"download-{arch}", self._on_button)
        self.btn.setMinimumWidth(118)
        self.add_action(self.btn)
        # The badge stands where the button would, at its size, so it reads as
        # the same control in another state and switching the selector between
        # an installed edition and another moves nothing.
        self.badge.setMinimumSize(self.btn.minimumWidth(), self.btn.minimumHeight())
        self.badge.setSizePolicy(self.btn.sizePolicy())

        # Progress for a transfer started from this row, so queueing one does
        # not mean leaving the catalog to watch it.
        self.progress = QProgressBar()
        self.progress.setObjectName("rowProgress")
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        self.progress.hide()
        self.text_col.addWidget(self.progress)

        self.note = StatusLine()
        self.note.setObjectName("rowMeta")
        self.note.hint = LOOK_UP_HINT
        self.note.hide()
        self.text_col.addWidget(self.note)

        for label in (self.title, self.desc, self.note):
            label.setCursor(Qt.CursorShape.PointingHandCursor)
        for label in (self.title, self.desc):
            label.setToolTip(LOOK_UP_HINT)
        self._pressed_text = False

        # flavor id -> its transfer, or None while the release is still being
        # looked up. Keyed per flavor so the selector always shows the state of
        # the edition on screen.
        self._downloading: Dict[str, Optional[DownloadTask]] = {}
        # Those of them whose turn has not come: what to say about that.
        self._waiting: Dict[str, str] = {}
        # flavor id -> why its last download failed. Per flavor for the same
        # reason: switching editions shows that edition's state, and only its.
        self._errors: Dict[str, str] = {}

        # The edition to go back to when the search ends, while there is one.
        self._before_search: Optional[str] = None
        self._picked = False        # chosen by hand during this search

        # The row itself takes the keyboard from a button that changes: Tab
        # goes on from there to what the row has now.
        self._focus = SteadyFocus(self)
        self._sync_state()

    # -- helpers ----------------------------------------------------------

    def flavors_for(self, arch: str) -> List[FlavorInfo]:
        return for_arch(self.recipe, arch)

    def _fill_combo(self):
        self.combo.set_editions(self.flavors)
        self.combo.setHidden(len(self.flavors) < 2)

    def set_arch(self, arch: str):
        """Show the editions for `arch`. Each processor keeps its choice."""
        if arch == self._arch:
            return
        self._shown_for[self._arch] = self._before_search or self.current_flavor()
        self._arch, self.flavors = arch, self.flavors_for(arch)
        # A search picks among the editions there are now.
        self._before_search, self._picked = None, False
        if self.combo is not None:
            blocked = self.combo.blockSignals(True)
            self._fill_combo()
            self._select(self._shown_for.get(arch, ""))
            self.combo.blockSignals(blocked)
        self._sync_state()

    def current_flavor(self) -> str:
        if self.combo is not None and self.flavors:
            return self.combo.currentData()
        return self.flavors[0].id if self.flavors else ""

    def subject(self) -> str:
        return catalog_name(self.recipe, self.current_flavor())

    @property
    def is_on_drive(self) -> bool:
        return any(f.id in self._installed or f.id in self._on_drive for f in self.flavors)

    def _adoptable(self, flavor: str) -> bool:
        return (self.on_adopt is not None and flavor in self._on_drive
                and flavor not in self._installed)

    def _sync_state(self):
        before = self.btn.text()
        with self._focus.kept((self.btn,)):
            self._render()
        if self.btn.text() != before and self.window().focusWidget() is self.btn:
            # Another press for good measure must not take the first one back.
            self.setFocus()
        self.name_controls()

    def _render(self):
        flavor = self.current_flavor()
        self.caution.show_for(caution_for(self.recipe.key, flavor))

        if flavor in self._downloading:
            task = self._downloading[flavor]
            self.badge.hide()
            self.progress.show()
            waiting = self._waiting.get(flavor, "")
            if task is None and waiting:
                self.progress.setRange(0, 100)
                self.progress.setValue(0)
                self.note.setText(waiting)
            elif task is None:
                # Looking the release up, or connecting: nothing has arrived.
                self.progress.setRange(0, 0)
                self.note.setText("Starting…")
            else:
                show_progress(self.progress, self.note, task)
            restyle(self.note, "rowMeta")
            self.note.setWordWrap(False)
            self.note.setElideMode(Qt.TextElideMode.ElideRight)
            self.note.show()
            self.btn.show()
            self.btn.setText("Cancel")
            self.btn.setToolTip("")
            set_button_kind(self.btn, "danger")
            return

        self.progress.hide()
        # What another edition is doing is not this one's: its progress line
        # went with it, and an error stays with the edition that failed.
        error = self._errors.get(flavor, "")
        text, style = (error, "errorText") if error else self._muted_line(flavor)
        self.note.setText(text)
        copy = self._copy_line(flavor) if self._adoptable(flavor) else ""
        # A path says most at its ends.
        self.note.setElideMode(Qt.TextElideMode.ElideMiddle if copy and text.endswith(copy)
                               else Qt.TextElideMode.ElideRight)
        restyle(self.note, style)
        # A reason is read whole; anything else is one line.
        self.note.setWordWrap(style == "errorText")
        self.note.setVisible(bool(text))

        is_installed = flavor in self._installed
        # An edition on the drive has nothing to do here: the badge says so,
        # and its updates come from its row in the library. A "Reinstall" of
        # the same release only took room the row's other parts needed.
        self.badge.setVisible(is_installed)
        self.btn.setVisible(not is_installed)
        set_button_kind(self.btn, f"download-{self._arch}")
        self.btn.setText("Adopt" if copy else "Download")
        # Which file, also while the line has something else to say.
        self.btn.setToolTip(copy)

    def _muted_line(self, flavor: str) -> tuple:
        """(text, style) of the line under the description, "" for none."""
        release = self.lookup.get(self.recipe.key, flavor)
        if release is not None:
            return self._release_line(release, flavor)
        if self._adoptable(flavor):
            return self._copy_line(flavor), "rowMeta"
        here = sum(f.id in self._installed for f in self.flavors)
        if here and len(self.flavors) > 1:
            return f"{here} of {len(self.flavors)} editions downloaded", "rowMeta"
        return "", "rowMeta"

    def _copy_line(self, flavor: str) -> str:
        return f"On this drive: {self._on_drive[flavor]}"

    def _release_line(self, release: Release, flavor: str) -> tuple:
        if release.pending:
            return "Looking up the current release…", "rowMeta"
        if release.error:
            return release.error, "errorText"
        bits = [f"Version {release.version}",
                _size_text(release.size_bytes) if release.size_bytes else "size unknown"]
        style = "rowMeta"
        if self._adoptable(flavor):
            # The file stays named, on a line of its own: beside the answer
            # neither had room in a small window. Its version may be another,
            # and adopting it takes no space.
            bits[0] = f"Current version {release.version}"
            return "  ·  ".join(bits) + "\n" + self._copy_line(flavor), style
        if (release.size_bytes and self.too_large(release.size_bytes)
                and flavor not in self._installed):
            bits.append("too large for this drive: FAT32 holds files under 4 GB")
            return "  ·  ".join(bits), "rowWarn"
        # Whether it fits is no question about an edition that is there.
        if release.size_bytes and self.free_bytes and flavor not in self._installed:
            try:
                # Running downloads can have claimed more than there is.
                free = max(0, self.free_bytes())
            except OSError:         # the drive is gone
                return "  ·  ".join(bits), style
            fits = release.size_bytes <= free
            bits.append(f"{'fits' if fits else 'does not fit'}, {_size_text(free)} free")
            style = "rowMeta" if fits else "rowWarn"
        return "  ·  ".join(bits), style

    def set_installed_flavors(self, flavors: set, on_drive: Optional[Dict[str, str]] = None):
        """What the drive holds: editions VEIM manages, and `on_drive`, the
        paths of copies it does not."""
        on_drive = on_drive or {}
        if (flavors == self._installed and on_drive == self._on_drive
                and self.lookup.get(self.recipe.key, self.current_flavor()) is None):
            return              # most rows, each time a download ends
        self._installed, self._on_drive = flavors, on_drive
        if self.combo is not None:
            self.combo.set_installed(flavors)
        self._sync_state()

    # -- download state ---------------------------------------------------

    def set_downloading(self, flavor_id: str, task: Optional[DownloadTask] = None):
        """Show `flavor_id` as downloading: starting, or `task`'s progress."""
        if task is not None and self._downloading.get(flavor_id) is task:
            # Twice a second, and nothing but the numbers is new.
            if flavor_id == self.current_flavor():
                show_progress(self.progress, self.note, task)
            return
        self._downloading[flavor_id] = task
        self._errors.pop(flavor_id, None)
        if flavor_id == self.current_flavor():
            self._sync_state()

    def set_waiting(self, flavor_id: str, text: str):
        """Say where in line it is, "" once its turn has come."""
        if self._waiting.get(flavor_id) == text:
            return
        self._waiting[flavor_id] = text
        if flavor_id == self.current_flavor():
            self._sync_state()

    def clear_downloading(self, flavor_id: str, message: str = ""):
        self._downloading.pop(flavor_id, None)
        self._waiting.pop(flavor_id, None)
        if message:
            self._errors[flavor_id] = message
        else:
            self._errors.pop(flavor_id, None)
        self._sync_state()

    def is_downloading(self, flavor_id: str) -> bool:
        return flavor_id in self._downloading

    # -- actions ----------------------------------------------------------

    def _on_button(self):
        flavor = self.current_flavor()
        if flavor in self._downloading:
            self.on_cancel(self.recipe, flavor)
        else:
            # An error note stays up until the edition is tried again.
            self._errors.pop(flavor, None)
            self._sync_state()
            if self._adoptable(flavor):
                self._keep_edition()
                self.on_adopt(self.recipe, flavor)
            else:
                self._install()

    def look_up(self):
        """Ask what the selected edition's current release is."""
        flavor = self.current_flavor()
        if flavor in self._downloading:
            return              # the line is the transfer's
        # The answer takes the place of an old error.
        self._errors.pop(flavor, None)
        self.lookup.request(self.recipe, flavor)
        self._sync_state()

    def build_menu(self) -> QMenu:
        menu = QMenu(self)
        flavor = self.current_flavor()
        busy = flavor in self._downloading
        menu.addAction("Look Up Version and Size", self.look_up).setEnabled(not busy)
        if self._adoptable(flavor) and not busy:
            # Adopt has the button's place; a fresh copy is still to be had.
            menu.addAction("Download", self._install)
        return menu

    def contextMenuEvent(self, event):
        menu = self.build_menu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(event.globalPos())

    def _on_text(self, event) -> bool:
        x = event.position().x()
        text = self.text_col.geometry()
        return (event.button() == Qt.MouseButton.LeftButton
                and text.left() <= x <= text.right())

    def mousePressEvent(self, event):
        self._pressed_text = self._on_text(event)

    def mouseReleaseEvent(self, event):
        if (self._pressed_text and self._on_text(event)
                and self.rect().contains(event.position().toPoint())):
            self.look_up()
        self._pressed_text = False

    def _install(self):
        """Download the edition shown."""
        caution = caution_for(self.recipe.key, self.current_flavor())
        if caution and caution.erases and not questions.ask_erasing(
                self, [(self.subject(), caution)]):
            return
        self._keep_edition()
        self.on_install(self.recipe, self.current_flavor())

    def _tell_caution(self):
        caution = caution_for(self.recipe.key, self.current_flavor())
        if caution:
            questions.tell_caution(self, self.subject(), caution)

    def _keep_edition(self):
        """Go back to this edition when the search ends: its progress, and the
        reason if it fails, are shown nowhere else in the catalog."""
        if self._before_search is not None:
            self._before_search = self.current_flavor()

    # -- filtering --------------------------------------------------------

    def matches(self, query: Query, arch: str = "") -> bool:
        """Whether the search is answered by an edition for `arch`: the one
        shown, unless another is asked about."""
        arch = arch or self._arch
        flavors = self.flavors_for(arch)
        return bool(flavors) and query.matches(
            [self.recipe.name, self.recipe.key, self.recipe.category, self.recipe.description,
             ARCH_WORDS[arch], *(f.name for f in flavors)])

    def _on_picked(self, _index: int):
        self._picked = True

    def follow_search(self, query: Query):
        """Show the edition the search names, so that Download fetches what
        was searched for. An edition picked by hand meanwhile stays; otherwise
        the choice from before the search comes back when it ends."""
        if self.combo is None:
            return
        if not query:
            if self._before_search is not None and not self._picked:
                self._select(self._before_search)
            self._before_search = None
            self._picked = False
            return
        if self._before_search is None:
            self._before_search = self.current_flavor()
            self._picked = False
        if not self._picked:
            named = query.best_edition(self.recipe.name, self.flavors)
            self._select(named or self._before_search)

    def _select(self, flavor_id: str):
        index = self.combo.findData(flavor_id)
        if index >= 0:
            self.combo.setCurrentIndex(index)


class CatalogView(QWidget):
    """Browsable catalog page: the images for one processor at a time."""

    arch_changed = Signal(str)

    def __init__(self, on_install: Callable[[DistroRecipe, str], None],
                 installed_lookup: Optional[Callable[[str], set]] = None,
                 on_cancel: Optional[Callable[[DistroRecipe, str], None]] = None,
                 on_drive_lookup: Optional[Callable[[str], Dict[str, str]]] = None,
                 on_adopt: Optional[Callable[[DistroRecipe, str], None]] = None,
                 free_bytes: Optional[Callable[[], int]] = None,
                 too_large: Callable[[int], bool] = lambda size: False,
                 parent=None):
        super().__init__(parent)
        self.on_install = on_install
        self.on_cancel = on_cancel or (lambda r, f: None)
        self.installed_lookup = installed_lookup or (lambda key: set())
        self.on_drive_lookup = on_drive_lookup or (lambda key: {})
        self.on_adopt = on_adopt
        self.free_bytes, self.too_large = free_bytes, too_large
        self.lookup = ReleaseLookup(self)
        self.lookup.changed.connect(self._on_release)
        self.rows: Dict[str, CatalogRow] = {}
        self._category = ALL
        # Not the one of last time: whoever has forgotten about it would
        # download for the wrong computer.
        self._arch = default_arch()
        self._build_ui()
        self._populate()

    def _build_ui(self):
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        self.band = QFrame()
        self.band.setFixedHeight(5)
        page.addWidget(self.band)
        root = QVBoxLayout()
        root.setContentsMargins(28, 19, 28, 20)
        root.setSpacing(0)
        page.addLayout(root, 1)

        header = QHBoxLayout()
        header.setSpacing(10)   # see the note in dashboard.py's _build_ui

        titles = QVBoxLayout()
        titles.setSpacing(3)

        self.title = QLabel()
        titles.addWidget(self.title)
        self._show_arch()

        self.subtitle = QLabel("")
        self.subtitle.setObjectName("pageSubtitle")
        titles.addWidget(self.subtitle)

        header.addLayout(titles)
        header.addStretch()

        self.search = SearchField()
        self.search.setAccessibleName("Search the catalog")
        self.search.setPlaceholderText("Search distributions…")
        self.search.setToolTip(with_key("Search the catalog", "Ctrl+F"))
        self.search.setFixedWidth(280)
        self.search.setMinimumHeight(36)
        self.search.textChanged.connect(self._on_query)
        self.search.scroll_by.connect(self._scroll_by)
        self.search.setClearButtonEnabled(True)
        header.addWidget(self.search, 0, Qt.AlignmentFlag.AlignVCenter)

        root.addLayout(header)
        root.addSpacing(16)

        # The chips need ~866px in a row and the page has 632px at the
        # minimum window width, so they wrap.
        chips_host = QWidget()
        policy = chips_host.sizePolicy()
        policy.setHeightForWidth(True)
        chips_host.setSizePolicy(policy)
        self.chips = FlowLayout(chips_host, h_spacing=8, v_spacing=8)

        self._chip_group = QButtonGroup(self)
        self._chip_group.setExclusive(True)
        self._chips: Dict[str, QPushButton] = {}
        categories = registry().get_categories()
        for cat in [*categories[:1], ON_DRIVE, *categories[1:]]:
            # Qt reads "&" in button text as a mnemonic marker.
            chip = QPushButton(cat.replace("&", "&&"))
            chip.setObjectName("filterChip")
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            chip.clicked.connect(lambda _=False, c=cat: self._set_category(c))
            # A squeezed chip elides its label and stops naming its filter.
            chip.setMinimumWidth(chip.sizeHint().width())
            self._chip_group.addButton(chip)
            self.chips.addWidget(chip)
            self._chips[cat] = chip
            if cat == ALL:
                chip.setChecked(True)
        root.addWidget(chips_host)
        root.addSpacing(14)

        # --- list ---------------------------------------------------------
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # No Tab stop that shows nothing: the search field scrolls the list.
        self.scroll.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

        self.host = QWidget()
        self.list_layout = QVBoxLayout(self.host)
        self.list_layout.setContentsMargins(0, 0, 6, 0)
        self.list_layout.setSpacing(8)
        self.list_layout.addStretch()
        self.scroll.setWidget(self.host)
        root.addWidget(self.scroll, 1)

        self.empty = EmptyState("No matches", "Try a different search term or category.")
        self.empty.hide()
        # It takes the list's place: without a share of the height the page's
        # heading and chips were spread over it.
        root.addWidget(self.empty, 1, Qt.AlignmentFlag.AlignTop)

    def _populate(self):
        recipes = sorted(registry().get_all_recipes(), key=lambda r: r.name.lower())
        for recipe in recipes:
            row = CatalogRow(recipe, self.on_install, on_cancel=self.on_cancel,
                             lookup=self.lookup, on_adopt=self.on_adopt,
                             free_bytes=self.free_bytes, too_large=self.too_large,
                             arch=self._arch)
            self.rows[recipe.key] = row
            self.list_layout.insertWidget(self.list_layout.count() - 1, row)
        self.refresh_installed()

    # -- filtering --------------------------------------------------------

    def set_arch(self, arch: str):
        """Show the editions for computers with this processor."""
        if arch == self._arch:
            return
        self._arch = arch
        self._show_arch()
        for row in self.rows.values():
            row.set_arch(arch)
        self._on_query()
        self.arch_changed.emit(arch)

    @property
    def arch(self) -> str:
        return self._arch

    def _show_arch(self):
        style = ARCH_STYLES[self._arch]
        self.title.setText(f"{ARCH_NAMES[self._arch]} Catalog")
        restyle(self.title, f"title{style}")
        restyle(self.band, f"band{style}")

    def _set_category(self, category: str):
        self._category = category
        self._chips[category].setChecked(True)
        self._apply_filter()
        self.scroll.verticalScrollBar().setValue(0)

    def _on_query(self):
        query = self._apply_filter()
        for row in self.rows.values():
            row.follow_search(query)
        # The best answer to a new question is not halfway down the old list.
        self.scroll.verticalScrollBar().setValue(0)

    def _scroll_by(self, direction: int, page: bool):
        scroll_list(self.scroll, direction, page)

    def _in_category(self, row: CatalogRow) -> bool:
        if self._category == ON_DRIVE:
            return row.is_on_drive
        return self._category in (ALL, row.recipe.category)

    def _apply_filter(self) -> Query:
        """Show the rows that answer the search; returns it as it was read."""
        text = self.search.text().strip()
        query = Query(text)
        found = [row for row in self.rows.values() if row.matches(query)]
        if not found:
            query = Query(text, loose=True)
            found = [row for row in self.rows.values() if row.matches(query)]
        listed = [row for row in self.rows.values() if row.flavors]
        shown = {row.recipe.key for row in found if self._in_category(row)}
        for key, row in self.rows.items():
            row.setVisible(key in shown)

        if not shown:
            self._explain_nothing(bool(text), len(found))
        self.empty.setVisible(not shown)
        self.scroll.setVisible(bool(shown))
        total = len(listed)
        machines = ARCH_MACHINES[self._arch]
        self.subtitle.setText(
            f"{total} distributions and tools for {machines}"
            if len(shown) == total else f"Showing {len(shown)} of {total} for {machines}"
        )
        return query

    def _explain_nothing(self, searched: bool, elsewhere: int):
        if not searched:        # only what is on the drive can be nothing at all
            self.empty.set_content(
                "Nothing from the catalog yet",
                "Distributions with an edition on this drive are listed here.",
                "Browse All", self._search_everywhere)
        elif elsewhere:
            where = ("on this drive" if self._category == ON_DRIVE
                     else f"in {self._category}")
            matches = "1 match" if elsewhere == 1 else f"{elsewhere} matches"
            self.empty.set_content(
                f"No matches {where}", f"There {'is' if elsewhere == 1 else 'are'} "
                f"{matches} in all categories.",
                "Search All Categories", self._search_everywhere)
        elif other := self._other_arch():
            arch, matches = other
            self.empty.set_content(
                f"No matches for {ARCH_NAMES[self._arch]}",
                f"There {'is' if matches == 1 else 'are'} "
                f"{'1 match' if matches == 1 else f'{matches} matches'} for {ARCH_NAMES[arch]}.",
                f"Show {ARCH_NAMES[arch]}", lambda: self._search_arch(arch))
        else:
            self.empty.set_content("No matches", "Try a different search term.")

    def _other_arch(self) -> Optional[tuple]:
        """(processor, how many rows) that answer the search where the one
        shown does not, or None."""
        text = self.search.text().strip()
        for arch in ARCH_NAMES:
            for query in (Query(text), Query(text, loose=True)):
                matches = sum(row.matches(query, arch) for row in self.rows.values())
                if matches and arch != self._arch:
                    return arch, matches
        return None

    def _search_arch(self, arch: str):
        self._category = ALL
        self._chips[ALL].setChecked(True)
        self.set_arch(arch)
        self.search.setFocus()

    def _search_everywhere(self):
        self._set_category(ALL)
        self.search.setFocus()

    def refresh_installed(self):
        for key, row in self.rows.items():
            row.set_installed_flavors(self.installed_lookup(key), self.on_drive_lookup(key))
        # What is on the drive decides one filter.
        self._apply_filter()

    def _on_release(self, key: str):
        row = self.rows.get(key)
        if row:
            row._sync_state()

    # -- download reporting ------------------------------------------------

    def on_download_started(self, key: str, flavor_id: str):
        row = self.rows.get(key)
        if row:
            row.set_downloading(flavor_id)

    def on_download_waiting(self, key: str, flavor_id: str, text: str):
        row = self.rows.get(key)
        if row:
            row.set_waiting(flavor_id, text)

    def on_download_progress(self, key: str, flavor_id: str, task: DownloadTask):
        row = self.rows.get(key)
        if row:
            row.set_downloading(flavor_id, task)

    def on_download_ended(self, key: str, flavor_id: str, ok: bool, message: str):
        row = self.rows.get(key)
        if row:
            # A failure keeps its reason on the row; success says nothing,
            # because the Downloaded badge already says it.
            row.clear_downloading(flavor_id, "" if ok else message)
