"""Download integrity.

DownloadInfo has always carried an sha256 field, but nothing ever verified it,
so a corrupted ISO that still reached the expected byte count was written to
the drive and only failed at boot.
"""
import errno
import hashlib
import json
import os
import threading
import time

import pytest
import requests
import urllib3

from src.core import downloader
from src.core.downloader import DownloadTask, ChecksumError, sha256_of


@pytest.fixture(autouse=True)
def user_folder(tmp_path_factory, monkeypatch):
    """Transfers take a lock in the per-user folder; not in the real one."""
    folder = tmp_path_factory.mktemp("user")
    monkeypatch.setattr(downloader.paths, "user_data_dir", lambda: str(folder))
    return folder


def _iso_bytes(size: int = 40000, seed: int = 0) -> bytes:
    """Random data shaped enough like an ISO9660 image to be recognisable."""
    import random
    data = bytearray(random.Random(seed).randbytes(size))
    data[32769:32774] = b"CD001"
    return bytes(data)


def test_sha256_of_matches_hashlib(tmp_path):
    import hashlib
    payload = b"veim" * 5000
    f = tmp_path / "blob.bin"
    f.write_bytes(payload)
    assert sha256_of(str(f)) == hashlib.sha256(payload).hexdigest()


def test_sha256_of_streams_large_files(tmp_path):
    """Chunked reads must produce the same digest as a single read."""
    import hashlib
    payload = os.urandom(3 * 1024 * 1024 + 17)
    f = tmp_path / "big.bin"
    f.write_bytes(payload)
    assert sha256_of(str(f), chunk_size=64 * 1024) == hashlib.sha256(payload).hexdigest()


def test_task_normalises_supplied_checksum():
    task = DownloadTask("https://example.invalid/a.iso", "a.iso", sha256="  ABCDEF  ")
    assert task.sha256 == "abcdef"


def test_task_without_checksum_is_unverified():
    task = DownloadTask("https://example.invalid/a.iso", "a.iso")
    assert task.sha256 == ""


def test_checksum_error_is_a_download_error():
    from src.core.downloader import DownloadError
    assert issubclass(ChecksumError, DownloadError)


# --------------------------------------------------- end-to-end verification

def _serve(directory):
    """Start a throwaway HTTP server for the given directory."""
    import http.server, socketserver, threading

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(directory), **kw)

        def log_message(self, *a):
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def _download(url, dest, sha256="", timeout=30):
    import threading
    result = {}
    done = threading.Event()
    task = DownloadTask(url, dest, sha256=sha256)
    task.start_async(completion_callback=lambda ok, msg: (result.update(ok=ok, msg=msg), done.set()))
    assert done.wait(timeout), "download did not finish in time"
    return result


@pytest.fixture
def served(tmp_path):
    import hashlib
    payload = _iso_bytes(128 * 1024)
    (tmp_path / "served").mkdir()
    (tmp_path / "served" / "test.iso").write_bytes(payload)
    httpd, base = _serve(tmp_path / "served")
    try:
        yield base + "/test.iso", hashlib.sha256(payload).hexdigest()
    finally:
        httpd.shutdown()


def test_valid_checksum_keeps_file(served, tmp_path):
    url, digest = served
    dest = str(tmp_path / "out.iso")
    result = _download(url, dest, sha256=digest)

    assert result["ok"] is True
    assert os.path.exists(dest)


def test_bad_checksum_discards_file(served, tmp_path):
    """A mismatch must not leave a corrupt ISO on the Ventoy drive."""
    url, _ = served
    dest = str(tmp_path / "out.iso")
    result = _download(url, dest, sha256="0" * 64)

    assert result["ok"] is False
    assert "does not match the project's checksum" in result["msg"]
    assert not os.path.exists(dest), "corrupt download was left on disk"
    assert not os.path.exists(dest + ".part"), "partial file was not cleaned up"


def test_missing_checksum_still_downloads(served, tmp_path):
    url, _ = served
    dest = str(tmp_path / "out.iso")
    result = _download(url, dest)

    assert result["ok"] is True
    assert os.path.exists(dest)


# --------------------------------------------------------------- archives

def test_extract_iso_from_zip_writes_the_inner_image(tmp_path):
    """Memtest86+ publishes no plain .iso, only mt86plus_<ver>_x86_64.iso.zip."""
    import zipfile
    from src.core.downloader import extract_iso_from_zip

    payload = _iso_bytes()
    archive = tmp_path / "mt86plus_8.10_x86_64.iso.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("memtest.iso", payload)

    dest = tmp_path / "memtest86plus-8.10-x86_64.iso"
    extract_iso_from_zip(str(archive), str(dest))

    assert dest.read_bytes() == payload
    assert dest.read_bytes()[32769:32774] == b"CD001"


def test_extract_refuses_an_archive_without_exactly_one_iso(tmp_path):
    """Ventoy cannot boot a .zip, so a surprising archive must fail loudly."""
    import zipfile
    from src.core.downloader import extract_iso_from_zip, ArchiveError

    empty = tmp_path / "none.zip"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("readme.txt", "no image here")
    with pytest.raises(ArchiveError):
        extract_iso_from_zip(str(empty), str(tmp_path / "out.iso"))

    two = tmp_path / "two.zip"
    with zipfile.ZipFile(two, "w") as z:
        z.writestr("a.iso", _iso_bytes(1000))
        z.writestr("b.iso", _iso_bytes(1000))
    with pytest.raises(ArchiveError):
        extract_iso_from_zip(str(two), str(tmp_path / "out.iso"))


@pytest.mark.parametrize("member", ["netboot.xyz.efi", "disk.IMG"])
def test_extract_takes_any_one_bootable_member(tmp_path, member):
    """Ventoy boots EFI applications and disk images as well as ISOs."""
    import zipfile
    from src.core.downloader import extract_iso_from_zip, ArchiveError

    archive = tmp_path / "one.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(member, b"payload")
        z.writestr("README.md", "not an image")
    dest = tmp_path / "out"
    extract_iso_from_zip(str(archive), str(dest))
    assert dest.read_bytes() == b"payload"

    mixed = tmp_path / "mixed.zip"
    with zipfile.ZipFile(mixed, "w") as z:
        z.writestr(member, b"payload")
        z.writestr("other.iso", _iso_bytes(1000))
    with pytest.raises(ArchiveError):
        extract_iso_from_zip(str(mixed), str(tmp_path / "out2"))


@pytest.mark.parametrize("reinstall", [False, True], ids=["new", "over-read-only"])
def test_archive_download_promotes_the_extracted_iso(tmp_path, reinstall):
    """End to end: the archive is fetched, unpacked, and the .zip discarded.

    A reinstall replaces the old image even when it is read-only (a FAT
    read-only attribute reads as mode 0444 on Linux, and is what an ISO copied
    from a disc carries on Windows), as a raw ISO's does.
    """
    import io
    import zipfile
    import threading
    from src.core.downloader import DownloadTask

    payload = _iso_bytes()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("memtest.iso", payload)
    archive_bytes = buf.getvalue()

    class FakeResponse:
        status_code = 200
        headers = {"Content-Length": str(len(archive_bytes))}
        def raise_for_status(self): pass
        def close(self): pass
        def iter_content(self, chunk_size=1):
            yield archive_bytes

    class FakeSession:
        def get(self, *a, **kw): return FakeResponse()

    dest = tmp_path / "memtest86plus-8.10-x86_64.iso"
    if reinstall:
        dest.write_bytes(b"OLD-ISO")
        dest.chmod(0o444)
    done = threading.Event()
    outcome = {}

    task = DownloadTask(url="https://example.invalid/mt.iso.zip", dest_path=str(dest),
                        session=FakeSession(), archive="zip")
    task.start_async(completion_callback=lambda ok, msg: (outcome.update(ok=ok, msg=msg),
                                                          done.set()))
    assert done.wait(30), "download did not finish"

    assert outcome["ok"], outcome
    assert dest.read_bytes() == payload
    assert not (tmp_path / "memtest86plus-8.10-x86_64.iso.part").exists(), \
        "the downloaded archive was left on the drive"


def test_plain_iso_download_is_unaffected_by_the_archive_path(tmp_path):
    """A normal ISO must still be promoted byte-for-byte, not run through unzip."""
    import threading
    from src.core.downloader import DownloadTask

    payload = _iso_bytes()

    class FakeResponse:
        status_code = 200
        headers = {"Content-Length": str(len(payload))}
        def raise_for_status(self): pass
        def close(self): pass
        def iter_content(self, chunk_size=1):
            yield payload

    class FakeSession:
        def get(self, *a, **kw): return FakeResponse()

    dest = tmp_path / "plain.iso"
    done = threading.Event()
    outcome = {}
    task = DownloadTask(url="https://example.invalid/plain.iso", dest_path=str(dest),
                        session=FakeSession())
    task.start_async(completion_callback=lambda ok, msg: (outcome.update(ok=ok),
                                                          done.set()))
    assert done.wait(30)
    assert outcome["ok"]
    assert dest.read_bytes() == payload


# --------------------------------------------------------------- free space

def _held_session(payload: bytes, gate):
    """A server that sends the first chunk, then waits for `gate`."""
    class FakeResponse:
        status_code = 200
        headers = {"Content-Length": str(len(payload))}
        def raise_for_status(self): pass
        def close(self): pass
        def iter_content(self, chunk_size=1):
            yield payload[:10]
            gate.wait(30)
            yield payload[10:]

    class FakeSession:
        def get(self, *a, **kw): return FakeResponse()

    return FakeSession()


def _start(task):
    import threading
    done = threading.Event()
    outcome = {}
    task.start_async(completion_callback=lambda ok, msg: (outcome.update(ok=ok, msg=msg),
                                                          done.set()))
    return done, outcome


def test_free_space_counts_the_downloads_already_running(tmp_path, monkeypatch):
    """Regression: six transfers started at once onto a drive with room for two.
    Each one checked the disk on its own and, on its own, fitted."""
    import threading
    import time
    from src.core import downloader

    payload = _iso_bytes(33 * 1024)
    # Room for one and a half of these, never for two.
    monkeypatch.setattr(downloader.shutil, "disk_usage",
                        lambda path: (10 ** 9, 10 ** 9 - 50_000, 50_000))

    gate = threading.Event()
    first = DownloadTask("https://example.invalid/a.iso", str(tmp_path / "a.iso"),
                         session=_held_session(payload, gate))
    first_done, first_outcome = _start(first)
    deadline = time.monotonic() + 5
    while downloader.reserved_bytes() == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert downloader.reserved_bytes() == len(payload) - 10 or downloader.reserved_bytes() == len(payload)

    second = DownloadTask("https://example.invalid/b.iso", str(tmp_path / "b.iso"),
                          session=_held_session(payload, threading.Event()))
    second_done, second_outcome = _start(second)
    assert second_done.wait(10)
    assert not second_outcome["ok"]
    assert "spoken for by downloads already running" in second_outcome["msg"]
    assert not (tmp_path / "b.iso").exists()

    gate.set()
    assert first_done.wait(10)
    assert first_outcome["ok"]
    assert downloader.reserved_bytes() == 0, "a finished transfer must give its space back"

    # With the first one done, the same request fits.
    third_gate = threading.Event()
    third_gate.set()
    third = DownloadTask("https://example.invalid/c.iso", str(tmp_path / "c.iso"),
                         session=_held_session(payload, third_gate))
    third_done, third_outcome = _start(third)
    assert third_done.wait(10)
    assert third_outcome["ok"], third_outcome


