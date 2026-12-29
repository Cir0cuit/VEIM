"""Reading an image back from the drive: its checksum, and how it is called off."""
import hashlib
import os

import pytest

from src.core import readback
from src.core.readback import ReadBack, Stopped, Unreadable


@pytest.fixture
def image(tmp_path):
    """Larger than one block, and not a whole number of sectors."""
    path = tmp_path / "x.iso"
    path.write_bytes(os.urandom(2 * readback.BLOCK_BYTES + 777))
    return path


def test_the_checksum_is_that_of_the_whole_file(image):
    told = []

    digest = ReadBack(str(image)).read(told.append)

    assert digest == hashlib.sha256(image.read_bytes()).hexdigest()
    assert len(told) >= 3 and told == sorted(told) and told[-1] == 1.0


def test_an_empty_file_has_a_checksum_too(tmp_path):
    (tmp_path / "x.iso").write_bytes(b"")
    assert ReadBack(str(tmp_path / "x.iso")).read() == hashlib.sha256(b"").hexdigest()


@pytest.mark.skipif(os.name != "nt", reason="the cache is passed by another way elsewhere")
def test_windows_reads_past_the_cache_where_it_can(image, monkeypatch):
    expected = hashlib.sha256(image.read_bytes()).hexdigest()
    monkeypatch.setattr(readback, "sha256_of",
                        lambda *a, **k: pytest.fail("read from the cache"))
    assert ReadBack(str(image)).read() == expected


@pytest.mark.skipif(os.name != "nt", reason="the cache is passed by another way elsewhere")
def test_a_filesystem_that_cannot_do_that_is_read_as_usual(image, monkeypatch):
    def refuse(path):
        raise OSError(22, "The parameter is incorrect", path, 87)
    monkeypatch.setattr(readback, "_open_past_cache", refuse)
    assert ReadBack(str(image)).read() == hashlib.sha256(image.read_bytes()).hexdigest()


def test_it_stops_at_the_next_block(image):
    reading = ReadBack(str(image))
    told = []

    def on_progress(fraction):
        told.append(fraction)
        assert not reading.idle.is_set(), "said to be closed while it is open"
        reading.stop()

    with pytest.raises(Stopped):
        reading.read(on_progress)
    assert len(told) == 1 and reading.idle.is_set()


def test_once_stopped_it_does_not_open_the_file(image, monkeypatch):
    reading = ReadBack(str(image))
    assert reading.stop().is_set()
    monkeypatch.setattr("builtins.open", lambda *a, **k: pytest.fail("opened"))
    with pytest.raises(Stopped):
        reading.read()


def test_the_file_can_be_deleted_as_soon_as_it_is_idle(image):
    reading = ReadBack(str(image))
    with pytest.raises(Stopped):
        reading.read(lambda fraction: reading.stop())
    image.unlink()


def test_a_drive_that_gives_nothing_back_is_told_from_a_missing_file(image, monkeypatch):
    def broken(path, on_block):
        on_block(10)
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(readback, "_digest_past_cache", broken)
    monkeypatch.setattr(readback, "sha256_of",
                        lambda path, on_block: broken(path, on_block))
    with pytest.raises(Unreadable):
        ReadBack(str(image)).read()

    with pytest.raises(FileNotFoundError):
        ReadBack(str(image) + ".gone").read()
