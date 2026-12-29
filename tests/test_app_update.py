"""Deciding whether a newer VEIM has been released."""
import json
import sys
import time

import pytest

from src.core import app_update


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def _offline(*_a, **_k):
    raise app_update.requests.exceptions.ConnectionError("offline")


def serve(monkeypatch, payload):
    monkeypatch.setattr(app_update.requests, "get",
                        lambda *a, **k: _Response(payload))


def test_a_newer_tag_is_reported(state_file, monkeypatch):
    serve(monkeypatch, {"tag_name": "v2.0.0",
                        "html_url": "https://example.invalid/v2.0.0",
                        "body": "notes"})
    release = app_update.check(installed="1.0.1")
    assert release and release.version == "2.0.0"
    assert release.url == "https://example.invalid/v2.0.0"


def test_the_running_version_is_not_an_update(state_file, monkeypatch):
    serve(monkeypatch, {"tag_name": "v1.0.1", "html_url": "https://example.invalid"})
    assert app_update.check(installed="1.0.1") is None


def test_an_older_tag_is_not_an_update(state_file, monkeypatch):
    serve(monkeypatch, {"tag_name": "v0.9.0", "html_url": "https://example.invalid"})
    assert app_update.check(installed="1.0.1") is None


def test_a_tag_that_is_not_a_version_is_ignored(state_file, monkeypatch):
    serve(monkeypatch, {"tag_name": "nightly", "html_url": "https://example.invalid"})
    assert app_update.check(installed="1.0.1") is None


def test_a_failed_request_is_not_fatal(state_file, monkeypatch):
    def boom(*_a, **_k):
        raise app_update.requests.exceptions.ConnectionError("offline")

    monkeypatch.setattr(app_update.requests, "get", boom)
    assert app_update.check(installed="1.0.1") is None


def test_every_start_asks(state_file, monkeypatch):
    """VEIM is opened and closed rather than left running, so a stored answer
    is how a release published since the last run goes unmentioned."""
    calls = []

    def counted(*a, **k):
        calls.append(1)
        return _Response({"tag_name": "v2.0.0", "html_url": "https://example.invalid"})

    monkeypatch.setattr(app_update.requests, "get", counted)
    app_update.check(installed="1.0.1")
    app_update.check(installed="1.0.1")

    assert len(calls) == 2, "a start must not answer from the last start"


def test_a_check_that_cannot_reach_github_offers_what_was_known(state_file, monkeypatch):
    """Found yesterday, still worth offering on a train today."""
    state_file.write_text(json.dumps(
        {"pending": {"version": "2.0.0", "url": "https://example.invalid/v2"}}),
        encoding="utf-8")
    monkeypatch.setattr(app_update.requests, "get", _offline)

    release = app_update.check(installed="1.0.1")

    assert release and release.version == "2.0.0"


def test_a_state_file_missing_fields_does_not_raise(state_file, monkeypatch):
    """This file outlives the version that wrote it."""
    state_file.write_text(json.dumps({"pending": {"version": "9.9.9"}}),
                          encoding="utf-8")
    monkeypatch.setattr(app_update.requests, "get", _offline)

    release = app_update.check(installed="1.0.1")
    assert release and release.url == app_update.RELEASES_PAGE


def test_unreadable_state_is_treated_as_absent(state_file, monkeypatch):
    state_file.write_text("{ not json", encoding="utf-8")
    serve(monkeypatch, {"tag_name": "v2.0.0", "html_url": "https://example.invalid"})
    assert app_update.check(installed="1.0.1").version == "2.0.0"


def test_it_asks_about_releases_not_commits():
    """A branch head would flag every commit as a new version."""
    assert app_update.LATEST_API.endswith("/releases/latest")


# ------------------------------------------------------- the check a user asks for

def test_a_manual_check_reports_an_update(state_file, monkeypatch):
    serve(monkeypatch, {"tag_name": "v2.0.0",
                        "html_url": "https://example.invalid/v2.0.0"})
    result = app_update.check_now(installed="1.0.1")

    assert result.state == app_update.UPDATE_AVAILABLE
    assert result.update_available
    assert result.latest == "2.0.0"
    assert result.release.url == "https://example.invalid/v2.0.0"


def test_a_manual_check_reports_nothing_newer(state_file, monkeypatch):
    serve(monkeypatch, {"tag_name": "v1.0.1", "html_url": "https://example.invalid"})
    result = app_update.check_now(installed="1.0.1")

    assert result.state == app_update.UP_TO_DATE
    assert not result.update_available


