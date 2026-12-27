"""Looking for updates: how many at once, why one failed, and what is remembered."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

import requests

from src.core import check_memory, connection, paths, settings
from src.core.check_memory import Found
from src.core.recipe_base import DownloadInfo, ScrapeError
from src.ui import update_checks
from src.ui.library_summary import ago
from src.ui.update_checks import NO_CONNECTION, Answer, UpdateChecks
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, DEBIAN, asked, installed, land, open_workspace, run_update, told)

ONLINE = connection.is_online       # before the fixture that replaces it
HOUR = 3600


class Recipe:
    def __init__(self, answer, key="arch"):
        self.answer, self.key = answer, key

    def fetch_download_info(self, flavor_id):
        answer = self.answer(flavor_id) if callable(self.answer) else self.answer
        if isinstance(answer, Exception):
            raise answer
        return DownloadInfo(version=answer, url="https://example.invalid/x.iso")


@pytest.fixture
def ask(qapp):
    """Runs checks through the real pool and returns the answers by name."""
    def ask(recipes, wait=True):
        checks, answers = UpdateChecks(), {}
        checks.answered.connect(lambda ck, answer: answers.__setitem__(ck, answer))
        for name, recipe in recipes.items():
            checks.request(name, recipe, name)
        deadline = time.monotonic() + 10
        while wait and len(answers) < len(recipes) and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.005)
        assert not wait or len(answers) == len(recipes)
        return answers if wait else checks
    return ask


@pytest.fixture
def probes(monkeypatch):
    """How often it was asked whether there is a connection, and `online`."""
    probes = SimpleNamespace(count=0, online=False)

    def is_online():
        probes.count += 1
        time.sleep(0.05)
        return probes.online
    monkeypatch.setattr(connection, "is_online", is_online)
    return probes


def test_eight_are_asked_at_a_time(ask):
    lock, state, full = threading.Lock(), SimpleNamespace(now=0, most=0), threading.Event()

    def answer(_flavor):
        with lock:
            state.now += 1
            state.most = max(state.most, state.now)
            if state.now == 8:
                full.set()
        # Until eight are in here, however slowly their threads start; then a
        # moment for a ninth, which should not come.
        full.wait(30)
        time.sleep(0.02)
        with lock:
            state.now -= 1
        return "1"
    answers = ask({str(n): Recipe(answer) for n in range(40)})
    assert state.most == 8 and all(a == Answer("1") for a in answers.values())


def test_the_threads_do_not_keep_the_process_alive(ask):
    go, daemons = threading.Event(), []

    def answer(_flavor):
        daemons.append(threading.current_thread().daemon)
        go.wait(5)
        return "1"
    checks = ask({"a": Recipe(answer), **{str(n): Recipe(answer) for n in range(20)}}, wait=False)
    checks.close()              # the drive is left: nothing more is asked
    go.set()
    deadline = time.monotonic() + 5
    while checks._workers and time.monotonic() < deadline:
        time.sleep(0.01)
    assert checks._workers == 0 and len(daemons) <= 8 and all(daemons)


def test_offline_is_found_out_once_and_goes_for_all(ask, probes):
    """Also for a recipe whose reason says nothing about the network."""
    asked_for = []

    def quiet(flavor):
        asked_for.append(flavor)
        return ScrapeError("debian", "could not read the listing")
    answers = ask({str(n): Recipe(quiet) for n in range(30)})
    assert set(answers.values()) == {Answer("Failed", NO_CONNECTION, True)}
    assert probes.count == 1
    assert len(asked_for) <= 16, "each took its time to find out the same"


def test_a_refusal_is_told_from_a_mirror_that_is_down(ask, probes):
    probes.online = True
    down = requests.exceptions.ConnectionError("refused")
    answers = ask({"refused": Recipe(ScrapeError("x", "the page lists no image")),
                   "down": Recipe(down), "tripped": Recipe(KeyError("version")),
                   "wrapped": Recipe(ScrapeError("x", "could not reach x (Read timed out.)"))})
    assert answers["refused"] == Answer("Unavailable", "The page lists no image")
    assert answers["down"].version == "Failed" and "Could not reach" in answers["down"].reason
    assert not any("your connection" in a.reason for a in answers.values()), "it is known to work"
    assert answers["wrapped"].version == "Failed"
    assert answers["tripped"] == Answer("Failed", "Could not read the project's download page.")
    assert not any(a.offline for a in answers.values()) and probes.count == 1


def test_an_answer_shows_that_there_is_a_connection(ask, probes):
    assert ask({"a": Recipe("1")})["a"].version == "1"
    checks = UpdateChecks()
    run = update_checks._Run()
    checks._ask(update_checks._Job(run, "a", Recipe("1"), "a"))
    answer = checks._ask(update_checks._Job(run, "b", Recipe(ScrapeError("x", "gone")), "b"))
    assert answer.version == "Unavailable" and probes.count == 0


def test_the_next_run_looks_at_the_connection_again(ask, probes, qapp):
    checks, answers = UpdateChecks(), []
    checks.answered.connect(lambda ck, answer: answers.append(answer))
    for online, version in ((False, "Failed"), (True, "Unavailable")):
        probes.online = online
        checks.request("a", Recipe(ScrapeError("x", "gone")), "a")
        deadline = time.monotonic() + 5
        while (not answers or checks._workers) and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.005)
        assert answers.pop().version == version


@pytest.mark.parametrize("error, online", [
    (None, True), (requests.exceptions.ConnectionError("no route"), False),
    (requests.exceptions.ReadTimeout("timed out"), False),
    (requests.exceptions.SSLError("certificate verify failed"), True)])
def test_any_answer_means_that_there_is_a_connection(monkeypatch, error, online):
    seen = []

    def head(url, timeout):
        seen.append(url)
        if error:
            raise error
    monkeypatch.setattr(requests, "head", head)
    assert ONLINE() is online and seen == ["https://github.com/"]


# ------------------------------------------------------------ on the page

def test_the_subtitle_counts_while_all_are_checked(installed):
    lib = installed.library
    lib.btn_check_all.click()
    assert installed.checks_asked == [ARCH, DEBIAN]
    assert lib.subtitle.text() == "Checked 0 of 2"
    lib._on_answer(ARCH, Answer("2026.10.01"))
    assert lib.subtitle.text() == "Checked 1 of 2, 1 update available"
    lib._on_answer(DEBIAN, Answer("13.1.0"))
    assert lib.subtitle.text() == "2 ISOs  ·  1 update available"


def test_that_there_is_no_connection_takes_no_room_on_the_rows(installed):
    lib = installed.library
    lib._on_answer(ARCH, Answer("Failed", NO_CONNECTION, True))
    card = lib.cards[ARCH]
    assert card.meta.text() == "Version 2026.09.01  ·  0 MB"
    assert card.status.text() == "Check failed" and card.status.toolTip() == NO_CONNECTION


def test_the_reason_is_on_the_row_and_its_pill(installed):
    lib = installed.library
    card = lib.cards[ARCH]
    lib._on_answer(ARCH, Answer("Unavailable", "The page lists no image."))
    assert card.status.text() == "No current release" and card.status.isVisible()
    assert card.status.toolTip() == "The page lists no image."
    assert card.meta.text() == "Version 2026.09.01  ·  The page lists no image."
    assert "1 could not be checked" in lib.subtitle.text()
    lib._on_answer(ARCH, Answer("2026.09.01"))
    assert card.status.isHidden() and "page" not in card.meta.text()


def test_an_earlier_answer_survives_a_failed_check(installed):
    """Regression: the Update button went with the answer it came from."""
    lib = installed.library
    card = lib.cards[ARCH]
    lib._on_answer(ARCH, Answer("2026.10.01"))
    card.start_check()
    lib._on_answer(ARCH, Answer("Failed", "The mirror stopped responding."))
    assert card.btn_update.isVisible() and card.btn_update.text() == "Update"
    assert card.btn_update.toolTip() == "Update to 2026.10.01"
    assert card.status.text() == "Check failed"
    assert card.meta.text() == ("Version 2026.09.01  ·  2026.10.01 is available  ·  "
                                "The mirror stopped responding.")
    assert "1 update available  ·  1 could not be checked" in lib.subtitle.text()
    assert lib.btn_update_all.text() == "Update All (1)"
    card.btn_update.click()
    assert card.is_downloading


def test_no_connection_is_said_once(installed):
    lib = installed.library
    lib._handle_check_all()
    for ck in (ARCH, DEBIAN):
        lib._on_answer(ck, Answer("Failed", NO_CONNECTION, True))
        assert lib.cards[ck].status.text() == "Check failed"
    assert lib.subtitle.text() == "No internet connection  ·  2 ISOs"
    lib.cards[ARCH].btn_check.click()
    assert "internet" not in lib.subtitle.text(), "not known until that has its answer"


def test_leaving_the_drive_ends_the_checks(installed, monkeypatch):
    closed = []
    monkeypatch.setattr(installed.library.checks, "close", lambda: closed.append(1))
    installed.sidebar.btn_change.click()
    assert closed == [1]


# --------------------------------------------------------------- remembered

def remembered():
    with open(paths.state_path(check_memory.FILE), encoding="utf-8") as f:
        return json.load(f)


def remember(age, version="2026.10.01", edition=("arch", "standard")):
    check_memory.remember([(edition, Found(version, time.time() - age))])


@pytest.mark.parametrize("seconds, says", [
    (-50, ""), (59, ""), (60, "1 minute ago"), (3599, "59 minutes ago"), (2 * HOUR, "2 hours ago"),
    (25 * HOUR, "1 day ago"), (59 * 24 * HOUR, "59 days ago")])
def test_how_long_ago_in_words(seconds, says):
    assert ago(seconds) == says


def test_answers_are_there_again_when_a_drive_is_opened(installed, open_workspace):
    lib = installed.library
    lib._on_answer(ARCH, Answer("2026.10.01"))
    lib._on_answer(DEBIAN, Answer("Failed", "no"))
    assert set(remembered()) == {ARCH}, "a failure is no answer"
    remember(2 * HOUR + 5)

    again = open_workspace().library
    assert again.cards[ARCH].btn_update.text() == "Update to 2026.10.01"
    assert again.subtitle.text() == \
        "2 ISOs  ·  1 update available  ·  checked 2 hours ago"
    assert again.btn_update_all.isVisible()
    again._on_answer(ARCH, Answer("2026.10.01"))
    assert "ago" not in again.subtitle.text()


def test_an_answer_older_than_the_iso_says_nothing(installed, open_workspace):
    remember(HOUR, "2026.08.01")
    card = open_workspace().library.cards[ARCH]
    assert not card.checked_at and card.meta.text() == "Version 2026.09.01  ·  0 MB"


def test_a_download_is_an_answer_too(installed):
    _, task = run_update(installed)
    land(installed, ARCH, task)
    assert remembered()[ARCH]["version"] == "2026.10.01"


def test_what_is_two_months_old_is_forgotten(user_folder):
    day = 24 * HOUR
    remember(59 * day, "a", ("a", "x"))
    remember(61 * day, "b", ("b", "x"))
    remember(-3 * day, "c", ("c", "x"))         # by a clock that was far ahead
    assert set(check_memory.recall()) == {("a", "x")}
    remember(0, "d", ("d", "x"))
    assert set(remembered()) == {"a::x", "d::x"}


@pytest.mark.parametrize("content", ["{broken", "[]", '{"a::x": 5, "b": {"version": "1", "at": 1}}',
                                     '{"a::x": {"version": 5, "at": "now"}}'])
def test_a_damaged_file_is_no_answer(content):
    with open(paths.state_path(check_memory.FILE), "w", encoding="utf-8") as f:
        f.write(content)
    assert check_memory.recall() == {}
    remember(0)
    assert ("arch", "standard") in check_memory.recall()


@pytest.mark.parametrize("wanted, ages, asks", [
    (False, (None, None), []),
    (True, (None, None), [ARCH, DEBIAN]),
    (True, (HOUR, 7 * HOUR), [DEBIAN]),
    (True, (HOUR, HOUR), []),
])
def test_opening_a_drive_checks_only_when_asked_to_and_when_it_is_time(
        installed, open_workspace, qapp, wanted, ages, asks):
    settings.set("check_on_open", wanted)
    for edition, version, age in ((("arch", "standard"), "2026.09.01", ages[0]),
                                  (("debian", "netinst"), "13.1.0", ages[1])):
        if age is not None:
            remember(age, version, edition)
    del installed.checks_asked[:]
    ws = open_workspace()
    qapp.processEvents()
    assert ws.checks_asked == asks