def test_a_failed_transfer_gives_its_space_back(tmp_path, quick_retries):
    from src.core import downloader

    class Boom:
        def get(self, *a, **kw): raise OSError("no route to host")

    task = DownloadTask("https://example.invalid/x.iso", str(tmp_path / "x.iso"), session=Boom())
    done, outcome = _start(task)
    assert done.wait(10)
    assert not outcome["ok"]
    assert downloader.reserved_bytes() == 0


# ------------------------------------------------------------------ retries

class _FlakyServer:
    """Serves `payload` in pieces, dropping the connection after each piece
    for the first `drops` requests. Honours Range, like a real mirror."""

    def __init__(self, payload: bytes, piece: int, drops: int):
        self.payload, self.piece, self.drops = payload, piece, drops
        self.requests = 0

    def get(self, url, headers=None, **kw):
        self.requests += 1
        start = int((headers or {}).get("Range", "bytes=0-")[6:-1] or 0)
        drop = self.requests <= self.drops
        server, body = self, self.payload[start:]

        class Resp:
            status_code = 206 if start else 200
            headers = {"Content-Length": str(len(body)), "ETag": '"one-file"',
                       **({"Content-Range": f"bytes {start}-{len(self.payload) - 1}/"
                                            f"{len(self.payload)}"} if start else {})}
            def raise_for_status(self): pass
            def close(self): pass
            def iter_content(self, chunk_size=1):
                yield body[:server.piece]
                if drop:
                    import requests
                    raise requests.exceptions.ConnectionError("link dropped")
                yield body[server.piece:]
        return Resp()


@pytest.fixture
def quick_retries(monkeypatch):
    from src.core import downloader
    monkeypatch.setattr(downloader, "RETRY_DELAYS_SECONDS", (0.01, 0.01, 0.01, 0.01))


def test_an_interrupted_transfer_that_keeps_advancing_is_never_given_up_on(tmp_path, quick_retries):
    """Regression: four attempts, each resuming further along, and the
    fourth drop failed the download 'permanently' with 3.8 GB on disk."""
    payload = _iso_bytes(50_000)
    server = _FlakyServer(payload, piece=2_000, drops=15)     # far more than the retry budget
    task = DownloadTask("https://example.invalid/u.iso", str(tmp_path / "u.iso"), session=server)
    done, outcome = _start(task)
    assert done.wait(30)
    assert outcome["ok"], outcome
    assert (tmp_path / "u.iso").read_bytes() == payload
    assert server.requests == 16


def test_a_transfer_getting_nowhere_is_retried_then_fails(tmp_path, quick_retries):
    class Dead:
        def __init__(self): self.requests = 0
        def get(self, *a, **kw):
            self.requests += 1
            import requests
            raise requests.exceptions.ConnectionError("no route to host")

    dead = Dead()
    task = DownloadTask("https://example.invalid/u.iso", str(tmp_path / "u.iso"), session=dead)
    done, outcome = _start(task)
    assert done.wait(30)
    assert not outcome["ok"]
    assert dead.requests == 5, "one attempt plus the four retries"


def test_the_row_is_told_about_each_retry(tmp_path, monkeypatch):
    from src.core import downloader
    monkeypatch.setattr(downloader, "RETRY_DELAYS_SECONDS", (0.6, 0.01, 0.01, 0.01))
    payload = _iso_bytes()
    server = _FlakyServer(payload, piece=1_000, drops=1)
    notes = []
    task = DownloadTask("https://example.invalid/u.iso", str(tmp_path / "u.iso"), session=server)
    import threading
    done = threading.Event()
    task.start_async(progress_callback=lambda t: notes.append(t.note),
                     completion_callback=lambda ok, msg: done.set())
    assert done.wait(30)
    assert any(n.startswith("Connection lost, retrying in 1 s (1 of 4)") for n in notes), notes
    assert any(n.startswith("Reconnecting (1 of 4)") for n in notes), notes
    assert notes[-1] == "", "the note must clear once the transfer is moving again"
    assert task.note == ""


def test_cancel_during_the_retry_pause_stops_at_once(tmp_path, monkeypatch):
    import time
    from src.core import downloader
    monkeypatch.setattr(downloader, "RETRY_DELAYS_SECONDS", (30, 30, 30, 30))
    server = _FlakyServer(os.urandom(3_000), piece=1_000, drops=1)
    task = DownloadTask("https://example.invalid/u.iso", str(tmp_path / "u.iso"), session=server)
    done, outcome = _start(task)

    deadline = time.monotonic() + 5
    while not task.note and time.monotonic() < deadline:
        time.sleep(0.01)
    assert task.note.startswith("Connection lost")
    started = time.monotonic()
    task.cancel()
    assert done.wait(5), "cancel did not end the wait"
    assert time.monotonic() - started < 2
    assert not outcome["ok"]
    assert not (tmp_path / "u.iso.part").exists(), "a cancelled transfer keeps no partial file"
    assert server.requests == 1, "cancel was answered by another attempt"


# ------------------------------------------------------------- a fake mirror

DAY1 = "Mon, 01 Jun 2026 10:00:00 GMT"
DAY2 = "Tue, 02 Jun 2026 10:00:00 GMT"


class Mirror:
    """A session whose every request reaches one server.

    Answers ranges as RFC 9110 has it. `script` holds what the next requests
    get instead: a status, a (status, headers) pair, an exception to raise, or
    a number of bytes after which the connection drops, given as "drop:N".
    """

    def __init__(self, payload, etag='"v1"', modified=DAY1, script=(), ranges=True, headers=None):
        self.payload, self.etag, self.modified = payload, etag, modified
        self.script, self.ranges, self.extra = list(script), ranges, dict(headers or {})
        self.asked = []             # the Range of each request, "" for none
        self.sent = 0

    def get(self, url, headers=None, **kw):
        wanted = (headers or {}).get("Range", "")
        self.asked.append(wanted)
        self.last_headers, self.last_kw = headers, kw
        step = self.script.pop(0) if self.script else None
        if isinstance(step, Exception):
            raise step
        drop = int(step[5:]) if isinstance(step, str) else None
        if isinstance(step, int):
            step = (step, {})
        elif drop is not None:
            step = None
        out = {k: v for k, v in (("ETag", self.etag), ("Last-Modified", self.modified)) if v}
        out.update(self.extra)
        start = int(wanted[6:-1]) if wanted and self.ranges else 0
        if step:
            status, more = step
            out, body = dict(more), b""
        elif start >= len(self.payload):
            status, body = 416, b""
            out["Content-Range"] = f"bytes */{len(self.payload)}"
        else:
            body = self.payload[start:]
            status = 206 if start else 200
            out.setdefault("Content-Length", str(len(body)))
            if start:
                out["Content-Range"] = f"bytes {start}-{len(self.payload) - 1}/{len(self.payload)}"
        return self._response(url, status, out, body, drop)

    def _response(self, url, status, headers, body, drop):
        mirror = self

        class Resp(requests.Response):
            def close(self):
                pass

            def iter_content(self, chunk_size=1, decode_unicode=False):
                end = len(body) if drop is None else drop
                for at in range(0, end, 4096):
                    piece = body[at:min(at + 4096, end)]
                    mirror.sent += len(piece)
                    yield piece
                if drop is not None:
                    raise requests.exceptions.ConnectionError("link dropped")

        resp = Resp()
        resp.status_code, resp.url = status, url
        resp.headers.update(headers)
        return resp


def _run(task, timeout=20):
    """Run a transfer to its end: (success, message, [(note, phase), ...])."""
    said, ends = [], []
    task.start_async(progress_callback=lambda t: said.append((t.note, t.phase)),
                     completion_callback=lambda ok, msg: ends.append((ok, msg)))
    assert task.done.wait(timeout), "the transfer did not end"
    assert len(ends) == 1, "the end is reported exactly once"
    return ends[0][0], ends[0][1], said


def _task(mirror, dest, **kw):
    return DownloadTask("https://mirror.example/x.iso", str(dest), session=mirror, **kw)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _left(folder):
    return sorted(p.name for p in folder.iterdir())


def _interrupted(tmp_path, payload, at=16384, **kw):
    """Leave a partial download of `payload` behind, as stop() does."""
    dest = tmp_path / "x.iso"
    mirror = Mirror(payload, script=[f"drop:{at}"], **kw.pop("mirror", {}))
    task = _task(mirror, dest, **kw)
    task._wait_before_retry = lambda *a: task.stop()
    assert _run(task)[:2] == (False, "Paused")
    assert (tmp_path / "x.iso.part").stat().st_size == at
    return dest


def _wait_for(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "waited in vain"
        time.sleep(0.005)


# -------------------------------------------------- what counts as an image

def test_a_web_page_is_not_saved_as_the_iso(tmp_path):
    dest = tmp_path / "x.iso"
    dest.write_bytes(b"the old one")
    mirror = Mirror(b"<html>Sign in</html>", headers={"Content-Type": "text/html; charset=utf-8"})
    ok, msg, _ = _run(_task(mirror, dest))
    assert not ok and "web page instead of the ISO" in msg
    assert dest.read_bytes() == b"the old one"
    assert _left(tmp_path) == ["x.iso"]
    assert len(mirror.asked) == 1, "asking again gives the same page"


def test_a_login_page_does_not_cost_the_partial_file(tmp_path):
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    page = Mirror(b"<html>Sign in</html>", ranges=False, headers={"Content-Type": "text/html"})
    assert not _run(_task(page, dest))[0]
    mirror = Mirror(payload)
    assert _run(_task(mirror, dest))[0]
    assert mirror.asked == ["bytes=16384-"]


def test_an_error_sent_as_plain_text_does_not_cost_it_either(tmp_path):
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    ok, msg, _ = _run(_task(Mirror(b"Service busy", ranges=False), dest))
    assert not ok and "too small to be the ISO" in msg
    mirror = Mirror(payload)
    assert _run(_task(mirror, dest))[0]
    assert mirror.asked == ["bytes=16384-"]


def test_an_iso_without_a_checksum_must_look_like_one(tmp_path):
    dest = tmp_path / "x.iso"
    ok, msg, _ = _run(_task(Mirror(b"Out of order\n" * 9000), dest))
    assert not ok and "not an ISO image" in msg
    assert _left(tmp_path) == []

    udf = bytearray(60_000)
    udf[18 * 2048 + 1:18 * 2048 + 6] = b"NSR02"
    assert _run(_task(Mirror(bytes(udf)), dest))[0], "UDF without ISO9660 is an image too"
    assert _run(_task(Mirror(b"efi"), tmp_path / "netboot.xyz.efi"))[0], "only .iso is judged"


def test_responses_are_asked_for_uncompressed(tmp_path):
    mirror = Mirror(_iso_bytes())
    assert _run(_task(mirror, tmp_path / "x.iso"))[0]
    assert mirror.last_headers["Accept-Encoding"] == "identity"
    assert mirror.last_kw["timeout"][1] <= 20, "a blocked read holds a cancelled file this long"


def test_a_compressed_response_is_not_measured_by_its_compressed_size(tmp_path):
    """Some proxies compress anyway; Content-Length is then too small."""
    payload = _iso_bytes()
    mirror = Mirror(payload, headers={"Content-Encoding": "gzip", "Content-Length": "123"})
    task = _task(mirror, tmp_path / "x.iso")
    assert _run(task)[0]
    assert (tmp_path / "x.iso").read_bytes() == payload
    assert task.total_bytes == len(payload)


# ----------------------------------------------------------------- resuming

def test_a_stopped_download_resumes_and_leaves_nothing_behind(tmp_path):
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    mirror = Mirror(payload)
    task = _task(mirror, dest)
    assert _run(task)[0]
    assert mirror.asked == ["bytes=16384-"]
    assert dest.read_bytes() == payload
    assert task.digest == _sha(payload), "a resumed image gets its digest from the drive"
    assert _left(tmp_path) == ["x.iso"]


@pytest.mark.parametrize("new", [
    dict(etag='"v2"', modified=DAY2),
    dict(etag='"v2"', modified=""),
    dict(etag="", modified=""),
    dict(etag='W/"v1"', modified="", before='W/"v1"'),
], ids=["both-changed", "etag-changed", "nothing-to-compare", "weak-etag"])
def test_two_releases_are_never_glued_together(tmp_path, new):
    """The project replaced the image under the same name, at the same size.
    A weak ETag promises only something of the same meaning, not the same bytes."""
    old, current = _iso_bytes(seed=1), _iso_bytes(seed=2)
    new = dict(new)
    dest = _interrupted(tmp_path, old, mirror=dict(etag=new.pop("before", '"v1"')))
    assert _run(_task(Mirror(current, **new), dest))[0]
    assert dest.read_bytes() == current


def test_another_size_is_another_file_even_on_the_same_date(tmp_path):
    current = _iso_bytes(50_000, seed=2)
    dest = _interrupted(tmp_path, _iso_bytes())
    assert _run(_task(Mirror(current, etag='"other"'), dest))[0]
    assert dest.read_bytes() == current


def test_another_mirror_with_the_same_date_and_size_may_continue(tmp_path):
    """Every mirror makes up its own ETag for one and the same file."""
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    mirror = Mirror(payload, etag='"elsewhere"')
    assert _run(_task(mirror, dest))[0]
    assert mirror.asked == ["bytes=16384-"]


def test_with_a_published_checksum_any_mirror_may_continue(tmp_path):
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload, sha256=_sha(payload))
    mirror = Mirror(payload, etag="", modified=DAY2)
    assert _run(_task(mirror, dest, sha256=_sha(payload)))[0]
    assert mirror.asked == ["bytes=16384-"]