def test_an_unreachable_github_is_not_up_to_date(state_file, monkeypatch):
    """check() answers None to both, which is all a banner needs. A button
    that said "no updates found" to a machine with no connection would lie."""
    def boom(*_a, **_k):
        raise app_update.requests.exceptions.ConnectionError("offline")

    monkeypatch.setattr(app_update.requests, "get", boom)
    result = app_update.check_now(installed="1.0.1")

    assert result.state == app_update.UNREACHABLE
    assert result.state != app_update.UP_TO_DATE
    assert "offline" in result.error


def test_a_manual_check_ignores_the_daily_throttle(state_file, monkeypatch):
    calls = []

    def counted(*a, **k):
        calls.append(1)
        return _Response({"tag_name": "v2.0.0", "html_url": "https://example.invalid"})

    monkeypatch.setattr(app_update.requests, "get", counted)
    app_update.check_now(installed="1.0.1")
    app_update.check_now(installed="1.0.1")

    assert len(calls) == 2, "pressing the button must ask, not recite"


def test_a_manual_check_records_what_it_found(state_file, monkeypatch):
    """Both write the same state, and that is what a later start with no
    connection falls back to."""
    serve(monkeypatch, {"tag_name": "v2.0.0", "html_url": "https://example.invalid"})
    app_update.check_now(installed="1.0.1")

    monkeypatch.setattr(app_update.requests, "get", _offline)

    assert app_update.check(installed="1.0.1").version == "2.0.0"


# ------------------------------------------------------- answers that stick

def test_a_skipped_version_is_muted(state_file):
    app_update.skip_version("2.0.0")

    assert app_update.is_muted("2.0.0")
    assert not app_update.is_muted("2.0.1"), "a newer release is a new question"


def test_skipping_also_covers_what_that_release_overtook(state_file):
    """A release can be withdrawn; being offered its predecessor after
    refusing it is not a new question."""
    app_update.skip_version("2.0.0")

    assert app_update.is_muted("1.5.0")


def test_snoozing_mutes_everything_for_a_week(state_file, monkeypatch):
    app_update.snooze()
    assert app_update.is_muted("9.9.9")
    assert app_update.is_snoozed(), "and the check can skip asking at all"

    later = time.time() + app_update.SNOOZE_DURATION + 1
    monkeypatch.setattr(app_update.time, "time", lambda: later)
    assert not app_update.is_muted("9.9.9")


def test_nothing_is_muted_to_begin_with(state_file):
    assert not app_update.is_muted("2.0.0")


def test_an_answer_survives_the_next_check(state_file, monkeypatch):
    """The check writes the same file; it must not wipe the reply."""
    app_update.skip_version("2.0.0")
    serve(monkeypatch, {"tag_name": "v2.0.0", "html_url": "https://example.invalid"})

    app_update.check_now(installed="1.0.1")

    assert app_update.is_muted("2.0.0")


# ------------------------------------------- an answer in an unexpected shape

@pytest.mark.parametrize("payload", [[], "maintenance", None, 5])
def test_json_that_is_not_an_answer_is_a_failed_check(state_file, monkeypatch, payload):
    """From a proxy or a portal. The button would stay on "Checking…"."""
    serve(monkeypatch, payload)

    assert app_update.check_now(installed="1.0.1").state == app_update.UNREACHABLE
    assert app_update.check(installed="1.0.1") is None


@pytest.mark.parametrize("state", [
    [1, 2], "text",
    {"pending": "2.0.0", "snoozed_until": "tomorrow", "skipped_version": 2},
    {"pending": {"version": 2}, "snoozed_until": None, "skipped_version": None},
    {"pending": {"version": "2.0.0", "assets": ["x"]}},
])
def test_a_state_file_of_the_wrong_shape_stops_nothing(state_file, monkeypatch, state):
    state_file.write_text(json.dumps(state), encoding="utf-8")
    assert not app_update.is_muted("2.0.0")
    monkeypatch.setattr(app_update.requests, "get", _offline)
    app_update.check(installed="1.0.1")

    serve(monkeypatch, {"tag_name": "v2.0.0"})
    assert app_update.check(installed="1.0.1").version == "2.0.0"


# ------------------------------------------------------ the file for this copy

