"""Images that come by BitTorrent, from a seeder and a tracker on this computer."""
import hashlib
import http.server
import os
import random
import socket
import struct
import threading
import time
from urllib.parse import parse_qs, urlparse

import pytest

from src.core import bt_library, downloader, recipe_base, torrent
from src.core.downloader import find_partials
from src.core.torrent import TorrentTask
from src.core.windows_image import work_folder

lt = pytest.importorskip("libtorrent")

SIZE = 12 * 1024 * 1024
PIECE = 256 * 1024
NAME = "distro-1.0-live-amd64.iso"


@pytest.fixture(autouse=True)
def user_folder(tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp("user")
    monkeypatch.setattr(downloader.paths, "user_data_dir", lambda: str(folder))
    monkeypatch.setattr(torrent, "STEP_SECONDS", 0.02)
    monkeypatch.setattr(downloader, "PROGRESS_INTERVAL_SECONDS", 0.0)


@pytest.fixture(scope="module")
def image():
    data = bytearray(random.Random(7).randbytes(SIZE))
    data[32769:32774] = b"CD001"
    return bytes(data)


class Swarm:
    """A seeder, and a web server that is the tracker and has the .torrent."""

    def __init__(self, folder, files):
        self.asked, self.peers_known, self.body = [], True, None
        storage = lt.file_storage()
        for name, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(folder, name)), exist_ok=True)
            with open(os.path.join(folder, name), "wb") as f:
                f.write(data)
            storage.add_file(name, len(data))
        swarm = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlparse(self.path)
                if url.path == "/announce":
                    asked = parse_qs(url.query, encoding="latin-1")
                    # The seeder has read of the tracker as well, and announces
                    # itself after some seconds - with the port it listens on.
                    if asked["port"] == ["6881"]:
                        swarm.asked.append(asked)
                    peers = (socket.inet_aton("127.0.0.1")
                             + struct.pack(">H", swarm.session.listen_port()))
                    body = lt.bencode({b"interval": 1800, b"complete": 1,
                                       b"peers": peers if swarm.peers_known else b""})
                else:
                    body = swarm.torrent if swarm.body is None else swarm.body
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.web.server_port}"
        threading.Thread(target=self.web.serve_forever, args=(0.01,), daemon=True).start()
        maker = lt.create_torrent(storage, PIECE)
        maker.add_tracker("udp://127.0.0.1:9")      # passed over
        maker.add_tracker(self.base + "/announce")
        lt.set_piece_hashes(maker, str(folder))
        self.torrent = lt.bencode(maker.generate())
        self.session = lt.session({
            "listen_interfaces": "127.0.0.1:0", "enable_dht": False, "enable_lsd": False,
            "enable_upnp": False, "enable_natpmp": False,
            "allow_multiple_connections_per_ip": True})
        params = lt.add_torrent_params()
        params.ti = lt.torrent_info(lt.bdecode(self.torrent))
        params.save_path = str(folder)
        params.trackers = []
        self.handle = self.session.add_torrent(params)
        wait_for(lambda: self.handle.status().is_seeding)

    @property
    def url(self):
        return self.base + "/image.torrent"

    def close(self):
        self.web.shutdown()
        self.web.server_close()
        self.session.remove_torrent(self.handle)


def wait_for(true, seconds=15):
    deadline = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < deadline, "waited in vain"
        time.sleep(0.01)


@pytest.fixture(scope="module")
def shared_swarm(tmp_path_factory, image):
    made = Swarm(str(tmp_path_factory.mktemp("seed")), {NAME: image})
    yield made
    made.close()


@pytest.fixture
def swarm(shared_swarm):
    yield shared_swarm
    # The last one's farewell is not to be heard by the next.
    for thread in threading.enumerate():
        if "_say_goodbye" in thread.name:
            thread.join(5)
    shared_swarm.asked, shared_swarm.peers_known, shared_swarm.body = [], True, None
    shared_swarm.handle.set_upload_limit(0)