def test_a_new_checksum_or_version_starts_over(tmp_path):
    old, current = _iso_bytes(seed=1), _iso_bytes(seed=2)
    dest = _interrupted(tmp_path, old, sha256=_sha(old))
    mirror = Mirror(current)
    assert _run(_task(mirror, dest, sha256=_sha(current)))[0]
    assert mirror.asked == [""]

    dest.unlink()
    _interrupted(tmp_path, old, about={"version": "1"})
    mirror = Mirror(current)
    assert _run(_task(mirror, dest, about={"version": "2"}))[0]
    assert mirror.asked == [""]


def test_a_partial_file_without_a_record_is_trusted_only_with_a_checksum(tmp_path):
    """Written by a VEIM that kept none."""
    payload = _iso_bytes()
    dest, part = tmp_path / "x.iso", tmp_path / "x.iso.part"
    part.write_bytes(payload[:10_000])
    mirror = Mirror(payload)
    assert _run(_task(mirror, dest, sha256=_sha(payload)))[0]
    assert mirror.asked == ["bytes=10000-"]

    part.write_bytes(payload[:10_000])
    mirror = Mirror(payload)
    assert _run(_task(mirror, dest))[0]
    assert mirror.asked == [""]


def test_a_resumed_file_that_fails_its_checksum_starts_over_once(tmp_path):
    payload = _iso_bytes()
    dest, part = tmp_path / "x.iso", tmp_path / "x.iso.part"
    part.write_bytes(b"z" * 10_000)
    mirror = Mirror(payload)
    ok, _, said = _run(_task(mirror, dest, sha256=_sha(payload)))
    assert ok and dest.read_bytes() == payload
    assert mirror.asked == ["bytes=10000-", ""]
    assert any(note.startswith("The resumed file was damaged") for note, _ in said)

    part.write_bytes(b"z" * 10_000)
    mirror = Mirror(payload)
    ok, msg, _ = _run(_task(mirror, dest, sha256="0" * 64))
    assert not ok and "does not match the project's checksum" in msg
    assert len(mirror.asked) == 2, "once, not for ever"
    assert _left(tmp_path) == ["x.iso"]


def test_a_new_file_never_lies_beside_the_record_of_the_old_one(tmp_path):
    """Were the drive pulled out then, the one would pass for the other."""
    dest = _interrupted(tmp_path, _iso_bytes(seed=1))
    task = _task(Mirror(_iso_bytes(seed=2), etag='"v2"', modified=DAY2), dest)
    beside = []
    task._save_meta = lambda written: beside.append(os.path.exists(task.meta_path))
    assert _run(task)[0]
    assert beside and not any(beside)


def test_more_than_was_announced_is_not_the_image(tmp_path, quick_retries):
    payload = _iso_bytes()
    mirror = Mirror(payload + b"more", headers={"Content-Length": str(len(payload))})
    ok, msg, _ = _run(_task(mirror, tmp_path / "x.iso"))
    assert not ok and "more than it had announced" in msg
    assert _left(tmp_path) == []


def test_a_response_for_another_offset_is_not_appended(tmp_path):
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    mirror = Mirror(payload)
    answer = mirror.get

    def shifted(url, headers=None, **kw):
        resp = answer(url, headers=headers, **kw)
        if resp.status_code == 206:
            resp.headers["Content-Range"] = f"bytes 0-{len(payload) - 1}/{len(payload)}"
        return resp
    mirror.get = shifted
    assert _run(_task(mirror, dest))[0]
    assert dest.read_bytes() == payload
    assert mirror.asked == ["bytes=16384-", ""]
    assert mirror.sent == len(payload), "nothing of the wrong range was read"


@pytest.mark.parametrize("on_drive", [5_000, 20_000], ids=["short", "long"])
def test_a_retry_goes_by_the_file_and_not_by_the_counter(tmp_path, quick_retries, on_drive):
    """The stick lost contact and came back with a different length."""
    payload = _iso_bytes()
    dest, part = tmp_path / "x.iso", tmp_path / "x.iso.part"
    task = _task(Mirror(payload, script=["drop:12288"]), dest)
    wait = task._wait_before_retry

    def meanwhile(*a):
        part.write_bytes((payload[:12_288] + b"z" * 50_000)[:on_drive])
        wait(*a)
    task._wait_before_retry = meanwhile
    assert _run(task)[0]
    assert dest.read_bytes() == payload
    assert task.digest == _sha(payload)


def test_bytes_that_were_never_flushed_are_fetched_again(tmp_path):
    """After a pulled drive the file can be longer than what was written out,
    with a hole where the rest should be."""
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    with open(tmp_path / "x.iso.part", "ab") as f:
        f.write(b"\0" * 10_000)
    mirror = Mirror(payload)
    assert _run(_task(mirror, dest))[0]
    assert mirror.asked == ["bytes=16384-"]
    assert dest.read_bytes() == payload


@pytest.mark.parametrize("why", [dict(ranges=False), dict(etag="", modified="")],
                         ids=["no-ranges", "nothing-to-compare"])
def test_a_mirror_that_cannot_resume_is_not_asked_for_ever(tmp_path, quick_retries, why):
    """Every attempt starts from zero, and gets a little further each time."""
    payload = _iso_bytes(400_000)
    mirror = Mirror(payload, **why, script=[f"drop:{n * 4096}" for n in range(1, 60)])
    ok, _, _ = _run(_task(mirror, tmp_path / "x.iso"))
    assert not ok
    assert len(mirror.asked) <= 7


# ------------------------------------------------- everything already there

def _complete(tmp_path, payload, mirror=None, **kw):
    """Leave every byte behind, but not checked or renamed yet."""
    dest = tmp_path / "x.iso"
    task = _task(Mirror(payload, **(mirror or {})), dest, **kw)
    task._verify = task.stop            # stopped while it was being checked
    task._place = task._check_halted
    assert _run(task)[:2] == (False, "Paused")
    return dest


@pytest.mark.parametrize("known_by", ["checksum", "version"])
def test_a_complete_partial_file_needs_no_traffic(tmp_path, known_by):
    payload = _iso_bytes()
    kw = {"sha256": _sha(payload)} if known_by == "checksum" else {"about": {"version": "2"}}
    dest = _complete(tmp_path, payload, dict(etag="", modified=""), **kw)

    mirror = Mirror(payload)
    task = _task(mirror, dest, **kw)
    assert _run(task)[0]
    assert mirror.asked == []
    assert task.digest == _sha(payload)
    assert _left(tmp_path) == ["x.iso"]


@pytest.mark.parametrize("before, now", [({}, {}), ({}, {"version": "2"}), ({"version": "1"}, {})],
                         ids=["neither", "now", "before"])
def test_a_complete_file_of_an_unknown_release_is_confirmed_by_the_server(tmp_path, before, now):
    old, current = _iso_bytes(50_000, seed=1), _iso_bytes(seed=2)
    dest = _complete(tmp_path, old, about=before)
    mirror = Mirror(old)
    task = _task(mirror, dest, about=now)
    assert _run(task)[0]
    assert dest.read_bytes() == old and task.digest == _sha(old)
    assert mirror.sent == 1, "its last byte is enough"

    for new in (dict(payload=current, etag='"v2"', modified=DAY2),
                dict(payload=_iso_bytes(50_000, seed=3), etag='"v2"', modified=DAY2),
                dict(payload=current, etag="", modified="")):
        dest.unlink()
        _complete(tmp_path, old, about=before)
        mirror = Mirror(**new)
        assert _run(_task(mirror, dest, about=now))[0]
        assert dest.read_bytes() == new["payload"]


def test_a_record_of_nothing_written_starts_over(tmp_path):
    """The drive was pulled out before the first flush, and the server had
    not said how large the file is."""
    import json
    payload = _iso_bytes()
    (tmp_path / "x.iso.part").write_bytes(b"\0" * 5_000)
    (tmp_path / "x.iso.meta.part").write_text(json.dumps({"etag": '"v1"', "total": 0, "written": 0}))
    mirror = Mirror(payload)
    assert _run(_task(mirror, tmp_path / "x.iso"))[0]
    assert mirror.asked == [""]


@pytest.mark.parametrize("names_size", [True, False])
def test_a_complete_file_without_a_record_is_checked_not_fetched(tmp_path, names_size):
    payload = _iso_bytes()
    (tmp_path / "x.iso.part").write_bytes(payload)
    mirror = Mirror(payload, script=[] if names_size else [416])
    assert _run(_task(mirror, tmp_path / "x.iso", sha256=_sha(payload)))[0]
    assert mirror.sent == 0


def test_a_partial_file_longer_than_the_image_is_not_taken_for_it(tmp_path):
    payload = _iso_bytes()
    (tmp_path / "x.iso.part").write_bytes(b"z" * 50_000)
    mirror = Mirror(payload)
    ok, _, said = _run(_task(mirror, tmp_path / "x.iso", sha256=_sha(payload)))
    assert ok and mirror.asked == ["bytes=50000-", ""]
    assert not any("damaged" in note for note, _ in said), "no need to read it to know"


@pytest.fixture
def in_use(monkeypatch):
    """Names os.replace refuses to write to, as when a program has them open."""
    held, tried = set(), []
    replace = os.replace

    def refuse(src, dst):
        if os.path.basename(dst) in held:
            tried.append(dst)
            raise OSError(errno.EBUSY, "in use")
        return replace(src, dst)
    monkeypatch.setattr(downloader.os, "replace", refuse)
    return held, tried


