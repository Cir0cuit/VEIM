"""Several downloads from the button to the drive, from a server on this computer."""
import http.server
import re
import threading
import time

import pytest

pytest.importorskip("PySide6")

from src.core.definitions import registry
from src.core.inventory import InventoryManager
from src.core.recipe_base import DownloadInfo
from src.ui.transfers import Transfers
from tests.open_drive import asked, open_workspace, told  # noqa: F401 - fixtures

# Before the fixture that keeps it from running.
WORKER = Transfers._worker_fetch_and_start_download
EDITIONS = [("arch", "standard"), ("tails", "standard"), ("void", "base"),
            ("gparted", "standard"), ("rescuezilla", "standard")]
BROKEN = "void"


@pytest.fixture
def mirror():
    """Serves any ISO but one."""
    class Mirror(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if BROKEN in self.path:
                self.send_error(403)
                return
            body = b"\0" * 32769 + b"CD001" + b"\0" * (1024 * 1024)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            time.sleep(0.05)
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mirror)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_five_downloads_two_at_a_time(open_workspace, asked, told, mirror, monkeypatch, qapp,
                                      tmp_path):
    ws = open_workspace()
    lib = ws.library
    monkeypatch.setattr(type(lib), "_worker_fetch_and_start_download", WORKER)
    for key, flavor in EDITIONS:
        recipe = registry().get_recipe(key)
        monkeypatch.setattr(recipe, "fetch_download_info", lambda _flavor, key=key: DownloadInfo(
            version="9.9", url=f"{mirror}/{key}.iso", filename=f"{key}-9.9.iso"),
            raising=False)
        lib._on_catalog_install_request(recipe, flavor)
    assert len(lib.active_tasks) == 5 and lib.queue.running == 2

    texts, deadline = set(), time.monotonic() + 60
    while (lib.active_tasks or lib._threads) and time.monotonic() < deadline:
        qapp.processEvents()
        assert lib.queue.running <= 2 and len(lib._threads) <= 2
        texts.add(ws.sidebar.downloads.accessibleName())
        time.sleep(0.005)
    assert lib.active_tasks == {}

    assert lib.subtitle.text() == "4 downloads finished and written to the drive  ·  1 failed"
    assert list(lib.download_cards) == ["void::base"]
    assert "refused the download" in lib.download_cards["void::base"].meta.text()
    # Two can end between two looks, so which counts are seen is not fixed.
    assert any(re.match(r"[1-4] of 5 done", text) for text in texts)
    assert ws.sidebar.downloads.isHidden() and asked == [] and told == []
    on_drive = InventoryManager(str(tmp_path)).items
    assert {i.filename for i in on_drive.values()} == {
        f"{key}-9.9.iso" for key, _ in EDITIONS if key != BROKEN}
    assert all(i.digest for i in on_drive.values())
