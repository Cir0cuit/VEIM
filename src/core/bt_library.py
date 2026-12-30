"""Whether libtorrent is here. Apart from src/core/torrent.py because the
definitions ask as soon as they are loaded, also where their own tests run,
which have neither Qt nor what a download needs."""
import threading

from src.core.logger import log

_lock = threading.Lock()
_lt = None
_failed = False


def library():
    """libtorrent, or None where it is not installed or does not load."""
    global _lt, _failed
    with _lock:
        if _lt is None and not _failed:
            try:
                import libtorrent
                if "disk_write_mode" not in libtorrent.default_settings():
                    raise ImportError(f"libtorrent {libtorrent.__version__} is too old")
                _lt = libtorrent
            except Exception as e:      # a missing DLL is an OSError or ImportError
                _failed = True
                log.info(f"No BitTorrent downloads: {e}")
        return _lt


def available() -> bool:
    return library() is not None