def test_an_old_iso_in_use_is_waited_for(tmp_path, in_use):
    held, tried = in_use
    payload = _iso_bytes()
    dest = tmp_path / "x.iso"
    dest.write_bytes(b"old")
    held.add("x.iso")
    mirror = Mirror(payload)
    task = _task(mirror, dest)
    said = []
    task.start_async(progress_callback=lambda t: said.append((t.note, t.phase)))
    _wait_for(lambda: tried)
    held.clear()
    assert task.done.wait(10)
    assert dest.read_bytes() == payload
    assert ("Waiting for another program to close the file…", "flushing") in said
    assert len(mirror.asked) == 1, "the bytes were here: nothing to download again"


def test_an_old_iso_that_stays_in_use_fails_and_keeps_the_download(tmp_path, in_use, monkeypatch):
    held, _ = in_use
    monkeypatch.setattr(downloader, "IN_USE_PATIENCE_SECONDS", 0.05)
    payload = _iso_bytes()
    dest = tmp_path / "x.iso"
    dest.write_bytes(b"old")
    held.add("x.iso")
    mirror = Mirror(payload)
    ok, msg, _ = _run(_task(mirror, dest, about={"version": "2"}))
    assert not ok and "The old ISO is in use by another program" in msg
    assert dest.read_bytes() == b"old"
    held.clear()
    assert _run(_task(mirror, dest, about={"version": "2"}))[0]
    assert dest.read_bytes() == payload
    assert len(mirror.asked) == 1


@pytest.mark.parametrize("archive, mode", [("", "wb"), ("", "rb"), ("zip", "rb")],
                         ids=["writing", "checking", "unpacking"])
def test_a_partial_file_in_use_is_waited_for(tmp_path, monkeypatch, archive, mode):
    """A scanner opens a file right after it was closed."""
    payload = _iso_bytes()
    body = _zipped(payload) if archive else payload
    refused = []

    def held(path, how="r", **kw):
        if str(path).endswith("x.iso.part") and how == mode and len(refused) < 2:
            refused.append(how)
            raise OSError(errno.EBUSY, "in use")
        return open(path, how, **kw)
    monkeypatch.setattr(downloader, "open", held, raising=False)
    mirror = Mirror(body)
    ok, _, said = _run(_task(mirror, tmp_path / "x.iso", archive=archive))
    assert ok and len(refused) == 2
    assert (tmp_path / "x.iso").read_bytes() == payload
    assert "Waiting for another program to close the file…" in [note for note, _ in said]
    assert len(mirror.asked) == 1


@pytest.mark.skipif(os.name != "nt", reason="how Windows refuses")
@pytest.mark.parametrize("name", ["x.iso.part", "x.iso"])
def test_a_file_another_program_holds_open_on_windows(tmp_path, monkeypatch, name):
    """Python's open() says "Permission denied" for it and nothing more, and
    replacing the image fails as if access to it were denied."""
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    dest.write_bytes(b"old")
    read, no_sharing, open_existing = 0x80000000, 0, 3
    handle = ctypes.c_void_p(kernel32.CreateFileW(str(tmp_path / name), read, no_sharing, None,
                                                  open_existing, 0, None))
    try:
        with monkeypatch.context() as m:
            m.setattr(downloader, "IN_USE_PATIENCE_SECONDS", 0.05)
            ok, msg, _ = _run(_task(Mirror(payload), dest))
            assert not ok and "in use by another program" in msg
        task = _task(Mirror(payload), dest)
        task.start_async()
        _wait_for(lambda: task.note.startswith("Waiting for another program"))
    finally:
        kernel32.CloseHandle(handle)
    assert task.done.wait(10)
    assert dest.read_bytes() == payload


@pytest.mark.skipif(os.name != "nt", reason="how Windows refuses")
@pytest.mark.parametrize("code, message", [
    (19, "The drive is write-protected."),
    (5, "Could not write to the drive: Permission denied"),
], ids=["write-protected", "no-access"])
def test_a_file_that_may_not_be_written_is_not_waited_for(tmp_path, monkeypatch, code, message):
    def refuse(path, mode="r", **kw):
        if mode == "wb":
            downloader._crt._set_doserrno(code)
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return open(path, mode, **kw)
    monkeypatch.setattr(downloader, "open", refuse, raising=False)
    ok, msg, said = _run(_task(Mirror(_iso_bytes()), tmp_path / "x.iso"))
    assert not ok and msg == message
    assert not any("Waiting" in note for note, _ in said)


# -------------------------------------------------------- flush, then rename

@pytest.fixture
def flushes(monkeypatch):
    """Every flush, as (name, bytes in the file). Fails once told to."""
    done = []

    def flush(f):
        f.flush()
        name = os.path.basename(f.name)
        done.append((name, os.path.getsize(f.name)))
        if flush.fail and name.endswith((".iso.part", ".unpacking")):
            raise OSError(errno.EIO, "Input/output error")
    flush.fail = False
    done_and_flag = type("Flushes", (), {"done": done, "flush": flush})
    monkeypatch.setattr(downloader, "flush_to_drive", flush)
    return done_and_flag


def test_the_image_is_on_the_drive_before_it_gets_its_name(tmp_path, flushes, monkeypatch):
    payload = _iso_bytes(100_000)
    monkeypatch.setattr(downloader, "FLUSH_EVERY_BYTES", 40_000)
    monkeypatch.setattr(downloader, "BLOCK_BYTES", 10_000)
    replace, at_rename = os.replace, []

    def rename(src, dst):
        if str(dst).endswith("x.iso"):
            at_rename.extend(size for name, size in flushes.done if name == "x.iso.part")
        replace(src, dst)
    monkeypatch.setattr(downloader.os, "replace", rename)
    ok, _, said = _run(_task(Mirror(payload), tmp_path / "x.iso"))
    assert ok
    assert at_rename[-1] == len(payload)
    assert len(at_rename) > 2, "and in steps while it arrives, so the last one is short"
    assert ("Finishing writing to the drive…", "flushing") in said
    assert said[-1] == ("", "")


def test_the_rename_is_made_to_last(tmp_path, monkeypatch):
    flushed = []
    monkeypatch.setattr(downloader, "_flush_folder",
                        lambda folder: flushed.append((folder, _left(tmp_path))))
    assert _run(_task(Mirror(_iso_bytes()), tmp_path / "x.iso"))[0]
    (folder, held), = flushed
    assert folder == str(tmp_path)
    assert "x.iso" in held and "x.iso.part" not in held


@pytest.mark.skipif(os.name != "posix", reason="Windows has no such call")
def test_a_folder_can_be_flushed(tmp_path, monkeypatch):
    synced = []
    monkeypatch.setattr(downloader.os, "fsync", lambda fd: synced.append(os.fstat(fd).st_ino))
    downloader._flush_folder(str(tmp_path))
    assert synced == [tmp_path.stat().st_ino]
    downloader._flush_folder(str(tmp_path / "missing"))


def test_a_failed_flush_ends_the_transfer_without_another_download(tmp_path, flushes, quick_retries):
    dest = tmp_path / "x.iso"
    dest.write_bytes(b"old")
    flushes.flush.fail = True
    payload = _iso_bytes()
    mirror = Mirror(payload)
    ok, msg, _ = _run(_task(mirror, dest))
    assert not ok and msg.startswith("Could not write to the drive")
    assert dest.read_bytes() == b"old"
    assert len(mirror.asked) == 1

    # What was not flushed is not built on either.
    flushes.flush.fail = False
    assert _run(_task(mirror, dest))[0]
    assert dest.read_bytes() == payload
    assert mirror.asked == ["", ""]


def test_a_filesystem_that_cannot_flush_is_not_an_error(tmp_path, monkeypatch):
    def unsupported(fd):
        raise OSError(errno.EINVAL, "not supported")
    monkeypatch.setattr(downloader.os, "fsync", unsupported)
    assert _run(_task(Mirror(_iso_bytes()), tmp_path / "x.iso"))[0]


# ------------------------------------------------------------------ digests

def test_an_image_without_a_checksum_is_hashed_while_it_arrives(tmp_path, monkeypatch):
    payload = _iso_bytes()
    monkeypatch.setattr(downloader, "sha256_of", lambda *a, **kw: pytest.fail("read twice"))
    task = _task(Mirror(payload), tmp_path / "x.iso")
    assert _run(task)[0]
    assert task.digest == _sha(payload)


def test_a_published_checksum_is_compared_with_the_file_on_the_drive(tmp_path, monkeypatch):
    """Not with the bytes as they came in: the stick is what is being tested."""
    payload = _iso_bytes()
    read = []
    real = sha256_of
    monkeypatch.setattr(downloader, "sha256_of",
                        lambda path, **kw: (read.append(path), real(path, **kw))[1])
    task = _task(Mirror(payload), tmp_path / "x.iso", sha256=_sha(payload))
    ok, _, said = _run(task)
    assert ok and read == [task.part_path]
    assert task.digest == _sha(payload)
    phases = [phase for _, phase in said if phase]
    assert phases == ["flushing", "verifying", "flushing"]
    assert ("Verifying the download", "verifying") in said


def _zipped(payload, name="memtest.iso"):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, payload)
    return buf.getvalue()


def test_the_digest_of_an_archive_is_that_of_the_image_inside(tmp_path, flushes):
    payload = _iso_bytes()
    archive = _zipped(payload)
    task = _task(Mirror(archive), tmp_path / "x.iso", sha256=_sha(archive), archive="zip")
    ok, _, said = _run(task)
    assert ok and task.digest == _sha(payload)
    assert ("Unpacking", "unpacking") in said
    assert ("x.iso.unpacking", len(payload)) in flushes.done
    assert _left(tmp_path) == ["x.iso"]


def test_an_archive_that_does_not_unpack_leaves_the_old_image(tmp_path, monkeypatch):
    """The old one used to be deleted before the new one was unpacked."""
    dest = tmp_path / "x.iso"
    dest.write_bytes(b"old")
    archive = _zipped(_iso_bytes())
    # Room for the archive, but not for what is in it.
    monkeypatch.setattr(downloader.shutil, "disk_usage",
                        lambda p: (10 ** 9, 0, len(archive) if not (tmp_path / "x.iso.part").exists()
                                   else 1000))
    mirror = Mirror(archive)
    ok, msg, _ = _run(_task(mirror, dest, archive="zip", about={"version": "2"}))
    assert not ok and "Not enough space" in msg
    assert dest.read_bytes() == b"old"
    monkeypatch.undo()
    monkeypatch.setattr(downloader.paths, "user_data_dir", lambda: str(tmp_path / "user"))
    assert _run(_task(mirror, dest, archive="zip", about={"version": "2"}))[0]
    assert len(mirror.asked) == 1, "the archive was here"


def test_a_damaged_archive_is_not_kept(tmp_path):
    """It would be found complete, and fail, at every further attempt."""
    dest = tmp_path / "x.iso"
    ok, msg, _ = _run(_task(Mirror(b"PK not a zip" * 100), dest, archive="zip"))
    assert not ok and "archive is damaged" in msg
    assert _left(tmp_path) == []


# ---------------------------------------------------------- cancel and stop

def test_cancel_while_verifying_leaves_nothing_on_the_drive(tmp_path, monkeypatch):
    payload = _iso_bytes()
    dest = tmp_path / "x.iso"
    dest.write_bytes(b"old")
    task = _task(Mirror(payload), dest, sha256=_sha(payload))
    real, read = sha256_of, []

    def slow(path, on_block):
        def block(done):
            read.append(done)
            task.cancel()
            on_block(done)
        return real(path, chunk_size=1000, on_block=block)
    monkeypatch.setattr(downloader, "sha256_of", slow)
    assert _run(task)[:2] == (False, "Cancelled by user")
    assert read == [1000], "the rest of the image is not read first"
    assert dest.read_bytes() == b"old"
    assert _left(tmp_path) == ["x.iso"]
    assert task.digest == ""