def task_for(swarm, folder, image=None, **kw):
    kw.setdefault("sha256", hashlib.sha256(image).hexdigest() if image else "")
    kw.setdefault("about", {"key": "distro", "flavor_id": "live", "version": "1.0",
                            "display_name": "Distro Live"})
    return TorrentTask(swarm.url, os.path.join(str(folder), "ISOs", NAME), **kw)


def run(task, on_progress=None):
    ended = []
    task.start_async(on_progress, lambda *outcome: ended.append(outcome))
    assert task.done.wait(30)
    return ended[0]


def test_it_arrives_checked_and_under_its_own_name(swarm, tmp_path, image):
    task, seen = task_for(swarm, tmp_path, image), []
    assert run(task, lambda t: seen.append((t.downloaded_bytes, t.phase))) == (True, "Success")
    folder = tmp_path / "ISOs"
    assert (folder / NAME).read_bytes() == image
    assert os.listdir(folder) == [NAME]
    assert task.digest == hashlib.sha256(image).hexdigest()
    assert task.total_bytes == task.downloaded_bytes == SIZE
    assert "verifying" in {phase for _, phase in seen}


def test_without_a_published_checksum_the_pieces_vouch_for_it(swarm, tmp_path, image):
    task = task_for(swarm, tmp_path)
    assert run(task)[0]
    assert task.digest == hashlib.sha256(image).hexdigest()


def test_an_image_that_is_not_the_published_one_is_refused(swarm, tmp_path):
    ok, said = run(task_for(swarm, tmp_path, sha256="0" * 64))
    assert not ok and "checksum" in said
    assert os.listdir(tmp_path / "ISOs") == []


