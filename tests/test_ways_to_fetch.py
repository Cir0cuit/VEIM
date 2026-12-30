"""What the library does with an image that is not simply behind an address:
shared by BitTorrent, compressed, or with an address made up on request."""
import os

import pytest

from src.core import settings
from src.core.recipe_base import DownloadInfo, FlavorInfo, ScrapeError
from src.core.torrent import TorrentTask
from src.core.unpacking import UnpackingTask
from src.ui import questions, transfers
from src.ui.transfers import Transfers
from tests.open_drive import ARCH, asked, installed, new_task, open_workspace, press_update, told  # noqa: F401


class Recipe:
    key, name, description, category = "arch", "Arch Linux", "", ""

    def __init__(self, **info):
        self.info = {"version": "2026.10.01", "url": "https://example.invalid/a",
                     "filename": "archlinux-2026.10.01-x86_64.iso", **info}

    def get_flavors(self):
        return [FlavorInfo("standard", "Standard")]

    def fetch_download_info(self, flavor_id):
        return DownloadInfo(**self.info)


@pytest.fixture
def look_up(installed, monkeypatch):  # noqa: F811
    """Press Update on Arch, and run its worker with this answer of a recipe.
    Returns the task that was started, None if none was."""
    library, started = installed.library, []
    monkeypatch.setattr(transfers, "probe_size", lambda url, session=None: 1000)
    monkeypatch.setattr(TorrentTask, "size", lambda self: 1000)
    monkeypatch.setattr(UnpackingTask, "size", lambda self: 1000)
    for kind in (transfers.DownloadTask, TorrentTask, UnpackingTask):
        monkeypatch.setattr(kind, "start_async", lambda self, **kw: started.append(self))

    def run(**info):
        started.clear()
        if ARCH not in library.active_tasks:
            press_update(installed)
        Transfers._worker_fetch_and_start_download(
            library, Recipe(**info), "standard", "Standard", "Arch Linux", ARCH,
            library._download_tokens[ARCH])
        for task in started:
            task.done.set()
        return started[0] if started else None
    return run



def test_bittorrent_is_asked_about_once(look_up, installed, asked):  # noqa: F811
    asked.answer = True
    task = look_up(torrent=True)
    assert isinstance(task, TorrentTask) and task.can_pause
    question, = [q for q in asked if "BitTorrent" in q]
    assert "IP address" in question and "[Download] [Cancel]" in question

    installed.library._cancel_download(ARCH)
    assert look_up(torrent=True) is not None
    assert len([q for q in asked if "BitTorrent" in q]) == 1


def test_without_a_yes_nothing_is_fetched_and_it_is_asked_again(look_up, installed, asked):  # noqa: F811
    assert look_up(torrent=True) is None
    assert ARCH not in installed.library.active_tasks and ARCH not in installed.library._failures
    assert not settings.get("bittorrent", False)
    assert look_up(torrent=True) is None
    assert len([q for q in asked if "BitTorrent" in q]) == 2


def test_an_answer_that_cannot_be_saved_holds_all_the_same(look_up, asked, monkeypatch):  # noqa: F811
    asked.answer = True
    monkeypatch.setattr(settings, "set", lambda name, value: None)
    assert look_up(torrent=True) is not None
    assert len([q for q in asked if "BitTorrent" in q]) == 1


def test_room_is_made_for_the_image_and_not_for_its_archive(look_up, installed, asked, monkeypatch):  # noqa: F811
    old = os.path.join(installed.library.inventory_mgr.managed_dir, "archlinux-2026.09.01-x86_64.iso")
    monkeypatch.setattr(transfers, "free_for_download", lambda d: 800)
    monkeypatch.setattr(UnpackingTask, "try_out", lambda self: "")
    # Not even without the old one.
    monkeypatch.setattr(UnpackingTask, "size", lambda self: 5000)
    assert look_up(archive="gz") is None
    assert os.path.exists(old) and not [q for q in asked if "Delete" in q]
    # In its place.
    monkeypatch.setattr(UnpackingTask, "size", lambda self: 1500)
    look_up(archive="gz")
    question, = [q for q in asked if "Delete" in q]
    assert "starts over" in question and "resumes" not in question


def test_an_image_still_in_its_archive_is_to_be_downloaded_again(installed):  # noqa: F811
    manager = installed.library.inventory_mgr
    item = manager.items[ARCH]
    assert manager.size_problem(item) == ""
    item.filename = "FydeOS_for_PC_iris_v23.2-io.bin.zip"
    assert "Ventoy does not list" in manager.size_problem(item)


def test_a_download_called_off_while_it_waits_asks_for_no_address(look_up, installed):  # noqa: F811
    calls = []

    class Lock:
        def __enter__(self):
            installed.library._cancel_download(ARCH)

        def __exit__(self, *error):
            pass
    real, transfers._resolving = transfers._resolving, Lock()
    try:
        assert look_up(url="", resolve=lambda: calls.append(1)) is None
    finally:
        transfers._resolving = real
    assert calls == []


def test_other_downloads_are_not_asked_about(look_up, asked):  # noqa: F811
    assert type(look_up()) is transfers.DownloadTask
    assert not [q for q in asked if "BitTorrent" in q]


@pytest.mark.parametrize("info,can_pause", [({}, True), ({"archive": "gz"}, False)])
def test_pause_is_offered_only_where_it_keeps_something(look_up, installed, info, can_pause):  # noqa: F811
    task = look_up(**info)
    assert isinstance(task, UnpackingTask) is not can_pause
    assert installed.library.cards[ARCH].btn_pause.isVisibleTo(installed) is can_pause
    assert installed.library.from_scratch() == (0 if can_pause else 1)


def test_the_image_in_an_archive_is_named_to_the_task(look_up):
    task = look_up(archive="zip", member=r"live\.iso")
    assert (task.archive, task._wanted) == ("zip", r"live\.iso")


def test_an_address_is_asked_for_when_the_download_begins(look_up):
    calls = []
    task = look_up(url="", resolve=lambda: calls.append(1) or "https://example.invalid/today")
    assert (task.url, calls) == ("https://example.invalid/today", [1])


def test_an_address_is_not_asked_for_a_release_that_is_there(look_up, installed):  # noqa: F811
    calls = []
    assert look_up(url="", version="2026.09.01", resolve=lambda: calls.append(1)) is None
    assert calls == []


def test_a_refused_address_is_explained_in_the_recipes_words(look_up, installed):  # noqa: F811
    def refuse():
        raise ScrapeError("Arch", "Refused for today. Download it in a browser.")
    assert look_up(url="", resolve=refuse) is None
    assert installed.library.cards[ARCH].meta.text().endswith("Refused for today. Download it in a browser.") \
        or "Refused for today" in str(vars(installed.library._failures[ARCH]))


@pytest.mark.parametrize("downloads,over,says", [
    (1, 0, "It stops, and resumes from where it stopped when you start it again."),
    (1, 1, "It stops, and starts over when you start it again."),
    (3, 3, "They stop, and start over when you start them again."),
    (3, 1, "1 of them starts over")])
def test_leaving_does_not_promise_what_is_not_so(qapp, asked, downloads, over, says):  # noqa: F811
    questions.ask_leave(None, downloads, 0, 0, [], "Quit", over)
    assert says in asked[0]