def test_stop_while_unpacking_keeps_the_archive(tmp_path, monkeypatch):
    archive = _zipped(_iso_bytes())
    dest = tmp_path / "x.iso"
    task = _task(Mirror(archive), dest, archive="zip")
    real = downloader.extract_iso_from_zip

    def slow(*a, **kw):
        task.stop()
        return real(*a, **kw)
    monkeypatch.setattr(downloader, "extract_iso_from_zip", slow)
    assert _run(task)[:2] == (False, "Paused")
    assert task.is_stopped and task.halted and not task.is_cancelled
    assert _left(tmp_path) == ["x.iso.meta.part", "x.iso.part"]


def test_a_cancel_that_comes_after_the_rename_is_too_late(tmp_path, monkeypatch):
    """The image is there, so the end has to say so: a cancelled transfer that
    nobody records comes back as a second copy."""
    payload = _iso_bytes()
    task = _task(Mirror(payload), tmp_path / "x.iso")
    replace = os.replace

    def rename(src, dst):
        replace(src, dst)
        if str(dst).endswith("x.iso"):
            task.cancel()
    monkeypatch.setattr(downloader.os, "replace", rename)
    assert _run(task)[:2] == (True, "Success")
    assert not task.is_cancelled
    task.cancel()
    assert not task.is_cancelled
    assert (tmp_path / "x.iso").read_bytes() == payload


def test_giving_up_on_a_paused_download_removes_its_files(tmp_path):
    payload = _iso_bytes()
    task = _task(Mirror(payload, script=["drop:16384"]), tmp_path / "x.iso")
    task._wait_before_retry = lambda *a: task.stop()
    _run(task)
    assert _left(tmp_path) == ["x.iso.meta.part", "x.iso.part"]
    task.cancel()
    assert _left(tmp_path) == []


def test_giving_up_before_the_start_removes_the_files_too(tmp_path):
    dest = _interrupted(tmp_path, _iso_bytes())
    _task(Mirror(b""), dest).cancel()
    assert _left(tmp_path) == []

    _interrupted(tmp_path, _iso_bytes())
    _task(Mirror(b""), dest).stop()
    assert _left(tmp_path) == ["x.iso.meta.part", "x.iso.part"]


def test_giving_up_while_waiting_for_a_paused_one_removes_its_files(tmp_path):
    first, gate = _held(tmp_path)
    first.stop()
    second = _task(Mirror(_iso_bytes()), tmp_path / "x.iso")
    said, ends = [], []
    second.start_async(progress_callback=lambda t: said.append(t.note),
                       completion_callback=lambda *a: ends.append(a))
    _wait_for(lambda: said)
    second.cancel()
    assert second.done.wait(5)
    assert ends == [(False, "Cancelled by user")]
    gate.set()
    assert first.done.wait(10)
    assert _left(tmp_path) == []


def test_a_task_halted_before_it_starts_still_reports_its_end(tmp_path):
    task = _task(Mirror(_iso_bytes()), tmp_path / "x.iso")
    task.cancel()
    assert _run(task)[:2] == (False, "Cancelled by user")
    task = _task(Mirror(_iso_bytes()), tmp_path / "x.iso")
    task.stop()
    assert _run(task)[:2] == (False, "Paused")
    assert _left(tmp_path) == []


def test_cancel_gives_the_room_back_while_the_read_still_blocks(tmp_path):
    gate = threading.Event()
    task = DownloadTask("https://mirror.example/x.iso", str(tmp_path / "x.iso"),
                        session=_held_session(_iso_bytes(), gate))
    task.start_async()
    _wait_for(lambda: task.downloaded_bytes)
    assert downloader.reserved_bytes() > 0
    task.cancel()
    assert downloader.reserved_bytes() == 0
    assert not task.done.is_set()
    gate.set()
    assert task.done.wait(10)
    assert _left(tmp_path) == []
    assert downloader.reserved_bytes() == 0


def test_room_can_be_claimed_before_the_thread_runs(tmp_path):
    task = _task(Mirror(_iso_bytes()), tmp_path / "x.iso")
    downloader.reserve(task, 5_000)
    assert downloader.reserved_bytes() == 5_000
    assert downloader.reserved_bytes(except_task=task) == 0
    task.stop()
    assert downloader.reserved_bytes() == 0
    downloader.reserve(task, 5_000)
    assert downloader.reserved_bytes() == 0, "a halted transfer claims nothing"


def test_silence_is_measured_while_a_read_is_pending(tmp_path, monkeypatch):
    gate = threading.Event()
    task = DownloadTask("https://mirror.example/x.iso", str(tmp_path / "x.iso"),
                        session=_held_session(_iso_bytes(), gate))
    assert task.stalled_seconds == 0
    task.start_async()
    _wait_for(lambda: task.downloaded_bytes and task.stalled_seconds > 0.05)
    gate.set()
    assert task.done.wait(10)
    assert task.stalled_seconds == 0


@pytest.fixture
def socket_server():
    """A real server: how the socket is read is what counts here, and a
    made-up response has none. Give it (headers, body, piece, pause)."""
    import http.server
    over = threading.Event()
    reply = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            headers, body, piece, pause = reply
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            for header in headers.items():
                self.send_header(*header)
            self.end_headers()
            for at in range(0, len(body), piece):
                if over.wait(pause):
                    break
                try:
                    self.wfile.write(body[at:at + piece])
                except OSError:
                    break

        def log_message(self, *a):
            pass
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield reply, f"http://127.0.0.1:{httpd.server_address[1]}/x.iso"
    over.set()
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize("has_read1", [True, False], ids=["read1", "older-urllib3"])
def test_a_slow_transfer_is_neither_silent_nor_deaf(tmp_path, socket_server, monkeypatch, has_read1):
    """It would take over 4 s, and all of it fits in one chunk."""
    if not has_read1:
        monkeypatch.setattr(urllib3.response.HTTPResponse, "read1", property(), raising=False)
    reply, url = socket_server
    reply[:] = {}, _iso_bytes(100_000), 500, 0.02
    task = DownloadTask(url, str(tmp_path / "x.iso"))
    task.start_async()
    _wait_for(lambda: task.downloaded_bytes)
    before, silences, began = task.downloaded_bytes, [], time.monotonic()
    for _ in range(60):
        silences.append(task.stalled_seconds)
        time.sleep(0.02)
    # The server sleeps as badly as this does on a computer that is busy.
    slower = max(1.0, (time.monotonic() - began) / (60 * 0.02))
    assert task.downloaded_bytes > before
    assert max(silences) < 1.5 * slower
    task.cancel()
    assert task.done.wait(1.5), "the path has to come free for the next attempt"
    assert _left(tmp_path) == []


def test_a_response_that_is_compressed_all_the_same_is_unpacked(tmp_path, socket_server):
    import gzip
    payload = _iso_bytes(300_000)
    reply, url = socket_server
    reply[:] = {"Content-Encoding": "gzip"}, gzip.compress(payload), 50_000, 0
    assert _run(DownloadTask(url, str(tmp_path / "x.iso")))[0]
    assert (tmp_path / "x.iso").read_bytes() == payload


def test_a_secure_connection_that_breaks_is_named(tmp_path, quick_retries):
    class Raw:
        def read1(self, size):
            raise urllib3.exceptions.SSLError("decryption failed or bad record mac")
    mirror = Mirror(_iso_bytes())
    get = mirror.get

    def broken(*a, **kw):
        resp = get(*a, **kw)
        resp.raw = Raw()
        return resp
    mirror.get = broken
    ok, msg, _ = _run(_task(mirror, tmp_path / "x.iso"))
    assert not ok and msg == downloader.DAMAGED
    assert len(mirror.asked) == 5


def test_only_the_server_can_be_silent(tmp_path, monkeypatch):
    """The pause before a retry and the check at the end take minutes, and
    nobody waits for the mirror meanwhile."""
    monkeypatch.setattr(downloader, "RETRY_DELAYS_SECONDS", (0.3, 0.3, 0.3, 0.3))
    payload = _iso_bytes()
    seen = {}
    real = sha256_of

    def slow(path, **kw):
        time.sleep(0.05)
        seen["verifying"] = task.stalled_seconds
        return real(path, **kw)
    monkeypatch.setattr(downloader, "sha256_of", slow)
    # Complete but for its record, so that the server is asked first.
    (tmp_path / "x.iso.part").write_bytes(payload)
    task = _task(Mirror(payload, script=[requests.exceptions.ReadTimeout("slow")]),
                 tmp_path / "x.iso", sha256=_sha(payload))
    pause = time.sleep

    def sleep(seconds):
        pause(seconds)
        if task.note.startswith("The mirror stopped"):
            seen["pause"] = task.stalled_seconds
    monkeypatch.setattr(downloader.time, "sleep", sleep)
    assert _run(task)[0]
    assert seen == {"pause": 0, "verifying": 0}


# ------------------------------------------------------- one writer per path

def _held(tmp_path, name="x.iso"):
    gate = threading.Event()
    task = DownloadTask("https://mirror.example/x.iso", str(tmp_path / name),
                        session=_held_session(_iso_bytes(), gate))
    task.start_async()
    _wait_for(lambda: task.downloaded_bytes)
    return task, gate


def test_a_second_task_on_one_image_is_refused(tmp_path):
    first, gate = _held(tmp_path)
    mirror = Mirror(_iso_bytes())
    # Sticks ignore case, so this is the same file on most of them.
    ok, msg, _ = _run(_task(mirror, tmp_path / "X.ISO"))
    assert not ok and "already being downloaded" in msg
    assert mirror.asked == []
    gate.set()
    assert first.done.wait(10)
    assert (tmp_path / "x.iso").read_bytes() == _iso_bytes(), "the first one was not disturbed"


def test_cancelling_a_refused_task_leaves_the_files_alone(tmp_path):
    first, gate = _held(tmp_path)
    second = _task(Mirror(b""), tmp_path / "x.iso")
    assert not _run(second)[0]
    first.stop()
    second.cancel()
    assert not first.is_cancelled
    gate.set()
    assert first.done.wait(10)
    assert _left(tmp_path) == ["x.iso.meta.part", "x.iso.part"]


def test_a_new_attempt_waits_for_the_one_that_was_cancelled(tmp_path):
    first, gate = _held(tmp_path)
    first.cancel()
    payload = _iso_bytes(seed=5)
    mirror = Mirror(payload)
    second = _task(mirror, tmp_path / "x.iso")
    said, ends = [], []
    second.start_async(progress_callback=lambda t: said.append(t.note),
                       completion_callback=lambda *a: ends.append(a))
    _wait_for(lambda: said)
    assert said[0].startswith("Waiting for the previous attempt")
    assert mirror.asked == []
    gate.set()
    assert second.done.wait(10)
    assert ends == [(True, "Success")]
    assert (tmp_path / "x.iso").read_bytes() == payload


def test_the_path_is_free_when_the_end_is_reported(tmp_path):
    """Whoever is told of a failure may start again right there."""
    dest = tmp_path / "x.iso"
    payload = _iso_bytes()
    second = _task(Mirror(payload), dest)
    result = []

    def failed(ok, msg):
        second.start_async(completion_callback=lambda *a: result.append(a))
        second.done.wait(10)
    first = _task(Mirror(payload, script=[410]), dest)
    first.start_async(completion_callback=failed)
    assert first.done.wait(15)
    assert result == [(True, "Success")]


