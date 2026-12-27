"""Updates from the button to the drive, from a mirror on this computer that
can fail at any moment."""
import http.server
import os
import threading
import time

import pytest

pytest.importorskip("PySide6")

from src.core import downloader
from src.core.definitions import registry
from src.core.inventory import InventoryManager
from src.core.recipe_base import DownloadInfo
from src.ui import questions, transfers
from tests.open_drive import (  # noqa: F401 - fixtures
    ARCH, asked, installed, open_workspace, told)
from tests.test_round_of_downloads import WORKER
from tests.test_update_all import NEW, OLD

SIZE = 1024 * 1024
IMAGE = b"\0" * 32769 + b"CD001" + b"\0" * (SIZE - 32774)


class Mirror(http.server.ThreadingHTTPServer):
    """`answer(handler, path)` can take a GET over, by returning True."""

    def __init__(self):
        self.gets = []
        self.answer = lambda handler, path: False
        mirror = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", str(SIZE))
                self.end_headers()

            def do_GET(self):
                mirror.gets.append(self.path)
                if not mirror.answer(self, self.path):
                    self.do_HEAD()
                    self.wfile.write(IMAGE)

            def log_message(self, *a):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        pass                    # a transfer that was called off


def hang_up(handler, _path):
    handler.connection.close()
    return True


@pytest.fixture
def world(open_workspace, tmp_path, monkeypatch):
    """Four ISOs of 1 MB with an update each, from a mirror that has them all."""
    mirror, managed = Mirror(), tmp_path / "Managed_ISOs"
    managed.mkdir()
    manager = InventoryManager(str(tmp_path))
    for ck, (name, version, filename) in OLD.items():
        (managed / filename).write_bytes(b"x" * SIZE)
        manager.add_or_update(*ck.split("::"), name, version, filename, SIZE,
                              url="https://example.invalid/x.iso")
    ws = open_workspace()
    ws.mirror, ws.managed, ws.capacity = mirror, managed, 10 ** 9

    def free(_folder):
        used = sum(f.stat().st_size for f in managed.iterdir() if f.suffix in (".iso", ".part"))
        return ws.capacity - used - downloader.reserved_bytes()
    monkeypatch.setattr(transfers, "free_for_download", free)
    monkeypatch.setattr(downloader, "RETRY_DELAYS_SECONDS", (0.05, 0.05))
    monkeypatch.setattr(type(ws.library), "_worker_fetch_and_start_download", WORKER)
    for ck, version in NEW.items():
        key = ck.split("::")[0]
        monkeypatch.setattr(
            registry().get_recipe(key), "fetch_download_info",
            lambda _flavor, key=key, version=version: DownloadInfo(
                version=version, filename=f"{key}-{version}.iso",
                url=f"http://127.0.0.1:{mirror.server_port}/{key}.iso"), raising=False)
        ws.library._on_check_slot(ck, version, "")
    yield ws
    mirror.shutdown()


def until_over(qapp, lib):
    deadline = time.monotonic() + 30
    while (lib.active_tasks or lib._threads) and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    qapp.processEvents()
    assert not lib.active_tasks and not lib._threads


def old_ones(ws):
    return [ck for ck, (_n, _v, filename) in OLD.items() if (ws.managed / filename).exists()]


# ------------------------------------- an old ISO that is to go first

def gone(handler, _path):
    handler.send_error(404)
    return True


@pytest.mark.parametrize("fails, says", [(hang_up, "mirror"), (gone, "no longer has this file")])
@pytest.mark.parametrize("many", [True, False])
def test_no_old_iso_goes_for_a_mirror_that_failed_while_the_question_stood(
        world, qapp, monkeypatch, fails, says, many):
    lib = world.library
    world.capacity = 4 * SIZE + SIZE // 2
    count = []

    def ask(*a, **kw):
        count.append(a)
        world.mirror.answer = fails
        return True
    monkeypatch.setattr(questions, "ask", ask)
    (lib.btn_update_all if many else lib.cards[ARCH].btn_update).click()
    until_over(qapp, lib)

    assert len(count) == 1 and old_ones(world) == list(OLD)
    tried = list(OLD) if many else [ARCH]
    assert all(says in lib.cards[ck].meta.text() for ck in tried)
    assert not lib.download_cards and set(lib.inventory_mgr.items) == set(OLD)


def test_when_the_mirror_dies_under_one_the_next_keeps_its_iso(world, qapp, asked):
    lib, asked.answer = world.library, True
    world.capacity = 4 * SIZE + SIZE // 4
    downloads = []

    def answer(handler, path):
        # The first bytes come, and three quarters of the first download.
        downloads.append(path)
        if len(downloads) == 2:
            handler.do_HEAD()
            handler.wfile.write(IMAGE[:SIZE * 3 // 4])
        return len(downloads) >= 2 and hang_up(handler, path)
    world.mirror.answer = answer
    lib.btn_update_all.click()
    until_over(qapp, lib)
    assert len(asked) == 1 and len(old_ones(world)) == 3
    [card] = lib.download_cards.values()
    assert "no longer on the drive" in card.meta.text()


def test_all_of_them_arrive_with_one_question(world, qapp, asked):
    lib, asked.answer = world.library, True
    world.capacity = 4 * SIZE + SIZE // 2
    lib.btn_update_all.click()
    until_over(qapp, lib)
    assert len(asked) == 1 and old_ones(world) == []
    assert {c.item.version for c in lib.cards.values()} == set(NEW.values())
    assert sorted(f for f in os.listdir(world.managed) if f.endswith(".iso")) == sorted(
        f"{ck.split('::')[0]}-{version}.iso" for ck, version in NEW.items())
