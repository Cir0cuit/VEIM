"""Downloads by BitTorrent, for images a project publishes in no other way.

libtorrent talks to the peers and checks every piece. What it writes is the
same `<image>.part` with the same record beside it, and what follows - the
flush, the published checksum, the rename - is DownloadTask's.

Nothing here opens a port: a firewall asks its user about a program that does,
and an image arrives without. libtorrent announces itself only for a port it
listens on, so the trackers are asked here, and it is told who to connect to.
It exchanges further addresses with those.

Pieces are fetched more or less in order. exFAT, which Ventoy's partition has,
knows no holes in a file: a write far past its end makes the drive fill
everything before it first. libtorrent's own sequential mode is not enough. It
takes pieces from anywhere when a peer offers them, so those too far ahead are
kept from it.
"""
import ctypes
import hashlib
import ipaddress
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
from typing import Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple
from urllib.parse import quote, urlparse

import requests

from src.core import downloader
from src.core.bt_library import library
from src.core.downloader import (
    ABOUT_FIELDS, PROGRESS_INTERVAL_SECONDS, REPLACES, DownloadError, DownloadTask, TIMEOUTS,
    describe_failure, read_meta)
from src.core.logger import log
from src.core.windows_image import STAGING_PREFIX, work_folder

# A .torrent for a 20 GB image is about 2 MB.
MAX_TORRENT_BYTES = 16 * 1024 * 1024
# What others may have while the download runs. Ends with it.
UPLOAD_BYTES_PER_SECOND = 256 * 1024
MAX_CONNECTIONS = 120
PEERS_WANTED = 200
# How often a tracker is asked again, unless it wants more time than that.
ANNOUNCE_SECONDS = 300
ANNOUNCE_AT_LEAST_SECONDS = 60
# How long nothing may arrive before the download is given up. What is there
# is kept.
PATIENCE_SECONDS = 180
STEP_SECONDS = 0.05
# How far ahead of the first missing byte may be fetched. Enough for a peer
# that never delivers to be noticed before the others run out of work.
AHEAD_BYTES = 512 * 1024 * 1024
PIECES_AT_ONCE = 64
# Left free on this computer's disk beyond what the download takes there.
SPARE_BYTES = 1024 * 1024 * 1024
FORGET_BYTES = 16 * 1024 * 1024


def _is_piece(torrent, piece: int, data: bytes) -> bool:
    return hashlib.sha1(data).digest() == torrent.hash_for_piece(piece)


def _on_this_computer(reason: str) -> DownloadError:
    return DownloadError(f"Could not keep the download on this computer: {reason}")


class _Asking:
    """A question to the trackers, on a thread that nobody has to wait for."""

    def __init__(self, ask: Callable[[], float]):
        self.answer: Optional[float] = None         # when to ask again
        threading.Thread(target=lambda: setattr(self, "answer", ask()), name="torrent-peers",
                         daemon=True).start()


class Answer(NamedTuple):
    """What a tracker said."""
    peers: List[Tuple[str, int]]
    seeds: int
    again_after: float


def _addresses(packed: bytes, width: int, family: int) -> List[Tuple[str, int]]:
    step = width + 2
    return [(socket.inet_ntop(family, packed[i:i + width]),
             struct.unpack(">H", packed[i + width:i + step])[0])
            for i in range(0, len(packed) - step + 1, step)]


def _peers_in(reply: dict) -> List[Tuple[str, int]]:
    peers = reply.get(b"peers") or b""
    if isinstance(peers, bytes):
        found = _addresses(peers, 4, socket.AF_INET)
    else:
        found = [(p[b"ip"].decode("ascii", "replace"), p[b"port"]) for p in peers
                 if isinstance(p, dict) and b"ip" in p and b"port" in p]
    return found + _addresses(reply.get(b"peers6") or b"", 16, socket.AF_INET6)


def _trackers_in(parsed: dict) -> List[str]:
    """Those asked over HTTP, in the order the torrent gives them."""
    tiers = parsed.get(b"announce-list") or [[parsed.get(b"announce", b"")]]
    urls = [url.decode("utf-8", "replace") for tier in tiers if isinstance(tier, list)
            for url in tier if isinstance(url, bytes)]
    return [url for url in dict.fromkeys(urls) if urlparse(url).scheme in ("http", "https")]