def test_a_second_veim_process_is_refused_too(tmp_path):
    import subprocess
    import sys
    dest = tmp_path / "x.iso"
    script = ("import sys\n"
              "from src.core import downloader as d\n"
              "d.paths.user_data_dir = lambda: sys.argv[2]\n"
              "lock = d._process_lock(d._path_key(sys.argv[1]))\n"
              "print(lock.tryLock(0), flush=True)\n"
              "sys.stdin.read()\n")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    other = subprocess.Popen(
        [sys.executable, "-c", script, str(dest), downloader.paths.user_data_dir()],
        cwd=root, env={**os.environ, "PYTHONPATH": root}, text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        assert other.stdout.readline().strip() == "True"
        (tmp_path / "x.iso.part").write_bytes(b"theirs")
        payload = _iso_bytes()
        # Its download has been running for hours.
        lock = downloader._process_lock(downloader._path_key(str(dest)))
        assert lock.staleLockTime() == 0
        os.utime(lock.fileName(), (time.time() - 90_000,) * 2)
        ok, msg, _ = _run(_task(Mirror(payload), dest))
        assert not ok and "another VEIM window" in msg
        assert downloader.find_partials(str(tmp_path)) == []
        assert (tmp_path / "x.iso.part").read_bytes() == b"theirs"
    finally:
        other.kill()            # as in a crash: the lock file stays behind
        other.communicate()
    assert [p.filename for p in downloader.find_partials(str(tmp_path))] == ["x.iso"]
    assert _run(_task(Mirror(payload), dest))[0], "the lock of a dead process is no obstacle"


# -------------------------------------------------- what is retried, and how

@pytest.mark.parametrize("status, requests_made", [
    (401, 1), (403, 2), (410, 1), (404, 2), (503, 5), (429, 5)])
def test_which_answers_are_worth_asking_again(tmp_path, quick_retries, status, requests_made):
    """403 is asked once more as curl; 404 once more, because a redirector may
    pick another mirror."""
    mirror = Mirror(b"", script=[status] * 9)
    ok, _, said = _run(_task(mirror, tmp_path / "x.iso"))
    assert not ok
    assert len(mirror.asked) == requests_made
    assert not any("Connection lost" in note for note, _ in said)


@pytest.mark.parametrize("problem, note", [
    (404, "The mirror did not have the file, retrying in 1 s (1 of 1)"),
    (503, "The mirror is having trouble (HTTP 503), retrying in 1 s (1 of 4)"),
    (429, "The mirror is busy (HTTP 429), retrying in 1 s (1 of 4)"),
    (requests.exceptions.ReadTimeout("slow"),
     "The mirror stopped responding, retrying in 1 s (1 of 4)"),
    (requests.exceptions.ConnectionError(urllib3.exceptions.MaxRetryError(
        None, "/x.iso", urllib3.exceptions.NewConnectionError(None, "refused"))),
     "Could not reach the mirror, retrying in 1 s (1 of 4)"),
    ("drop:4096", "Connection lost, retrying in 1 s (1 of 4)"),
], ids=["404", "503", "429", "timeout", "unreachable", "dropped"])
def test_the_note_names_what_happened(tmp_path, quick_retries, problem, note):
    payload = _iso_bytes()
    ok, _, said = _run(_task(Mirror(payload, script=[problem]), tmp_path / "x.iso"))
    assert ok, "one such answer is survived"
    assert note in [n for n, _ in said]


def test_a_missing_file_is_forgiven_again_once_the_download_moved_on(tmp_path, quick_retries):
    mirror = Mirror(_iso_bytes(), script=[404, "drop:8192", 404])
    assert _run(_task(mirror, tmp_path / "x.iso"))[0]


def test_retry_after_is_respected_up_to_a_limit():
    def asked(value):
        resp = requests.Response()
        resp.headers["Retry-After"] = value
        return DownloadTask._retry_after(requests.exceptions.HTTPError(response=resp))

    from email.utils import formatdate
    assert asked("7") == 7
    assert 50 < asked(formatdate(time.time() + 60, usegmt=True)) <= 60
    assert asked("86400") == downloader.RETRY_AFTER_LIMIT_SECONDS
    assert asked("soon") == asked("") == 0
    assert DownloadTask._retry_after(ValueError()) == 0


def test_a_busy_mirror_is_given_the_time_it_asked_for(tmp_path, quick_retries):
    mirror = Mirror(_iso_bytes(), script=[(503, {"Retry-After": "77"})])
    task = _task(mirror, tmp_path / "x.iso")
    waits = []
    task._wait_before_retry = lambda seconds, *a: waits.append(seconds)
    assert _run(task)[0]
    assert waits == [77]


def test_a_certificate_error_is_not_retried(tmp_path, quick_retries):
    bad = requests.exceptions.SSLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    mirror = Mirror(b"", script=[bad] * 9)
    ok, msg, _ = _run(_task(mirror, tmp_path / "x.iso"))
    assert not ok and "certificate" in msg
    assert len(mirror.asked) == 1


# ------------------------------------------------------------ drive problems

@pytest.fixture
def broken_drive(monkeypatch):
    """Writes to .part fail with the error put here."""
    problem = {}

    class File:
        def __init__(self, f):
            self._f = f

        def write(self, data):
            if problem:
                raise problem["error"]
            return self._f.write(data)

        def __getattr__(self, name):
            return getattr(self._f, name)

    def opened(path, mode="r", **kw):
        f = open(path, mode, **kw)
        return File(f) if str(path).endswith(".iso.part") and mode != "rb" else f
    monkeypatch.setattr(downloader, "open", opened, raising=False)
    return problem


@pytest.mark.parametrize("error, message", [
    (OSError(errno.EIO, "Input/output error"), "Could not write to the drive: Input/output error"),
    (OSError(errno.EROFS, "Read-only"), "The drive is write-protected."),
    (OSError(errno.ENODEV, "No such device"), "The drive was disconnected."),
], ids=["io", "read-only", "gone"])
def test_a_drive_error_is_named_and_not_answered_by_a_download(
        tmp_path, quick_retries, broken_drive, error, message):
    broken_drive["error"] = error
    mirror = Mirror(_iso_bytes())
    ok, msg, said = _run(_task(mirror, tmp_path / "x.iso"))
    assert not ok and msg.startswith(message)
    assert len(mirror.asked) == 1
    assert not any("Connection" in note for note, _ in said)


def test_a_full_drive_is_only_called_full_when_it_is(tmp_path, broken_drive, monkeypatch):
    broken_drive["error"] = OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(downloader.shutil, "disk_usage", lambda p: (10 ** 12, 0, 5 * 1024 ** 3))
    _, msg, _ = _run(_task(Mirror(_iso_bytes()), tmp_path / "x.iso"))
    assert "5.00 GB free" in msg
    monkeypatch.setattr(downloader.shutil, "disk_usage", lambda p: (10 ** 12, 0, 10 ** 6))
    _, msg, _ = _run(_task(Mirror(_iso_bytes()), tmp_path / "y.iso"))
    assert msg.startswith("The drive is full")


def test_a_drive_that_is_gone_before_the_start_ends_the_transfer(tmp_path):
    """The thread used to die there, and the row stayed on "Starting…"."""
    dest = tmp_path / "unplugged" / "Managed_ISOs" / "x.iso"
    ok, msg, _ = _run(_task(Mirror(_iso_bytes()), dest))
    assert not ok and msg.startswith("The drive was disconnected. Try again once it is back")
    assert _left(tmp_path) == [], "the folder must not be made on another disk"
    assert _run(_task(Mirror(_iso_bytes()), tmp_path / "Managed_ISOs" / "x.iso"))[0]


def test_an_unexpected_error_is_reported_as_the_end(tmp_path):
    task = _task(Mirror(_iso_bytes()), tmp_path / "x.iso")
    task._transfer = lambda: 1 / 0
    assert _run(task)[0] is False


def test_a_view_that_is_gone_does_not_end_the_download(tmp_path):
    def gone(_):
        raise RuntimeError("Internal C++ object already deleted")
    task = _task(Mirror(_iso_bytes()), tmp_path / "x.iso")
    ends = []
    task.start_async(progress_callback=gone, completion_callback=lambda *a: ends.append(a))
    assert task.done.wait(10)
    assert ends == [(True, "Success")]


# -------------------------------------------------------- limits of the drive

def test_fat_is_recognised_on_every_system(monkeypatch):
    from src.core import drive

    class Volume:
        def __init__(self, path):
            pass

        def isValid(self):
            return Volume.name is not None

        def fileSystemType(self):
            return Volume.name.encode()
    monkeypatch.setattr(drive, "QStorageInfo", Volume)
    monkeypatch.setattr(drive.os, "name", "posix")
    for name, limit in (("FAT32", 2 ** 32 - 1), ("vfat", 2 ** 32 - 1), ("msdos", 2 ** 32 - 1),
                        ("exFAT", None), ("NTFS", None), ("fuseblk", None), (None, None)):
        Volume.name = name
        assert drive.max_file_size("E:/") == limit, name


def test_a_file_too_large_for_fat32_is_refused_before_anything_is_written(tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "max_file_size", lambda folder: 30_000)
    mirror = Mirror(_iso_bytes())
    ok, msg, _ = _run(_task(mirror, tmp_path / "x.iso"))
    assert not ok and "FAT32" in msg and "exFAT" in msg
    assert mirror.sent == 0 and _left(tmp_path) == []

    # In an archive it is the image that has to fit.
    archive = _zipped(b"\0" * 40_000)
    assert len(archive) < 30_000
    ok, msg, _ = _run(_task(Mirror(archive), tmp_path / "x.iso", archive="zip"))
    assert not ok and "FAT32" in msg


def test_a_partial_file_that_is_replaced_counts_as_free_space(tmp_path, monkeypatch):
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    monkeypatch.setattr(downloader.shutil, "disk_usage",
                        lambda p: (10 ** 9, 0, len(payload) - 16384))
    mirror = Mirror(payload, ranges=False)
    assert _run(_task(mirror, dest))[0]


def test_a_refused_start_over_keeps_the_partial_file(tmp_path, monkeypatch):
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload)
    monkeypatch.setattr(downloader.shutil, "disk_usage", lambda p: (10 ** 9, 0, 10))
    ok, msg, _ = _run(_task(Mirror(payload, ranges=False), dest))
    assert not ok and "Not enough space" in msg
    assert (tmp_path / "x.iso.part").stat().st_size == 16384


# -------------------------------------------------- unfinished downloads

ABOUT = {"key": "arch", "flavor_id": "standard", "display_name": "Arch Linux", "version": "2026.12"}


def test_unfinished_downloads_are_listed_with_what_they_are(tmp_path):
    _interrupted(tmp_path, _iso_bytes(), about=ABOUT)
    (tmp_path / "older.iso.part").write_bytes(b"x" * 700)       # by a VEIM without records
    for other in ("notes.txt.part", "._x.iso.part", "whole.iso", "empty.iso.part",
                  "half.iso.crdownload"):
        (tmp_path / other).write_bytes(b"" if other.startswith("empty") else b"x")

    older, ours = downloader.find_partials(str(tmp_path))
    assert (older.filename, older.size_bytes, older.total_bytes, older.key, older.url) == \
        ("older.iso", 700, 0, "", "")
    assert ours.path == str(tmp_path / "x.iso.part")
    assert (ours.filename, ours.size_bytes, ours.total_bytes) == ("x.iso", 16384, 40000)
    assert {k: getattr(ours, k) for k in ABOUT} == ABOUT
    assert ours.url == "https://mirror.example/x.iso"
    assert downloader.find_partials(str(tmp_path / "missing")) == []