NAMES = ("SHA256SUMS.txt", "VEIM-2.0.0-macos-arm64.dmg", "VEIM-2.0.0-macos-x86_64.dmg",
         "VEIM-2.0.0-windows-portable.zip", "VEIM-2.0.0-windows-setup.exe",
         "VEIM-2.0.0-aarch64.AppImage", "VEIM-2.0.0-x86_64.AppImage")


def release_of(names=NAMES, base=None, **more):
    base = base or app_update.DOWNLOADS + "v2.0.0/"
    return {"tag_name": "v2.0.0", "html_url": "https://example.invalid/v2.0.0",
            "published_at": "2026-01-01T00:00:00Z",
            "assets": [{"name": n, "state": "uploaded", "browser_download_url": base + n}
                       for n in names], **more}


@pytest.fixture
def copy_of(monkeypatch, tmp_path):
    """Make this process look like one kind of installed VEIM."""
    def become(system, machine, installer=False, appimage=False, frozen=True,
               translated=False):
        monkeypatch.setattr(app_update, "_is_translated", lambda: translated)
        monkeypatch.setattr(app_update.paths, "is_frozen", lambda: frozen)
        monkeypatch.setattr(app_update.paths, "is_checkout", lambda: False)
        monkeypatch.setattr(app_update.sys, "platform", system)
        monkeypatch.setattr(app_update.platform, "machine", lambda: machine)
        monkeypatch.setattr(sys, "executable", str(tmp_path / "VEIM"))
        if installer:
            (tmp_path / "unins000.exe").write_text("")
        if appimage:
            monkeypatch.setenv("APPIMAGE", "/home/ana/VEIM.AppImage")
        else:
            monkeypatch.delenv("APPIMAGE", raising=False)
    return become


@pytest.mark.parametrize("copy, name, step", [
    (dict(system="win32", machine="AMD64", installer=True), "VEIM-2.0.0-windows-setup.exe",
     "installer"),
    (dict(system="win32", machine="AMD64"), "VEIM-2.0.0-windows-portable.zip", "zip"),
    (dict(system="linux", machine="x86_64", appimage=True), "VEIM-2.0.0-x86_64.AppImage",
     "AppImage"),
    (dict(system="linux", machine="aarch64", appimage=True), "VEIM-2.0.0-aarch64.AppImage",
     "AppImage"),
    (dict(system="darwin", machine="arm64"), "VEIM-2.0.0-macos-arm64.dmg", "Applications"),
    (dict(system="darwin", machine="x86_64"), "VEIM-2.0.0-macos-x86_64.dmg", "Applications"),
    # The Intel build on Apple Silicon, which reports the processor it is shown.
    (dict(system="darwin", machine="x86_64", translated=True), "VEIM-2.0.0-macos-arm64.dmg",
     "Applications"),
    # Nothing among the files replaces these.
    (dict(system="linux", machine="riscv64", appimage=True), "", "release page"),
    (dict(system="linux", machine="x86_64"), "", "release page"),
    (dict(system="linux", machine="x86_64", frozen=False), "", "pip install"),
])
def test_each_copy_is_offered_its_own_file(state_file, monkeypatch, copy_of, copy, name, step):
    copy_of(**copy)
    serve(monkeypatch, release_of())

    release = app_update.check(installed="1.0.1")

    assert release.download_url == (app_update.DOWNLOADS + "v2.0.0/" + name if name else "")
    assert release.url == "https://example.invalid/v2.0.0"
    assert step in app_update.next_step(release)


def test_a_checkout_is_told_to_pull(state_file, monkeypatch):
    serve(monkeypatch, release_of())
    release = app_update.check(installed="1.0.1")

    assert release.download_url == ""
    assert "git pull" in app_update.next_step(release)


def test_the_file_is_still_offered_without_a_connection(state_file, monkeypatch, copy_of):
    """And to another copy than the one that asked: they share the record."""
    copy_of("win32", "AMD64", installer=True)
    serve(monkeypatch, release_of())
    app_update.check(installed="1.0.1")

    monkeypatch.setattr(app_update.requests, "get", _offline)
    copy_of("darwin", "arm64")

    assert app_update.check(installed="1.0.1").download_url.endswith("macos-arm64.dmg")


def test_a_file_from_anywhere_else_is_not_offered(state_file, monkeypatch, copy_of):
    copy_of("darwin", "arm64")
    serve(monkeypatch, release_of(base="https://example.invalid/"))

    assert app_update.check(installed="1.0.1").download_url == ""