def _is_reachable(peer: Tuple[str, int], from_here: bool) -> bool:
    """Whether to connect there: not to this computer or its network because
    a tracker out there says so."""
    try:
        return peer[1] > 0 and (ipaddress.ip_address(peer[0]).is_global or from_here)
    except ValueError:
        return False


class _Window:
    """The pieces libtorrent may fetch now: so many from the first one on that
    is not on the drive yet. More would only fill up this computer."""

    def __init__(self, handle, torrent, first: int):
        self._handle, self._pieces = handle, torrent.num_pieces()
        self._length = max(AHEAD_BYTES // torrent.piece_length(), 8)
        self._first, self._end = first, -1

    def move(self, at: int) -> None:
        end = min(at + self._length, self._pieces)
        # Not for every piece: each time all of them are gone through.
        if self._end < end and (end - self._end >= self._length // 16 or end == self._pieces):
            self._end = end
            self._handle.prioritize_pieces(
                [0] * self._first + [4] * (end - self._first) + [0] * (self._pieces - end))


def _forget(f, start: int, end: int) -> bool:
    """Give back the room a part of a file takes, without making it shorter.
    False where the system or the disk cannot do that."""
    try:
        if os.name == "nt":
            import msvcrt
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle, got = ctypes.c_void_p(msvcrt.get_osfhandle(f.fileno())), ctypes.c_ulong()
            part = struct.pack("<qq", start, end)
            return bool(
                kernel32.DeviceIoControl(handle, 0x900C4, None, 0, None, 0, ctypes.byref(got), None)
                and kernel32.DeviceIoControl(handle, 0x980C8, part, len(part), None, 0,
                                             ctypes.byref(got), None))
        if sys.platform == "darwin":
            import fcntl
            fcntl.fcntl(f.fileno(), 99, struct.pack("=IIqq", 0, 0, start, end - start))
            return True
        libc = ctypes.CDLL(None, use_errno=True)
        libc.fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int64, ctypes.c_int64]
        return libc.fallocate(f.fileno(), 3, start, end - start) == 0
    except (OSError, AttributeError):
        return False


class _Staging:
    """The folder on this computer in which the pieces arrive, in whatever order
    they come. The drive gets them one after the other: written out of order,
    exFAT fills every gap with zeros first, and a stick is a tenth as fast, and
    answers nobody for seconds."""

    _lock = threading.Lock()
    _taken: Dict["_Staging", int] = {}

    def __init__(self, needed: int):
        """`needed` is all that is still to come."""
        root = work_folder()
        os.makedirs(root, exist_ok=True)
        with self._lock:
            free = shutil.disk_usage(root)[2] - sum(self._taken.values())
            # With room for all of it, all of it can be passed on to others.
            self.keeps_all = free > needed + SPARE_BYTES
            if not self.keeps_all and free < 2 * AHEAD_BYTES + SPARE_BYTES:
                raise downloader.InsufficientSpaceError(
                    f"This download needs {downloader._gb(2 * AHEAD_BYTES + SPARE_BYTES)} on this "
                    f"computer while it runs, and {os.path.splitdrive(root)[0] or 'its disk'} has "
                    f"{downloader._gb(max(free, 0))} free.")
            self._taken[self] = needed if self.keeps_all else 2 * AHEAD_BYTES
        self.folder = tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=root)
        self.path = os.path.join(self.folder, "image")
        self._file, self._given_back = None, 0

    def read(self, at: int, size: int) -> bytes:
        """What is there of it by now: a piece is known to be right before it,
        or even its file, is on the disk."""
        if self._file is None:
            try:
                self._file = open(self.path, "r+b", 0)
            except FileNotFoundError:
                return b""
        self._file.seek(at)
        return self._file.read(size)

    def done_with(self, until: int) -> None:
        """Everything before `until` is on its way to the drive."""
        until -= until % FORGET_BYTES
        if self.keeps_all or until <= self._given_back:
            return
        if not _forget(self._file, self._given_back, until):
            raise DownloadError("This download needs as much room on this computer as the image "
                                "is large, for as long as it runs.")
        self._given_back = until

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
        shutil.rmtree(self.folder, ignore_errors=True)
        with self._lock:
            self._taken.pop(self, None)


