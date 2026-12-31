"""Compressed images, unpacked while they are downloaded."""
import bz2
import gzip
import hashlib
import http.server
import io
import lzma
import os
import random
import struct
import threading
import zipfile

import pytest

from src.core import downloader, recipe_base, unpacking
from src.core.unpacking import Unpacker, UnpackingTask, image_size

MB = 1024 * 1024


@pytest.fixture(autouse=True)
def quick(tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp("user")
    monkeypatch.setattr(downloader.paths, "user_data_dir", lambda: str(folder))
    monkeypatch.setattr(downloader, "RETRY_DELAYS_SECONDS", (0.01, 0.01, 0.01, 0.01))
    monkeypatch.setattr(downloader, "PROGRESS_INTERVAL_SECONDS", 0.0)


def _disk(size=3 * MB):
    """A disk image: a partition table, noise, and a lot of nothing."""
    data = bytearray(random.Random(3).randbytes(size // 3)) + bytearray(size - size // 3)
    data[510:512] = b"\x55\xaa"
    data[512:520] = b"EFI PART"
    struct.pack_into("<Q", data, 512 + 32, size // 512 - 1)
    return bytes(data)


IMAGE = _disk()
PACK = {"gz": gzip.compress, "xz": lzma.compress, "bz2": bz2.compress}


def _zip(members, method=zipfile.ZIP_DEFLATED, streamed=False):
    out = io.BytesIO()
    if streamed:                        # sizes only after the data
        out.seekable = lambda: False
        out.tell = lambda: (_ for _ in ()).throw(OSError())
    with zipfile.ZipFile(out, "w", method) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return out.getvalue()


class Server:
    def __init__(self):
        self.body, self.ranges, self.tag = b"", True, '"one"'
        self.cuts, self.asked, self.on_get = [], [], None
        self.headers, self.drop_range = {}, 0       # ranges after the first to hang up on
        mine = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(mine.body)))
                self.end_headers()

            def do_GET(self):
                asked = self.headers.get("Range")
                mine.asked.append(asked)
                body, total = mine.body, len(mine.body)
                if asked and asked != "bytes=0-0" and mine.drop_range:
                    mine.drop_range -= 1
                    self.close_connection = True
                    return
                if asked and mine.ranges:
                    first, _, last = asked[6:].partition("-")
                    first, last = int(first), int(last or total - 1)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {first}-{last}/{total}")
                    body = body[first:last + 1]
                else:
                    self.send_response(200)
                self.send_header("ETag", mine.tag)
                for header in mine.headers.items():
                    self.send_header(*header)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if mine.cuts and len(body) > 100_000:
                    body = body[:mine.cuts.pop(0)]
                    self.close_connection = True
                    if mine.on_get:
                        mine.on_get()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.web.serve_forever, args=(0.01,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.web.server_port}/image"


@pytest.fixture
def server():
    made = Server()
    yield made
    made.web.shutdown()
    made.web.server_close()


def run(server, folder, archive, on_progress=None, name="disk-1.0.img", **kw):
    task = UnpackingTask(server.url, str(folder / "ISOs" / name), archive=archive, **kw)
    ended = []
    task.start_async(on_progress, lambda *outcome: ended.append(outcome))
    assert task.done.wait(30)
    return task, *ended[0]


def left(folder):
    return sorted(os.listdir(folder / "ISOs"))


@pytest.mark.parametrize("kind", ["gz", "xz", "bz2"])
def test_only_the_image_is_written(server, tmp_path, kind):
    server.body = PACK[kind](IMAGE)
    seen = []
    task, ok, said = run(server, tmp_path, kind, lambda t: seen.append(sorted(os.listdir(tmp_path / "ISOs"))),
                         sha256=hashlib.sha256(server.body).hexdigest())
    assert ok, said
    assert (tmp_path / "ISOs" / "disk-1.0.img").read_bytes() == IMAGE
    assert task.digest == hashlib.sha256(IMAGE).hexdigest()
    assert left(tmp_path) == ["disk-1.0.img"]
    assert not any(name.endswith(".unpacking") for names in seen for name in names)


@pytest.mark.parametrize("method,streamed", [
    (zipfile.ZIP_DEFLATED, False), (zipfile.ZIP_DEFLATED, True), (zipfile.ZIP_STORED, False)])
def test_the_image_in_a_zip(server, tmp_path, method, streamed):
    server.body = _zip({"readme.txt": b"x" * 5000, "disk.img": IMAGE, "after.txt": b"y"}, method, streamed)
    task, ok, said = run(server, tmp_path, "zip", sha256=hashlib.sha256(server.body).hexdigest())
    assert ok, said
    assert (tmp_path / "ISOs" / "disk-1.0.img").read_bytes() == IMAGE
    assert left(tmp_path) == ["disk-1.0.img"]


def test_a_sha1_is_checked_where_there_is_no_other(server, tmp_path):
    server.body = _zip({"disk.img": IMAGE})
    assert run(server, tmp_path, "zip", sha1=hashlib.sha1(server.body).hexdigest())[1]
    task, ok, said = run(server, tmp_path, "zip", sha1="0" * 40, name="other.img")
    assert not ok and "checksum" in said
    assert left(tmp_path) == ["disk-1.0.img"]


def test_one_of_several_in_a_zip_is_named(server, tmp_path):
    server.body = _zip({"boot.img": b"small", "live.bin": IMAGE})
    assert run(server, tmp_path, "zip", member=r"live\.bin")[1]
    assert (tmp_path / "ISOs" / "disk-1.0.img").read_bytes() == IMAGE
    server.body = _zip({"boot.img": b"small", "live.img": IMAGE})
    task, ok, said = run(server, tmp_path, "zip", name="other.img")
    assert not ok and "2 of them" in said


def test_without_ranges_the_named_one_is_taken_too(server, tmp_path):
    server.ranges = False
    server.body = _zip({"boot.img": b"small", "live.bin": IMAGE})
    task, ok, said = run(server, tmp_path, "zip", member=r"live\.bin")
    assert ok, said
    assert (tmp_path / "ISOs" / "disk-1.0.img").read_bytes() == IMAGE


def test_a_connection_lost_while_a_zip_is_looked_into_is_no_damage(server, tmp_path):
    server.body, server.drop_range = _zip({"disk.img": IMAGE}), 1
    task, ok, said = run(server, tmp_path, "zip")
    assert ok, said


@pytest.mark.parametrize("called", ["gzip", "x-gzip"])
def test_a_gz_that_is_called_encoded_is_still_the_file(server, tmp_path, called):
    server.body, server.headers = gzip.compress(IMAGE), {"Content-Encoding": called}
    server.cuts = [200_001]
    task, ok, said = run(server, tmp_path, "gz", sha256=hashlib.sha256(server.body).hexdigest())
    assert ok, said
    assert (tmp_path / "ISOs" / "disk-1.0.img").read_bytes() == IMAGE


@pytest.mark.parametrize("kind", ["gz", "xz", "bz2", "zip"])
def test_the_room_it_needs_is_the_images(server, tmp_path, kind):
    """An old ISO is deleted for it on the strength of this."""
    server.body = _zip({"disk.img": IMAGE}) if kind == "zip" else PACK[kind](IMAGE)
    assert UnpackingTask(server.url, str(tmp_path / "x.img"), archive=kind).size() == len(IMAGE)
    server.body = _zip({"readme": b"x"}) if kind == "zip" else PACK[kind](b"says nothing" * 9000)
    assert UnpackingTask(server.url, str(tmp_path / "x.img"), archive=kind).size() == 0


def test_a_server_that_sends_no_ranges_has_its_zip_stored_first(server, tmp_path):
    server.ranges = False
    server.body = _zip({"disk.img": IMAGE})
    task, ok, said = run(server, tmp_path, "zip")
    assert ok, said
    assert (tmp_path / "ISOs" / "disk-1.0.img").read_bytes() == IMAGE
    assert left(tmp_path) == ["disk-1.0.img"]


@pytest.mark.parametrize("ranges", [True, False])
@pytest.mark.parametrize("kind", ["gz", "xz", "bz2"])
def test_a_dropped_connection_is_gone_on_with(server, tmp_path, kind, ranges):
    server.body, server.ranges = PACK[kind](IMAGE), ranges
    # Without ranges all of it comes again, and has to get further.
    server.cuts = [200_001, 350_003]
    task, ok, said = run(server, tmp_path, kind, sha256=hashlib.sha256(server.body).hexdigest())
    assert ok, said
    assert (tmp_path / "ISOs" / "disk-1.0.img").read_bytes() == IMAGE
    assert len(server.asked) == 3
    assert server.asked[1] == "bytes=200001-"


def test_another_file_is_not_gone_on_with(server, tmp_path):
    server.body, server.cuts = gzip.compress(IMAGE), [200_001]
    server.on_get = lambda: setattr(server, "tag", '"two"')
    task, ok, said = run(server, tmp_path, "gz")
    assert not ok and "changed" in said
    assert left(tmp_path) == []


@pytest.mark.parametrize("damage", ["bit", "end", "page", "sum"])
@pytest.mark.parametrize("kind", ["gz", "xz", "bz2", "zip"])
def test_what_is_damaged_leaves_nothing(server, tmp_path, kind, damage):
    whole = _zip({"disk.img": IMAGE}) if kind == "zip" else PACK[kind](IMAGE)
    body = bytearray(whole)
    if damage == "bit":
        body[len(body) // 2] ^= 0x10
    elif damage == "end":
        body = body[:-20_000]
    elif damage == "page":
        body = b"<html>not today</html>" * 9000
    server.body = bytes(body)
    task, ok, said = run(server, tmp_path, kind, sha256="0" * 64 if damage == "sum" else "")
    assert not ok and "discarded" in said
    assert left(tmp_path) == []


def test_stopping_keeps_nothing_and_is_not_offered_as_a_pause(server, tmp_path):
    server.body = gzip.compress(IMAGE)
    task, ok, _ = run(server, tmp_path, "gz", lambda t: t.downloaded_bytes and t.stop())
    assert not ok and not task.can_pause
    assert left(tmp_path) == []


def test_an_image_that_does_not_fit_is_refused_as_soon_as_its_size_is_known(server, tmp_path, monkeypatch):
    server.body = gzip.compress(IMAGE)
    monkeypatch.setattr(downloader.shutil, "disk_usage", lambda path: (10 * MB, 8 * MB, 2 * MB))
    task, ok, said = run(server, tmp_path, "gz")
    assert not ok and "Not enough space" in said
    assert left(tmp_path) == []


def test_the_size_an_image_states():
    assert image_size(IMAGE[:MB]) == len(IMAGE)
    iso = bytearray(40000)
    iso[32769:32774] = b"CD001"
    struct.pack_into("<I", iso, 32768 + 80, 5000)
    assert image_size(bytes(iso)) == 5000 * 2048
    disk = bytearray(1024)
    disk[510:512] = b"\x55\xaa"
    for i, (start, count) in enumerate([(2048, 1000), (4096, 9000)]):
        disk[446 + 16 * i + 4] = 0x0C
        struct.pack_into("<II", disk, 446 + 16 * i + 8, start, count)
    assert image_size(bytes(disk)) == (4096 + 9000) * 512
    assert image_size(b"") == image_size(b"nothing" * 9000) == 0


@pytest.mark.parametrize("kind", ["gz", "xz", "bz2"])
@pytest.mark.parametrize("size", [1, 7, 4096, 10 ** 7])
def test_however_it_is_cut_up(kind, size):
    """Also two compressed files in a row, and gigabytes of zeros in a few bytes."""
    parts = [os.urandom(3000), bytes(5 * MB) if size > 7 else bytes(9000), b"end"]
    packed = b"".join(PACK[kind](p) for p in parts)
    unpacker, out, largest = Unpacker(kind), hashlib.sha256(), 0
    for at in range(0, len(packed), size):
        for block in unpacker.feed(packed[at:at + size]):
            out.update(block)
            largest = max(largest, len(block))
    assert unpacker.finished
    assert out.digest() == hashlib.sha256(b"".join(parts)).digest()
    assert largest <= downloader.BLOCK_BYTES


def test_definitions_can_ask_for_it():
    assert recipe_base.can("unpack") and recipe_base.can("resolve")
    assert unpacking.FORMATS == ("zip", "gz", "xz", "bz2")