# ------------------------------------------- published before it can be used

def _published(hours_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours_ago * 3600))


@pytest.mark.parametrize("names", [(), ("SHA256SUMS.txt",), ("VEIM-2.0.0-macos-arm64.dmg",)])
def test_a_release_whose_installers_are_being_built_waits(state_file, monkeypatch, copy_of, names):
    copy_of("win32", "AMD64", installer=True)
    serve(monkeypatch, release_of(names, published_at=_published(1)))

    assert app_update.check(installed="1.0.1") is None
    assert app_update.check_now(installed="1.0.1").state == app_update.UP_TO_DATE

    serve(monkeypatch, release_of(published_at=_published(2)))
    assert app_update.check(installed="1.0.1").download_url.endswith("setup.exe")


def test_a_copy_without_a_file_of_its_own_waits_for_any(state_file, monkeypatch):
    serve(monkeypatch, release_of((), published_at=_published(1)))
    assert app_update.check(installed="1.0.1") is None

    serve(monkeypatch, release_of(("VEIM-2.0.0-macos-arm64.dmg",), published_at=_published(1)))
    assert app_update.check(installed="1.0.1").version == "2.0.0"


def test_a_release_that_never_gets_this_file_is_not_hidden_for_ever(
        state_file, monkeypatch, copy_of):
    copy_of("darwin", "x86_64")
    serve(monkeypatch, release_of(("VEIM-2.0.0-macos-arm64.dmg",), published_at=_published(30)))

    release = app_update.check(installed="1.0.1")

    assert release.version == "2.0.0" and release.download_url == ""
    assert "release page" in app_update.next_step(release)


# ------------------------------------------------------------ pre-releases

@pytest.mark.parametrize("candidate, installed, newer", [
    ("1.4.0", "1.4.0-alpha.1", True),           # what it led to
    ("1.4.0-alpha.1", "1.4.0", False),
    ("1.4.0-alpha.10", "1.4.0-alpha.9", True),
    ("1.4.0-beta.1", "1.4.0-alpha.3", True),
    ("1.4.0-rc.1", "1.4.0-beta.2", True),
    ("1.4.0-alpha.1", "1.4.0-alpha.1", False),
    ("1.4.0-alpha.1", "1.3.9", True),
    ("1.3.9", "1.4.0-alpha.1", False),
    ("nightly-1", "1.4.0-alpha.1", False),
])
def test_a_prerelease_ranks_below_its_release(candidate, installed, newer):
    assert app_update._newer(candidate, installed) is newer


def listed(*tags, **more):
    return [{"tag_name": f"v{t}", "html_url": f"https://example.invalid/{t}", **more} for t in tags]


@pytest.mark.parametrize("published, offered", [
    (("1.4.0-alpha.1", "1.3.0"), None),
    (("1.3.1", "1.4.0-alpha.2", "1.4.0-alpha.1"), "1.4.0-alpha.2"),
    (("1.3.2", "1.4.0", "1.4.0-alpha.2"), "1.4.0"),
])
def test_a_prerelease_is_offered_the_next_one_and_the_release(state_file, monkeypatch, published, offered):
    asked = []
    monkeypatch.setattr(app_update.requests, "get",
                        lambda url, **k: asked.append(url) or _Response(listed(*published)))
    release = app_update.check(installed="1.4.0-alpha.1")
    assert (release and release.version) == offered
    assert asked == [app_update.ALL_API]


def test_a_draft_is_not_offered(state_file, monkeypatch):
    serve(monkeypatch, listed("1.4.0", draft=True) + listed("1.4.0-alpha.1"))
    assert app_update.check(installed="1.4.0-alpha.1") is None


@pytest.mark.parametrize("answer", [[], {}, {"message": "rate limit"}, [5], None])
def test_a_list_that_is_none_is_no_answer(state_file, monkeypatch, answer):
    serve(monkeypatch, answer)
    assert app_update.check_now(installed="1.4.0-alpha.1").state == app_update.UNREACHABLE


def test_a_release_asks_for_the_latest_only(state_file, monkeypatch):
    """GitHub leaves pre-releases out of that answer."""
    asked = []
    monkeypatch.setattr(app_update.requests, "get",
                        lambda url, **k: asked.append(url) or _Response({"tag_name": "v1.3.0"}))
    app_update.check(installed="1.3.0")
    assert asked == [app_update.LATEST_API]