class TorrentTask(DownloadTask):
    """As DownloadTask, with the address of a .torrent file as `url`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._torrent = None            # its metadata, once fetched
        self._trackers: List[str] = []
        self._peer_id = b"-LT2000-" + os.urandom(12)

    # ------------------------------------------------- the .torrent file

    def _metadata(self):
        """The parsed .torrent. Raises for one that is not a single image."""
        if self._torrent is not None:
            return self._torrent
        lt = library()
        if lt is None:
            raise DownloadError("This ISO is shared by BitTorrent only, and this copy of VEIM "
                                "came without support for that.")
        resp = self.session.get(self.url, headers=downloader._headers_for(self.url),
                                timeout=TIMEOUTS, stream=True)
        try:
            resp.raise_for_status()
            self._refuse_web_page(resp)
            data = b""
            for block in resp.iter_content(64 * 1024):
                self._check_halted()
                data += block
                if len(data) > MAX_TORRENT_BYTES:
                    raise DownloadError("The torrent file is far too large to be one.")
        finally:
            resp.close()
        try:
            parsed = lt.bdecode(data)
            torrent = lt.torrent_info(parsed)
        except Exception as e:
            log.warning(f"{self.url} cannot be read: {e}")
            raise DownloadError("The torrent file of this ISO is damaged. "
                                "Try again later.") from e
        if torrent.num_files() != 1:
            raise DownloadError("This torrent holds more than one file, which VEIM cannot "
                                "put on the drive.")
        self._torrent, self._trackers = torrent, _trackers_in(parsed)
        return torrent

    def size(self) -> int:
        try:
            return self._metadata().total_size()
        except (requests.exceptions.RequestException, DownloadError) as e:
            log.warning(f"Could not learn the size of {self.url}: {e}")
            return 0

    def try_out(self) -> str:
        try:
            torrent = self._metadata()
            if self._ask_trackers(torrent, "", 0).peers:
                return ""
            return "Nobody is sharing this ISO right now. Try again later."
        except (requests.exceptions.RequestException, DownloadError) as e:
            return describe_failure(e, self.url)

    # ------------------------------------------------------ the trackers

    def _ask_trackers(self, torrent, event: str, done: int) -> Answer:
        """The first answer from any of its trackers. Raises when all fail."""
        error: Optional[Exception] = None
        for url in self._trackers:
            self._check_halted_unless(event)
            try:
                return self._announce(url, torrent, event, done)
            except (requests.exceptions.RequestException, DownloadError) as e:
                log.info(f"Tracker {url} did not answer: {e}")
                error = error or e
        raise error or DownloadError("This torrent names no tracker VEIM can ask.")

    def _check_halted_unless(self, event: str) -> None:
        if event != "stopped":          # which is said because it was halted
            self._check_halted()

    def _announce(self, url: str, torrent, event: str, done: int) -> Answer:
        # By hand: requests would encode the hash, which is no text.
        query = "&".join(f"{name}={value}" for name, value in {
            "info_hash": quote(torrent.info_hash().to_bytes(), safe=""),
            "peer_id": quote(self._peer_id, safe=""),
            # No port is open. Trackers refuse 0; whoever tries this is refused.
            "port": 6881, "uploaded": 0, "downloaded": 0,
            "left": max(torrent.total_size() - done, 0), "compact": 1,
            "numwant": 0 if event == "stopped" else PEERS_WANTED,
            **({"event": event} if event else {}),
        }.items())
        resp = self.session.get(url + ("&" if "?" in url else "?") + query,
                                headers=downloader._headers_for(url),
                                timeout=5 if event == "stopped" else TIMEOUTS)
        resp.raise_for_status()
        try:
            reply = library().bdecode(resp.content)
        except Exception as e:
            raise DownloadError("The tracker gave no usable answer.") from e
        if not isinstance(reply, dict):
            raise DownloadError("The tracker gave no usable answer.")
        if b"failure reason" in reply:
            said = reply[b"failure reason"].decode("utf-8", "replace")[:100]
            raise DownloadError(f"The tracker refused: {said}")

        def number(name: bytes) -> int:
            value = reply.get(name)
            return value if isinstance(value, int) and value > 0 else 0
        wait = max(number(b"min interval") or min(number(b"interval") or ANNOUNCE_SECONDS,
                                                  ANNOUNCE_SECONDS), ANNOUNCE_AT_LEAST_SECONDS)
        try:
            here = ipaddress.ip_address(urlparse(url).hostname or "").is_loopback
        except ValueError:
            here = False
        peers = [p for p in _peers_in(reply) if _is_reachable(p, from_here=here)]
        return Answer(peers, number(b"complete"), wait)

    # ------------------------------------------------------ the transfer

    def _receive(self) -> None:
        self._report("Reading the torrent file…")
        try:
            torrent = self._metadata()
        except requests.exceptions.RequestException as e:
            self._check_halted()
            raise DownloadError(describe_failure(e, self.url)) from e
        self.total_bytes = total = torrent.total_size()
        kept = self._keep_what_is_good(torrent)
        self._resumed = bool(kept)
        self.downloaded_bytes = kept
        self._check_space(total, kept, on_drive=self._size_on_drive())
        self._meta = {
            "url": self.url, "final_url": self.url, "sha256": self.sha256,
            "etag": "", "last_modified": "", "total": total,
            **{k: str(self.about.get(k) or "") for k in ABOUT_FIELDS},
            REPLACES: self.about.get(REPLACES),
        }
        if kept < total:
            self._store(downloader._read_ahead(self._in_order(torrent, kept), self._check_halted),
                        kept)
        size = self._size_on_drive()
        if size != total:
            self._discard()
            raise DownloadError("The file on the drive has not the size it should have, so it "
                                "was discarded. The drive may be damaged.")
        self.downloaded_bytes = total

    def _keep_what_is_good(self, torrent) -> int:
        """How much of a .part this download can go on with: up to the first
        piece that is not what it should be."""
        size, total = self._size_on_drive(), torrent.total_size()
        if not size:
            return 0
        meta = read_meta(self.meta_path) or {}
        other = (meta.get("total") not in (0, None, total)
                 or (self.sha256 and meta.get("sha256") and meta["sha256"] != self.sha256))
        if other or size > total:
            self._discard()
            return 0
        good, pieces = 0, torrent.num_pieces()
        step = self._phase_steps("Checking what is there", "checking", size)

        def read() -> int:
            nonlocal good
            with downloader._open(self.part_path, "rb") as f:
                for piece in range(pieces):
                    length = torrent.piece_size(piece)
                    if good + length > size or not _is_piece(torrent, piece, f.read(length)):
                        break
                    good += length
                    step(good)
            return good
        return self._when_free(read, "read from")

    def _open_session(self, torrent, staging: _Staging):
        lt = library()
        wanted = {
            "listen_interfaces": "", "enable_dht": False, "enable_lsd": False,
            "enable_upnp": False, "enable_natpmp": False,
            # Both need the port that is not opened.
            "enable_outgoing_utp": False, "enable_incoming_utp": False,
            "connections_limit": MAX_CONNECTIONS,
            "upload_rate_limit": UPLOAD_BYTES_PER_SECOND,
            # Or it is used up by acknowledging what arrives, which held every
            # download at less than 10 MB/s.
            "rate_limit_ip_overhead": False,
            # It would drop everybody each time all it may fetch is there.
            "close_redundant_connections": False, "seeding_outgoing_connections": True,
            # Plain writes. A drive pulled out from under a memory mapping
            # ends the program.
            "disk_write_mode": 0,
            "alert_mask": (lt.alert.category_t.error_notification
                           | lt.alert.category_t.status_notification
                           | lt.alert.category_t.storage_notification),
        }
        if not staging.keeps_all:
            wanted["unchoke_slots_limit"] = 0       # nobody can be given what is gone again
        known = lt.default_settings()
        session = lt.session({k: v for k, v in wanted.items() if k in known})
        params = lt.add_torrent_params()
        params.ti = torrent
        params.save_path = staging.folder
        params.renamed_files = {0: os.path.basename(staging.path)}
        params.flags = ((params.flags | lt.torrent_flags.sequential_download)
                        & ~lt.torrent_flags.auto_managed & ~lt.torrent_flags.paused)
        return session, session.add_torrent(params)

    def _in_order(self, torrent, kept: int) -> Iterator[bytes]:
        """The image from `kept` on, piece by piece. Runs on a thread of its own
        while the drive writes."""
        staging = _Staging(torrent.total_size() - kept)
        try:
            session, handle = self._open_session(torrent, staging)
            try:
                yield from self._pieces(session, handle, torrent, staging, kept)
            finally:
                self._close_session(session, handle)
        except OSError as e:
            if isinstance(e, requests.exceptions.RequestException):
                raise
            raise _on_this_computer(e.strerror or str(e)) from e
        finally:
            staging.close()

    def _pieces(self, session, handle, torrent, staging: _Staging, kept: int) -> Iterator[bytes]:
        pieces, length = torrent.num_pieces(), torrent.piece_length()
        at = kept // length
        window = _Window(handle, torrent, at)
        seen, last_arrival, told = -1, time.monotonic(), 0.0
        asking, ask_at = None, 0.0
        while at < pieces:
            self._check_halted()
            self._raise_disk_errors(session)
            window.move(at)
            status = handle.status(library().torrent_handle.query_pieces)
            began, there = at, status.pieces
            # Not all that is there at once, or the window stood still meanwhile.
            while at < pieces and there[at] and at - began < PIECES_AT_ONCE:
                data = staging.read(at * length, torrent.piece_size(at))
                if not _is_piece(torrent, at, data):
                    break               # checked, and still on its way to the disk
                yield data
                at += 1
            if at > began:
                staging.done_with(at * length)
            now = time.monotonic()
            if status.total_done > seen or at > began:
                seen, last_arrival = status.total_done, now
            if asking is None and now >= ask_at:
                # On a thread: a tracker can take its time to answer.
                asking = _Asking(lambda done=status.total_done:
                                 self._find_peers(handle, torrent, done))
            elif asking is not None and asking.answer is not None:
                asking, ask_at = None, now + asking.answer
            silent = now - last_arrival
            if silent > PATIENCE_SECONDS:
                raise downloader._TransferCutShort(
                    "Nobody who shares this ISO is sending it right now. "
                    "Try again later: what was downloaded is kept.")
            if (silent > 10 or seen <= 0) and now - told >= PROGRESS_INTERVAL_SECONDS:
                told = now
                self._report("Looking for others who have this file…")
            if at == began:
                time.sleep(STEP_SECONDS)

    def _find_peers(self, handle, torrent, done: int) -> float:
        """Tell libtorrent whom to connect to. Returns when to ask again."""
        try:
            answer = self._ask_trackers(torrent, "" if self._answered else "started", done)
        except (requests.exceptions.RequestException, DownloadError) as e:
            log.warning(f"No tracker of {self.url} answered: {e}")
            return ANNOUNCE_AT_LEAST_SECONDS
        self._answered = True
        log.info(f"{len(answer.peers)} peers and {answer.seeds} seeders for "
                 f"{os.path.basename(self.dest_path)}")
        for peer in answer.peers:
            handle.connect_peer(peer)
        return answer.again_after

    @staticmethod
    def _raise_disk_errors(session) -> None:
        for alert in session.pop_alerts():
            error = getattr(alert, "error", None)
            if alert.what() not in ("file_error", "torrent_error", "file_rename_failed"):
                continue
            log.warning(f"libtorrent: {alert.message()}")
            text = error.message() if error is not None and hasattr(error, "message") else ""
            raise _on_this_computer(text or alert.message())

    def _close_session(self, session, handle) -> None:
        """Return once libtorrent has let go of the file."""
        session.remove_torrent(handle)
        # Letting the session go before that would hold up every other thread.
        while not any(a.what() == "torrent_removed" for a in session.pop_alerts()):
            time.sleep(0.02)
        if self._answered and self._torrent is not None:
            # So that nobody is sent here any more. Not waited for.
            threading.Thread(target=self._say_goodbye, name="_say_goodbye", daemon=True).start()

    def _say_goodbye(self) -> None:
        try:
            self._ask_trackers(self._torrent, "stopped", self.downloaded_bytes)
        except Exception as e:
            log.debug(f"The tracker was not told of the end: {e}")