@pytest.mark.parametrize("replaces", ["old.iso", "", None])
def test_what_it_replaces_is_kept_with_it(tmp_path, replaces):
    """"" for nothing, which is not the same as not knowing."""
    _interrupted(tmp_path, _iso_bytes(), about={**ABOUT, "replaces": replaces})
    assert downloader.find_partials(str(tmp_path))[0].replaces == replaces


@pytest.mark.parametrize("record", ["", "[]", '{"total": "x", "version": null, "written": -1}'])
def test_a_damaged_record_is_not_trusted(tmp_path, record):
    (tmp_path / "x.iso.part").write_bytes(b"x" * 700)
    (tmp_path / "x.iso.meta.part").write_text(record)
    found, = downloader.find_partials(str(tmp_path))
    assert (found.total_bytes, found.version) == (0, "")
    payload = _iso_bytes()
    assert _run(_task(Mirror(payload), tmp_path / "x.iso"))[0]
    assert (tmp_path / "x.iso").read_bytes() == payload


def test_the_download_of_a_running_task_is_not_listed_or_discarded(tmp_path):
    task, gate = _held(tmp_path)
    try:
        assert downloader.find_partials(str(tmp_path)) == []
        partial = downloader.Partial(path=task.part_path, filename="x.iso", size_bytes=10)
        assert "being downloaded" in downloader.discard_partial(partial)
        assert os.path.exists(task.part_path)
    finally:
        gate.set()
    assert task.done.wait(10)


def test_discarding_removes_the_record_too(tmp_path):
    _interrupted(tmp_path, _iso_bytes())
    partial, = downloader.find_partials(str(tmp_path))
    assert downloader.discard_partial(partial) == ""
    assert _left(tmp_path) == []
    assert downloader.discard_partial(partial) == "", "gone already is as good"


def test_a_partial_file_that_cannot_be_deleted_says_so_and_stays_listed(tmp_path, monkeypatch):
    _interrupted(tmp_path, _iso_bytes(), about=ABOUT)
    partial, = downloader.find_partials(str(tmp_path))

    def refuse(path):
        raise PermissionError(errno.EACCES, "Permission denied")
    monkeypatch.setattr(downloader.os, "remove", refuse)
    assert downloader.discard_partial(partial) == "Could not delete x.iso.part: Permission denied"
    assert downloader.find_partials(str(tmp_path)) == [partial]


# ------------------------------------------------- copies of local files

def test_a_local_image_is_copied_checked_and_kept(tmp_path, flushes):
    payload = _iso_bytes(300_000)
    source = tmp_path / "mine.iso"
    source.write_bytes(payload)
    (tmp_path / "drive").mkdir()
    task = downloader.CopyTask(str(source), str(tmp_path / "drive" / "x.iso"), about={"key": "arch"})
    ok, _, said = _run(task)
    assert ok
    assert (tmp_path / "drive" / "x.iso").read_bytes() == source.read_bytes() == payload
    assert task.digest == _sha(payload)
    assert task.downloaded_bytes == task.total_bytes == len(payload)
    assert [phase for _, phase in said if phase] == ["flushing", "verifying", "flushing"]
    assert ("x.iso.copy.part", len(payload)) in flushes.done
    assert _left(tmp_path / "drive") == ["x.iso"]


def test_a_copy_that_differs_from_the_original_is_discarded(tmp_path, monkeypatch):
    source = tmp_path / "mine.iso"
    source.write_bytes(_iso_bytes())
    (tmp_path / "drive").mkdir()
    monkeypatch.setattr(downloader, "sha256_of", lambda *a, **kw: "0" * 64)
    ok, msg, _ = _run(downloader.CopyTask(str(source), str(tmp_path / "drive" / "x.iso")))
    assert not ok and "differs from the original" in msg
    assert _left(tmp_path / "drive") == []
    assert source.exists()


@pytest.mark.parametrize("end, message", [("stop", "Paused"), ("cancel", "Cancelled by user")])
def test_an_unfinished_copy_is_not_kept(tmp_path, monkeypatch, end, message):
    source = tmp_path / "mine.iso"
    source.write_bytes(_iso_bytes())
    (tmp_path / "drive").mkdir()
    task = downloader.CopyTask(str(source), str(tmp_path / "drive" / "x.iso"))
    monkeypatch.setattr(downloader, "sha256_of", lambda *a, on_block, **kw: on_block(1))
    task._report = lambda *a, **kw: getattr(task, end)() if "verifying" in a else None
    assert _run(task)[:2] == (False, message)
    assert _left(tmp_path / "drive") == []


@pytest.mark.parametrize("how", ["no source", "empty", "no room", "cancelled"])
def test_a_copy_that_never_began_leaves_a_paused_download_alone(tmp_path, monkeypatch, how):
    folder = tmp_path / "drive"
    folder.mkdir()
    dest = _interrupted(folder, _iso_bytes())
    source = tmp_path / "mine.iso"
    if how != "no source":
        source.write_bytes(b"" if how == "empty" else _iso_bytes(seed=3))
    if how == "no room":
        monkeypatch.setattr(downloader.shutil, "disk_usage", lambda p: (10 ** 9, 0, 10))

    task = downloader.CopyTask(str(source), str(dest))
    if how == "cancelled":
        task.cancel()
    assert not _run(task)[0]
    task.cancel()                   # clearing the row that failed
    assert _left(folder) == ["x.iso.meta.part", "x.iso.part"]


def test_a_copy_shares_the_limits_and_the_guard(tmp_path, monkeypatch):
    source = tmp_path / "mine.iso"
    source.write_bytes(_iso_bytes())
    folder = tmp_path / "drive"
    folder.mkdir()

    def copy():
        ok, msg, _ = _run(downloader.CopyTask(str(source), str(folder / "x.iso")))
        assert not ok
        return msg

    task, gate = _held(folder)
    assert "already being downloaded" in copy()
    gate.set()
    assert task.done.wait(10)
    before = (folder / "x.iso").read_bytes()

    with monkeypatch.context() as m:
        m.setattr(downloader, "max_file_size", lambda f: 1000)
        assert "FAT32" in copy()
    with monkeypatch.context() as m:
        m.setattr(downloader.shutil, "disk_usage", lambda p: (10 ** 9, 0, 1000))
        assert "Not enough space" in copy()
    assert (folder / "x.iso").read_bytes() == before
    assert _left(folder) == ["x.iso"]


def test_a_copy_does_not_replace_what_turned_up_meanwhile(tmp_path):
    source = tmp_path / "mine.iso"
    source.write_bytes(_iso_bytes())
    (tmp_path / "drive").mkdir()
    dest = tmp_path / "drive" / "x.iso"
    task = downloader.CopyTask(str(source), str(dest))
    task._report = lambda *a, **kw: dest.write_bytes(b"theirs") if "verifying" in a else None
    ok, msg, _ = _run(task)
    assert not ok and "x.iso has turned up on the drive" in msg
    assert dest.read_bytes() == b"theirs" and _left(tmp_path / "drive") == ["x.iso"]


def test_what_a_killed_copy_leaves_is_told_from_a_download(tmp_path):
    source = tmp_path / "mine.iso"
    source.write_bytes(_iso_bytes(300_000))
    folder = tmp_path / "drive"
    folder.mkdir()
    left = {}

    def killed(*a, **kw):
        if "verifying" in a:
            left.update((f.name, f.read_bytes()) for f in folder.iterdir())
    task = downloader.CopyTask(str(source), str(folder / "x.iso"), about={"display_name": "Mine"})
    task._report = killed
    assert _run(task)[0]
    (folder / "x.iso").unlink()
    for name, data in left.items():
        (folder / name).write_bytes(data)
    [partial] = downloader.find_partials(str(folder))
    assert partial.is_copy and partial.display_name == "Mine"
    assert partial.size_bytes == partial.total_bytes == 300_000
    assert downloader.discard_partial(partial) == "" and _left(folder) == []

    _interrupted(folder, _iso_bytes())
    assert not downloader.find_partials(str(folder))[0].is_copy


def test_a_source_that_cannot_be_read_is_named(tmp_path):
    ok, msg, _ = _run(downloader.CopyTask(str(tmp_path / "gone.iso"), str(tmp_path / "x.iso")))
    assert not ok and msg.startswith("Could not read gone.iso")
    here = tmp_path / "here.iso"
    here.write_bytes(_iso_bytes())
    ok, msg, _ = _run(downloader.CopyTask(str(here), str(here)))
    assert not ok and "already in this place" in msg
    assert here.read_bytes() == _iso_bytes()


def test_the_folder_may_be_made_by_another_download_at_the_same_moment(tmp_path, monkeypatch):
    folder = tmp_path / "drive" / "Managed_ISOs"
    folder.parent.mkdir()
    real, tried = os.mkdir, []

    def other_first(path, *a):
        tried.append(path)
        real(path, *a)
        raise FileExistsError(17, "File exists", path)
    monkeypatch.setattr(downloader.os, "mkdir", other_first)
    assert _run(_task(Mirror(_iso_bytes()), folder / "x.iso"))[0]
    assert str(folder) in tried

    monkeypatch.setattr(downloader.os, "mkdir", real)
    ok, msg, _ = _run(_task(Mirror(_iso_bytes()), tmp_path / "gone" / "Managed_ISOs" / "x.iso"))
    assert not ok and not (tmp_path / "gone").exists(), "it was put on whatever is there now"


def test_a_copy_writes_where_no_download_would_go_on(tmp_path):
    """Nor an older VEIM, for which any "<image>.part" is the start of one."""
    folder = tmp_path / "drive"
    folder.mkdir()
    dest, source = _interrupted(folder, _iso_bytes()), tmp_path / "mine.iso"
    source.write_bytes(_iso_bytes(300_000, seed=3))
    begun = (folder / "x.iso.part").read_bytes()
    seen = []

    class Killed(downloader.CopyTask):
        def _discard(self):
            pass

    task = Killed(str(source), str(dest))
    task._report = lambda *a, **kw: seen.append(_left(folder)) or (
        task.cancel() if "verifying" in a else None)
    assert not _run(task)[0]
    assert (folder / "x.iso.part").read_bytes() == begun
    assert _left(folder) == ["x.iso.copy.meta.part", "x.iso.copy.part", "x.iso.meta.part",
                             "x.iso.part"]
    # Once the image is there, neither is of any use.
    assert _run(downloader.CopyTask(str(source), str(dest)))[0]
    assert _left(folder) == ["x.iso"]


@pytest.mark.parametrize("archive", ["", "zip"])
def test_a_file_of_somebody_elses_is_not_replaced(tmp_path, archive):
    """One that turned up while the download ran. What has arrived is kept."""
    payload = _zipped(_iso_bytes()) if archive else _iso_bytes()
    dest = tmp_path / "drive" / "x.iso"
    dest.parent.mkdir()
    task = _task(Mirror(payload), dest, archive=archive)
    task.overwrites = False
    task._report = lambda *a, **kw: dest.write_bytes(b"theirs")
    ok, msg, _ = _run(task)
    assert not ok and "x.iso has turned up on the drive" in msg
    assert dest.read_bytes() == b"theirs"
    assert _left(dest.parent) == ["x.iso", "x.iso.meta.part", "x.iso.part"]


@pytest.mark.parametrize("checked, more, resumes_at", [
    (True, 5000, 21384), (True, 1500, 16384), (False, 5000, 16384)])