def test_a_paused_one_goes_on_where_it_stopped(swarm, tmp_path, image):
    swarm.handle.set_upload_limit(8 * 1024 * 1024)
    first = task_for(swarm, tmp_path, image)
    ok, said = run(first, lambda t: t.downloaded_bytes > SIZE // 4 and t.stop())
    assert (ok, said) == (False, "Paused")
    partial, = find_partials(str(tmp_path / "ISOs"))
    assert SIZE // 4 <= partial.size_bytes < SIZE
    assert (partial.key, partial.version, partial.total_bytes) == ("distro", "1.0", SIZE)

    swarm.handle.set_upload_limit(0)
    second, starts = task_for(swarm, tmp_path, image), []
    assert run(second, lambda t: starts.append(t._started_at))[0]
    assert max(starts) >= SIZE // 4
    assert (tmp_path / "ISOs" / NAME).read_bytes() == image


def test_damage_in_what_was_kept_is_repaired(swarm, tmp_path, image):
    (tmp_path / "ISOs").mkdir()
    broken = bytearray(image[:SIZE // 2])
    broken[PIECE + 5] ^= 1
    (tmp_path / "ISOs" / (NAME + ".part")).write_bytes(broken)
    assert run(task_for(swarm, tmp_path, image))[0]
    assert (tmp_path / "ISOs" / NAME).read_bytes() == image


def test_cancelling_leaves_nothing(swarm, tmp_path, image):
    swarm.handle.set_upload_limit(4 * 1024 * 1024)
    task = task_for(swarm, tmp_path, image)
    ok, _ = run(task, lambda t: t.downloaded_bytes > PIECE and t.cancel())
    assert not ok and task.is_cancelled
    assert os.listdir(tmp_path / "ISOs") == []


def test_nobody_there_is_said_and_what_arrived_is_kept(swarm, tmp_path, image, monkeypatch):
    monkeypatch.setattr(torrent, "PATIENCE_SECONDS", 0.3)
    swarm.peers_known = False
    (tmp_path / "ISOs").mkdir()
    (tmp_path / "ISOs" / (NAME + ".part")).write_bytes(image[:PIECE * 4])
    ok, said = run(task_for(swarm, tmp_path, image))
    assert not ok and "Nobody" in said
    assert (tmp_path / "ISOs" / (NAME + ".part")).stat().st_size == PIECE * 4


def test_trying_it_out_asks_only_whether_somebody_has_it(swarm, tmp_path, image):
    task = task_for(swarm, tmp_path, image)
    assert task.try_out() == "" and task.size() == SIZE
    swarm.peers_known = False
    assert "Nobody" in task.try_out()
    assert not (tmp_path / "ISOs").exists()


def test_the_tracker_hears_of_the_start_and_the_end(swarm, tmp_path, image):
    assert run(task_for(swarm, tmp_path, image))[0]
    deadline = time.monotonic() + 15
    while len(swarm.asked) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [a["event"] for a in swarm.asked] == [["started"], ["stopped"]]
    raw = swarm.asked[0]["info_hash"][0].encode("latin-1")
    assert raw == lt.torrent_info(lt.bdecode(swarm.torrent)).info_hash().to_bytes()


def test_the_drive_gets_it_in_order(swarm, tmp_path, image, monkeypatch):
    """Written ahead, exFAT would fill the gap with zeros first, for seconds."""
    writes, real = [], downloader._open

    class Watched:
        def __init__(self, f):
            self._f = f

        def write(self, data):
            writes.append((self._f.tell(), len(data)))
            return self._f.write(data)

        def __getattr__(self, name):
            return getattr(self._f, name)

    def opened(path, mode, buffering=-1):
        f = real(path, mode, buffering)
        return Watched(f) if path.endswith(".part") and mode == "wb" else f
    monkeypatch.setattr(downloader, "_open", opened)
    assert run(task_for(swarm, tmp_path, image))[0]
    assert (tmp_path / "ISOs" / NAME).read_bytes() == image
    at = 0
    for start, length in writes:
        assert start == at
        at += length
    assert at == SIZE


def test_a_piece_whose_file_is_not_there_yet_is_waited_for(swarm, tmp_path, image, monkeypatch):
    late, real = [], torrent._Staging.read

    def read(self, at, size):
        if len(late) < 5:
            late.append(at)
            path, self.path = self.path, self.path + ".not-yet"
            try:
                assert real(self, at, size) == b""
            finally:
                self.path = path
            return b""
        return real(self, at, size)
    monkeypatch.setattr(torrent._Staging, "read", read)
    ok, said = run(task_for(swarm, tmp_path, image))
    assert ok, said
    assert late == [0] * 5 and (tmp_path / "ISOs" / NAME).read_bytes() == image


def test_nothing_of_it_stays_on_this_computer(swarm, tmp_path, image):
    root = work_folder()
    assert run(task_for(swarm, tmp_path, image))[0]
    assert os.listdir(root) == []
    swarm.handle.set_upload_limit(4 * 1024 * 1024)
    task = task_for(swarm, tmp_path / "again", image)
    assert not run(task, lambda t: t.downloaded_bytes > PIECE and t.stop())[0]
    assert os.listdir(root) == []


def test_with_little_room_here_what_is_written_is_given_back(swarm, tmp_path, image, monkeypatch):
    monkeypatch.setattr(torrent, "FORGET_BYTES", 65536)
    monkeypatch.setattr(torrent, "AHEAD_BYTES", 8 * PIECE)
    monkeypatch.setattr(torrent, "SPARE_BYTES", 0)
    monkeypatch.setattr(torrent.shutil, "disk_usage", lambda folder: (SIZE, 0, SIZE - PIECE))
    given_back, real = [], torrent._forget

    def forget(f, start, end):
        worked = real(f, start, end)
        f.seek(start)
        given_back.append((end - start, worked, set(f.read(end - start)) == {0}))
        return worked
    monkeypatch.setattr(torrent, "_forget", forget)
    monkeypatch.setattr(downloader.DownloadTask, "_check_space", lambda *a, **kw: None)
    ok, said = run(task_for(swarm, tmp_path, image))
    if not ok and "as much room" in said:
        pytest.skip("this file system cannot give a part of a file back")
    assert ok, said
    assert (tmp_path / "ISOs" / NAME).read_bytes() == image
    assert given_back and all(worked for _, worked, _ in given_back)
    # A block that two have sent can be written again after that.
    assert sum(size for size, _, empty in given_back if not empty) < SIZE / 4


def test_too_little_room_here_is_said_at_once(swarm, tmp_path, image, monkeypatch):
    monkeypatch.setattr(torrent.shutil, "disk_usage", lambda folder: (SIZE, 0, 1000))
    monkeypatch.setattr(downloader.DownloadTask, "_check_space", lambda *a, **kw: None)
    ok, said = run(task_for(swarm, tmp_path, image))
    assert not ok and "on this computer" in said


def test_the_window_moves_when_checks_come_after_the_bytes(swarm, tmp_path, image, monkeypatch):
    """With no byte more to count until it does, it would stand still for good."""
    monkeypatch.setattr(torrent, "AHEAD_BYTES", 8 * PIECE)
    monkeypatch.setattr(torrent, "STEP_SECONDS", 0.2)
    assert run(task_for(swarm, tmp_path, image))[0]
    assert (tmp_path / "ISOs" / NAME).read_bytes() == image


def test_a_bad_last_piece_is_no_success(tmp_path, image, monkeypatch):
    """Its bytes have arrived, but it has not been checked."""
    monkeypatch.setattr(torrent, "STEP_SECONDS", 0.001)
    monkeypatch.setattr(torrent, "PATIENCE_SECONDS", 1)
    bad = Swarm(str(tmp_path / "seed"), {NAME: image})
    try:
        with open(tmp_path / "seed" / NAME, "r+b") as f:
            f.seek(-100, os.SEEK_END)
            f.write(b"\0" * 100)
        ok, _said = run(task_for(bad, tmp_path))
    finally:
        bad.close()
    assert not ok
    assert not (tmp_path / "ISOs" / NAME).exists()


def test_no_port_is_opened(swarm, tmp_path, image, monkeypatch):
    listening, real = [], TorrentTask._open_session

    def watched(self, *what):
        session, handle = real(self, *what)
        listening.append(session.is_listening())
        return session, handle
    monkeypatch.setattr(TorrentTask, "_open_session", watched)
    assert run(task_for(swarm, tmp_path, image))[0]
    assert listening == [False]


@pytest.mark.parametrize("body", [b"<html>", b"i1e", b"d4:infod4:name1:xee"])
def test_what_is_no_torrent_is_refused(swarm, tmp_path, body):
    swarm.body = body
    ok, said = run(task_for(swarm, tmp_path))
    assert not ok and "torrent" in said


def test_a_torrent_of_several_files_is_refused(tmp_path, image):
    several = Swarm(str(tmp_path / "seed"), {"set/a.iso": image[:PIECE], "set/b.txt": b"x" * 99})
    try:
        ok, said = run(task_for(several, tmp_path))
    finally:
        several.close()
    assert not ok and "more than one file" in said


def test_addresses_in_the_local_network_are_not_taken_from_a_tracker():
    assert torrent._is_reachable(("8.8.8.8", 51413), from_here=False)
    for peer in (("127.0.0.1", 80), ("192.168.1.1", 80), ("10.0.0.1", 80), ("8.8.8.8", 0),
                 ("nonsense", 1), ("::1", 80), ("fe80::1", 80)):
        assert not torrent._is_reachable(peer, from_here=False), peer


def test_a_veim_without_the_library_offers_none_and_says_why(swarm, tmp_path, monkeypatch):
    assert recipe_base.can("torrent") and not recipe_base.can("teleport")
    monkeypatch.setattr(bt_library, "_lt", None)
    monkeypatch.setattr(bt_library, "_failed", True)
    assert not recipe_base.can("torrent")
    ok, said = run(task_for(swarm, tmp_path))
    assert not ok and "BitTorrent" in said