def test_what_an_older_version_added_is_used_where_a_checksum_will_tell(
        tmp_path, monkeypatch, checked, more, resumes_at):
    """It goes on with a file and leaves the record of it as it was. A little
    more than is recorded can be what a stick had not written out."""
    payload = _iso_bytes()
    dest = _interrupted(tmp_path, payload, sha256=_sha(payload) if checked else "")
    monkeypatch.setattr(downloader, "FLUSH_EVERY_BYTES", 1000)
    monkeypatch.setattr(downloader, "BLOCK_BYTES", 1000)
    with open(tmp_path / "x.iso.part", "ab") as f:
        f.write(payload[16384:16384 + more])
    assert downloader.find_partials(str(tmp_path))[0].size_bytes == resumes_at, \
        "a row promises no more than is built on"
    mirror = Mirror(payload)
    assert _run(_task(mirror, dest, sha256=_sha(payload) if checked else ""))[0]
    assert mirror.asked == [f"bytes={resumes_at}-"] and dest.read_bytes() == payload


@pytest.mark.parametrize("mirror, says", [
    (Mirror(_iso_bytes()), ""),
    (Mirror(b"", script=[404]), "no longer has this file"),
    (Mirror(b"<html>", headers={"Content-Type": "text/html"}), "web page instead of the ISO"),
    (Mirror(b"x", script=["drop:0"]), "mirror"),
    (Mirror(b"x", script=[(200, {})]), "sent nothing")])
def test_trying_a_mirror_out(tmp_path, mirror, says):
    said = _task(mirror, tmp_path / "x.iso").try_out()
    assert (says in said) if says else said == ""
    assert mirror.asked == [""] and _left(tmp_path) == []


# --------------------------------------------- damaged on its way over http


class DamagingMirror(Mirror):
    """Answers `bytes=a-b` too, and damages what it sends: `damage` says at
    which bytes, one list for each request."""

    def __init__(self, payload, damage=(), **kw):
        super().__init__(payload, **kw)
        self.damage = list(damage)

    def get(self, url, headers=None, **kw):
        wanted = (headers or {}).get("Range", "")
        self.asked.append(wanted)
        step = self.script.pop(0) if self.script else None
        if isinstance(step, Exception):
            raise step
        start, _, end = wanted[6:].partition("-") if wanted else ("0", "", "")
        start, end = int(start), int(end) + 1 if end else len(self.payload)
        body = bytearray(self.payload[start:end])
        for at in self.damage.pop(0) if self.damage else ():
            if start <= at < end:
                body[at - start] ^= 0x55
        out = {"Content-Length": str(len(body)), "ETag": self.etag}
        if wanted:
            out["Content-Range"] = f"bytes {start}-{end - 1}/{len(self.payload)}"
        drop = int(step[5:]) if isinstance(step, str) else None
        return self._response(url, 206 if wanted else 200, out, bytes(body), drop)


@pytest.fixture
def small_blocks(monkeypatch):
    monkeypatch.setattr(downloader, "REPAIR_BLOCK_BYTES", 4096)


def _over_http(mirror, dest, payload):
    return DownloadTask("http://mirror.example/x.iso", str(dest), session=mirror,
                        sha256=_sha(payload))


def test_a_file_damaged_on_its_way_over_http_is_repaired(tmp_path, small_blocks):
    payload, dest = _iso_bytes(), tmp_path / "x.iso"
    # The second pass is damaged as well: elsewhere, and once in the same block.
    mirror = DamagingMirror(payload, damage=[[100, 9000, 39_999], [9001, 20_000]])
    ok, msg, said = _run(_over_http(mirror, dest, payload))
    assert ok, msg
    assert dest.read_bytes() == payload
    assert mirror.asked[:2] == ["", ""]
    assert sorted(mirror.asked[2:]) == sorted(
        ["bytes=0-4095", "bytes=8192-12287", "bytes=8192-12287", "bytes=16384-20479",
         "bytes=36864-39999"]), "only what differed is fetched again"
    assert any(note == "Repairing the download" for note, _ in said)
    assert _left(tmp_path) == ["x.iso"]


def test_a_repair_goes_on_after_a_lost_connection(tmp_path, small_blocks, quick_retries):
    payload, dest = _iso_bytes(), tmp_path / "x.iso"
    mirror = DamagingMirror(payload, damage=[[30_000]], script=[None, "drop:16384"])
    ok, msg, _ = _run(_over_http(mirror, dest, payload))
    assert ok and dest.read_bytes() == payload, msg
    assert mirror.asked[2] == "bytes=16384-"


def test_a_wrong_checksum_is_still_refused_over_http(tmp_path, small_blocks):
    payload = _iso_bytes()
    mirror = DamagingMirror(payload)
    ok, msg, _ = _run(_over_http(mirror, tmp_path / "x.iso", b"another release"))
    assert not ok and "does not match the project's checksum" in msg
    assert len(mirror.asked) == 2 and _left(tmp_path) == []


def test_a_connection_that_damages_everything_is_named(tmp_path, small_blocks):
    payload = _iso_bytes()
    mirror = DamagingMirror(payload, damage=[[n] for n in range(50, 70)])
    ok, msg, _ = _run(_over_http(mirror, tmp_path / "x.iso", payload))
    assert not ok and "Try another network" in msg
    assert _left(tmp_path) == []


def test_another_file_is_not_put_together_block_by_block(tmp_path, small_blocks, monkeypatch):
    monkeypatch.setattr(downloader, "REPAIR_AT_MOST", 2)
    payload, other = _iso_bytes(), _iso_bytes(seed=9)
    mirror = DamagingMirror(other)
    task = _over_http(mirror, tmp_path / "x.iso", payload)
    real = mirror.get

    def get(url, headers=None, **kw):
        if len(mirror.asked) == 1:
            mirror.payload = payload[::-1]
        return real(url, headers=headers, **kw)
    mirror.get = get
    ok, _, _ = _run(task)
    assert not ok and len(mirror.asked) <= 5
    assert _left(tmp_path) == []


def test_over_https_a_wrong_checksum_costs_no_second_download(tmp_path):
    mirror = DamagingMirror(_iso_bytes())
    ok, _, _ = _run(_task(mirror, tmp_path / "x.iso", sha256="0" * 64))
    assert not ok and mirror.asked == [""]


def test_a_repair_can_be_paused(tmp_path, small_blocks):
    payload, dest = _iso_bytes(), tmp_path / "x.iso"
    mirror = DamagingMirror(payload, damage=[[100]])
    task = _over_http(mirror, dest, payload)
    real = mirror.get

    def get(url, headers=None, **kw):
        if len(mirror.asked) == 1:
            task.stop()
        return real(url, headers=headers, **kw)
    mirror.get = get
    assert not _run(task)[0]
    assert (tmp_path / "x.iso.part").exists()
    mirror.get = real
    ok, msg, _ = _run(_over_http(mirror, dest, payload))
    assert ok and dest.read_bytes() == payload, msg
    assert "bytes=0-4095" in mirror.asked, "repaired, not downloaded again"


# ------------------------------------------------ damaged on its way over https


class CuttingMirror(Mirror):
    """Ends each response over damaged data, after as many bytes as `cuts` says."""

    def __init__(self, payload, cuts):
        super().__init__(payload, script=[f"drop:{n}" for n in cuts])

    def _response(self, url, status, headers, body, drop):
        resp = super()._response(url, status, headers, body, drop)
        whole = resp.iter_content

        def pieces(*args, **kw):
            try:
                yield from whole(*args, **kw)
            except requests.exceptions.ConnectionError:
                raise requests.exceptions.SSLError("[SSL: RECORD_LAYER_FAILURE] record layer failure")
        resp.iter_content = pieces
        return resp


def test_damaged_data_does_not_hold_a_download_up(tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "SOME_PROGRESS_BYTES", 4096)
    monkeypatch.setattr(downloader, "RETRY_DELAYS_SECONDS", (60,) * 4)
    monkeypatch.setattr(downloader, "PROGRESS_INTERVAL_SECONDS", 0.0)
    payload, dest = _iso_bytes(), tmp_path / "x.iso"
    mirror = CuttingMirror(payload, [4096] * 8)
    ok, msg, said = _run(_task(mirror, dest, sha256=_sha(payload)), timeout=10)
    assert ok and dest.read_bytes() == payload, msg
    assert mirror.asked == [""] + [f"bytes={4096 * n}-" for n in range(1, 9)]
    assert {note for note, phase in said if not phase} == {""}, "nor is it mentioned"


def test_only_a_download_that_gets_nowhere_speaks_of_damage(tmp_path, quick_retries):
    mirror = CuttingMirror(_iso_bytes(), [0] * 9)
    ok, msg, said = _run(_task(mirror, tmp_path / "x.iso"))
    assert not ok and msg == downloader.DAMAGED
    assert len(mirror.asked) == 5, "and it is not tried for ever"
    assert any(note.startswith("Damaged data was received, retrying") for note, _ in said)


def test_a_mirror_that_cannot_resume_is_not_asked_for_ever(tmp_path, quick_retries, monkeypatch):
    monkeypatch.setattr(downloader, "SOME_PROGRESS_BYTES", 4096)
    mirror = CuttingMirror(_iso_bytes(), [8192] * 50)
    mirror.ranges = False
    assert not _run(_task(mirror, tmp_path / "x.iso"))[0]
    assert len(mirror.asked) < 10


# -- receiving while the drive is busy ----------------------------------------

def test_a_download_goes_on_receiving_while_the_drive_is_busy():
    taken = []

    def pieces():
        for i in range(8):
            taken.append(i)
            yield bytes([i]) * 1000
    ahead = downloader._read_ahead(pieces(), lambda: None)
    got = next(ahead)
    until = time.monotonic() + 5
    while len(taken) < 8 and time.monotonic() < until:
        time.sleep(0.01)
    assert len(taken) == 8, "it waited for the drive"
    assert got + b"".join(ahead) == b"".join(bytes([i]) * 1000 for i in range(8))


def test_only_so_much_is_held_in_memory(monkeypatch):
    monkeypatch.setattr(downloader, "READ_AHEAD_BYTES", 5000)
    monkeypatch.setattr(downloader, "BLOCK_BYTES", 1000)
    taken, closed = [], []

    def pieces():
        try:
            while True:
                taken.append(1)
                yield b"x" * 1000
        finally:
            closed.append(True)
    ahead = downloader._read_ahead(pieces(), lambda: None)
    next(ahead)
    time.sleep(0.2)
    assert len(taken) <= 7
    ahead.close()
    assert closed, "the connection has to be let go of"


def test_what_came_before_an_error_is_written_first():
    def pieces():
        yield b"good"
        raise OSError("cut")
    got = []
    with pytest.raises(OSError, match="cut"):
        for piece in downloader._read_ahead(pieces(), lambda: None):
            got.append(piece)
    assert got == [b"good"]


def test_the_drive_gets_nothing_before_its_turn_and_then_even_pieces(tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "BLOCK_BYTES", 1000)
    path, sizes = str(tmp_path / "x"), []

    class Raw:
        def __init__(self, f):
            self._f = f

        def write(self, data):
            sizes.append(len(data))
            return self._f.write(data)

        def __getattr__(self, name):
            return getattr(self._f, name)
    f = downloader._HeldBack(Raw(open(path, "wb", 0)))
    f.write(b"a" * 300)
    f.write(b"b" * 2000)
    assert f.tell() == 2300 and os.path.getsize(path) == 0
    f.flush()
    f.write(b"c" * 1000)
    f.flush()
    assert sizes == [1000, 1000, 300, 700, 300]
    f.write(b"d")
    f.close(write=False)
    assert open(path, "rb").read() == b"a" * 300 + b"b" * 2000 + b"c" * 1000
