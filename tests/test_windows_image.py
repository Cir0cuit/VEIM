"""Windows ISOs made of Microsoft's .esd, from a small one made here."""
import hashlib
import os
import random
import struct
import time

import pytest

from src.core import cab, downloader, recipe_base, wim, windows_image
from src.core.windows_image import EsdTask, unpack_esd, write_iso
from src.ui.verifier import look_up as LOOK_UP      # before conftest replaces it
from tests.test_unpacking import Server

needs_wimlib = pytest.mark.skipif(not wim.can_make_iso(), reason="wimlib is not installed")


@pytest.fixture(autouse=True)
def quick(tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp("user")
    monkeypatch.setattr(downloader.paths, "user_data_dir", lambda: str(folder))
    monkeypatch.setattr(downloader, "RETRY_DELAYS_SECONDS", (0.01,) * 4)
    monkeypatch.setattr(downloader, "PROGRESS_INTERVAL_SECONDS", 0.0)
    return folder


@pytest.fixture
def server():
    made = Server()
    yield made
    made.web.shutdown()
    made.web.server_close()


def _files(folder, files):
    for name, data in files.items():
        path = os.path.join(folder, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)


NOISE = random.Random(5).randbytes(300_000)
DISC = {"setup.exe": b"MZ setup", "boot/etfsboot.com": b"\xfaBIOS" + bytes(4091),
        "efi/microsoft/boot/efisys.bin": b"UEFI" + bytes(8188), "sources/lang.ini": b"[lang]",
        "sources/Zażółć.txt": "gęślą".encode()}


@pytest.fixture(scope="module")
def esd(tmp_path_factory):
    """Laid out as Microsoft's: the disc, two that start, two editions."""
    if not wim.can_make_iso():
        pytest.skip("wimlib is not installed")
    folder = tmp_path_factory.mktemp("esd")
    contents = [("Windows Setup Media", DISC), ("Windows PE", {"pe.txt": b"pe"}),
                ("Windows Setup", {"setup.txt": b"setup" + NOISE[:9000]}),
                ("Windows 11 Pro", {"Windows/pro.txt": b"pro", "Windows/big": NOISE}),
                ("Windows 11 Enterprise", {"Windows/ent.txt": b"ent", "Windows/big": NOISE})]
    lib = wim.library()
    import ctypes
    add = lib.wimlib_add_image
    add.argtypes = [ctypes.c_void_p, wim._Text, wim._Text, wim._Text, ctypes.c_int]
    path = str(folder / "windows.esd")
    with wim.Wim(compression=wim.LZMS) as made:
        for name, files in contents:
            source = str(folder / name)
            _files(source, files)
            made._do("add_image", made._handle, wim._text(source), wim._text(name), None, 0)
        made._do("write", made._handle, wim._text(path), -1, 0x1000, 1)
    with open(path, "rb") as f:
        return f.read()


def run(task, on_progress=None):
    ended = []
    task.start_async(on_progress, lambda *outcome: ended.append(outcome))
    assert task.done.wait(60)
    return ended[0]


def task_for(server, folder, esd, **kw):
    server.body = esd
    kw.setdefault("sha256", hashlib.sha256(esd).hexdigest())
    return EsdTask(server.url, str(folder / "ISOs" / "Win11.iso"), **kw)


def read_iso(path):
    """{path: content} of a UDF disc, with the platforms it starts on."""
    import pycdlib
    iso = pycdlib.PyCdlib()
    iso.open(str(path))
    found = {}
    for folder, _dirs, files in iso.walk(udf_path="/"):
        for name in files:
            if name == "boot.cat":
                continue            # what the BIOS reads, and no file
            import io
            out = io.BytesIO()
            iso.get_file_from_iso_fp(out, udf_path=f"{folder.rstrip('/')}/{name}")
            found[f"{folder.strip('/')}/{name}".lstrip("/")] = out.getvalue()
    iso.close()
    with open(path, "rb") as f:
        f.seek(17 * 2048 + 0x47)
        f.seek(struct.unpack("<I", f.read(4))[0] * 2048)
        entries = f.read(2048)
    platforms = [entries[1]] + [entries[i + 1] for i in range(64, 256, 64) if entries[i] in (0x90, 0x91)]
    return found, platforms


@needs_wimlib
def test_one_bar_for_all_the_steps(server, tmp_path, esd, qapp):
    from PySide6.QtWidgets import QLabel, QProgressBar
    from src.ui.components import show_progress
    bar, line, shown, texts = QProgressBar(), QLabel(), [], []

    def look(task):
        show_progress(bar, line, task)
        shown.append(bar.value())
        texts.append(line.text().split("  ·  ")[0])
    assert run(task_for(server, tmp_path, esd), look)[0]
    assert shown == sorted(shown) and shown[-1] == 100, "it never starts again"
    assert list(dict.fromkeys(texts)) == [
        "Step 1 of 3: Downloading", "Step 1 of 3: Verifying the download",
        "Step 2 of 3: Making the ISO", "Step 3 of 3: Copying to the drive",
        "Step 3 of 3: Verifying the copy"]


@needs_wimlib
def test_the_iso_holds_the_disc_what_starts_and_the_editions(server, tmp_path, esd, quick):
    task, phases = task_for(server, tmp_path, esd), set()
    assert run(task, lambda t: phases.add(t.note)) == (True, "Success")
    path = tmp_path / "ISOs" / "Win11.iso"
    files, platforms = read_iso(path)
    for name, data in DISC.items():
        assert files[name] == data
    assert platforms == [0, 0xEF], "a BIOS first, then UEFI, as on Microsoft's"
    assert task.digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert {"Unpacking Windows", "Making the ISO", "Verifying the copy"} <= phases
    assert os.listdir(tmp_path / "ISOs") == ["Win11.iso"]
    assert os.listdir(quick / "windows") == [], "nothing stays on the computer"

    for name, images in (("sources/boot.wim", ["Windows PE", "Windows Setup"]),
                         ("sources/install.esd", ["Windows 11 Pro", "Windows 11 Enterprise"])):
        (tmp_path / "x.wim").write_bytes(files[name])
        with wim.Wim(str(tmp_path / "x.wim")) as opened:
            assert opened.images == images


@needs_wimlib
def test_one_for_arm64_starts_with_uefi_only(tmp_path):
    _files(str(tmp_path / "disc"), {k: v for k, v in DISC.items() if "etfsboot" not in k})
    write_iso(str(tmp_path / "disc"), str(tmp_path / "a.iso"), "WINDOWS", lambda fraction: None)
    files, platforms = read_iso(tmp_path / "a.iso")
    assert platforms == [0xEF] and files["setup.exe"] == DISC["setup.exe"]


@needs_wimlib
@pytest.mark.parametrize("checksum", ["sha256", "sha1"])
def test_another_file_than_the_catalogs_is_refused(server, tmp_path, esd, checksum):
    given = {"sha256": "", checksum: "0" * (64 if checksum == "sha256" else 40)}
    ok, said = run(task_for(server, tmp_path, esd, **given))
    assert not ok and "checksum" in said
    assert not (tmp_path / "ISOs" / "Win11.iso").exists()


@needs_wimlib
def test_a_sha1_is_enough_where_there_is_no_other(server, tmp_path, esd):
    assert run(task_for(server, tmp_path, esd, sha256="", sha1=hashlib.sha1(esd).hexdigest()))[0]


@needs_wimlib
def test_what_is_no_windows_is_discarded(server, tmp_path, quick):
    ok, said = run(task_for(server, tmp_path, b"nothing of the kind" * 5000))
    assert not ok and "could not be unpacked" in said
    assert not any(files for _at, _dirs, files in os.walk(quick / "windows"))


@needs_wimlib
@pytest.mark.parametrize("at", ["", "Unpacking Windows", "Making the ISO", "Verifying the copy"])
def test_a_pause_at_any_point_costs_no_second_download(server, tmp_path, esd, at):
    task = task_for(server, tmp_path, esd)
    assert task.can_pause
    ok, said = run(task, lambda t: t.note == at and (at or t.downloaded_bytes) and t.stop())
    assert (ok, said) == (False, "Paused")
    assert not (tmp_path / "ISOs" / "Win11.iso").exists()
    before = len(server.asked)
    assert run(task_for(server, tmp_path, esd))[0]
    if at:
        assert len(server.asked) == before, "all of it was here"


@needs_wimlib
def test_cancelling_leaves_nothing_on_either_disk(server, tmp_path, esd, quick):
    task = task_for(server, tmp_path, esd)
    run(task, lambda t: t.note == "Unpacking Windows" and t.cancel())
    assert os.listdir(tmp_path / "ISOs") == [] and os.listdir(quick / "windows") == []
    paused = task_for(server, tmp_path, esd)
    run(paused, lambda t: t.note == "Making the ISO" and t.stop())
    assert os.listdir(quick / "windows")
    paused.cancel()
    assert os.listdir(quick / "windows") == []


@needs_wimlib
def test_too_little_room_on_the_computer_is_said_before_the_download(server, tmp_path, esd, monkeypatch):
    task = task_for(server, tmp_path, esd)
    monkeypatch.setattr(windows_image.shutil, "disk_usage", lambda path: (10, 9, 1))
    ok, said = run(task)
    assert not ok and "on this computer" in said
    assert "bytes=0-" not in server.asked


@needs_wimlib
def test_what_was_left_long_ago_is_removed(server, tmp_path, esd, quick):
    for name, days in (("old", 8), ("new", 2)):
        _files(str(quick / "windows" / name), {"windows.esd": b"x"})
        then = time.time() - days * 86400
        os.utime(quick / "windows" / name / "windows.esd", (then, then))
    assert run(task_for(server, tmp_path, esd))[0]
    assert os.listdir(quick / "windows") == ["new"]


@needs_wimlib
def test_what_was_begun_just_now_stays(server, tmp_path, esd, quick):
    """Its folder has Microsoft's date, weeks ago."""
    run(task_for(server, tmp_path, esd), lambda t: t.note == "Making the ISO" and t.stop())
    work, = os.listdir(quick / "windows")
    then = time.time() - 30 * 86400
    os.utime(quick / "windows" / work / "disc", (then, then))
    windows_image.tidy()
    assert (quick / "windows" / work / "disc.ready").exists()


@needs_wimlib
def test_half_a_disc_is_not_taken_for_a_whole_one(server, tmp_path, esd, quick):
    task = task_for(server, tmp_path, esd)
    run(task, lambda t: t.note == "Making the ISO" and t.stop())
    work, = os.listdir(quick / "windows")
    folder = quick / "windows" / work
    # Removing it was cut short: the mark goes first.
    os.remove(folder / "disc.ready")
    os.remove(folder / "disc" / "sources" / "install.esd")
    assert run(task_for(server, tmp_path, esd))[0]
    assert "sources/install.esd" in read_iso(tmp_path / "ISOs" / "Win11.iso")[0]


@needs_wimlib
def test_a_pause_does_not_skip_the_check(server, tmp_path, esd):
    """Windows 10's files have a SHA-1 only, and come over plain HTTP."""
    wrong = dict(sha256="", sha1="0" * 40)
    run(task_for(server, tmp_path, esd, **wrong),
        lambda t: t.note == "Verifying the download" and t.stop())
    ok, said = run(task_for(server, tmp_path, esd, **wrong))
    assert not ok and "checksum" in said


@needs_wimlib
def test_a_full_disk_costs_no_download(server, tmp_path, esd, quick, monkeypatch):
    def full(*args, **kw):
        raise wim.WimError("Failed to write data to a file", bad_input=False)
    real = windows_image.unpack_esd
    monkeypatch.setattr(windows_image, "unpack_esd", full)
    ok, said = run(task_for(server, tmp_path, esd))
    assert not ok and "is kept" in said
    monkeypatch.setattr(windows_image, "unpack_esd", real)
    before = len(server.asked)
    assert run(task_for(server, tmp_path, esd))[0] and len(server.asked) == before


@needs_wimlib
def test_an_unwritable_place_is_no_fault_of_the_file(tmp_path, esd):
    (tmp_path / "x.esd").write_bytes(esd)
    with wim.Wim(str(tmp_path / "x.esd")) as source, pytest.raises(wim.WimError) as told:
        source.export([2], str(tmp_path / "no" / "such" / "folder.wim"), wim.LZX)
    assert not told.value.bad_input


@needs_wimlib
def test_one_at_a_time_makes_it(server, tmp_path, esd):
    """For two drives, from one folder on the computer."""
    said = []

    def meanwhile(task):
        if task.note == "Unpacking Windows" and not said:
            other = EsdTask(server.url, str(tmp_path / "other" / "Win11.iso"))
            said.append(run(other))
            other.cancel()          # nor is what is in there thrown away
    assert run(task_for(server, tmp_path, esd), meanwhile)[0]
    assert not said[0][0] and "another drive" in said[0][1]


@needs_wimlib
def test_what_has_arrived_needs_no_room_again(server, tmp_path, esd, monkeypatch):
    task = task_for(server, tmp_path, esd)
    run(task, lambda t: t.note == "Verifying the download" and t.stop())
    room = int(len(esd) * (windows_image.ROOM_FACTOR - 0.9))
    monkeypatch.setattr(windows_image.shutil, "disk_usage", lambda path: (10 ** 12, 0, room))
    again = task_for(server, tmp_path, esd)
    again._check_room()
    again._claim.release()


@needs_wimlib
def test_an_old_iso_is_not_given_up_for_one_that_cannot_be_made(server, tmp_path, esd, monkeypatch):
    task = task_for(server, tmp_path, esd)
    assert task.try_out() == ""
    monkeypatch.setattr(windows_image.shutil, "disk_usage", lambda path: (10, 9, 1))
    assert "on this computer" in task.try_out()
    monkeypatch.setattr(wim, "can_make_iso", lambda: False)
    assert "came without" in task.try_out()


def test_room_is_counted_for_each_disk_apart(tmp_path, monkeypatch):
    disks = {str(tmp_path / "usb"): 1, str(tmp_path / "pc"): 2}
    monkeypatch.setattr(downloader, "_device", lambda folder: disks.get(str(folder)))
    usb, pc = (downloader.DownloadTask("", os.path.join(d, "x.iso")) for d in disks)
    downloader.reserve(usb, 100)
    downloader.reserve(pc, 7000)
    try:
        assert downloader.reserved_bytes(folder=str(tmp_path / "usb")) == 100
        assert downloader.reserved_bytes(folder=str(tmp_path / "pc")) == 7000
        assert downloader.reserved_bytes(folder=str(tmp_path / "unknown")) == 7100
    finally:
        usb.cancel()
        pc.cancel()


def test_verify_does_not_take_the_esds_checksum_for_the_isos(monkeypatch):
    from src.core.recipe_base import DownloadInfo
    from src.ui import verifier
    info = DownloadInfo("26H2", "http://x/y.esd", "a" * 64, "Win11.iso", esd=True)
    recipe = type("R", (), {"fetch_download_info": lambda self, flavor: info})()
    job = verifier.Job("ck", "p", "Win11.iso", "26H2", "", recipe, "en-us")
    assert LOOK_UP(job).published == ""
    info.esd = False
    assert LOOK_UP(job).published == "a" * 64


@needs_wimlib
def test_an_error_from_the_library_is_raised_and_not_lost(tmp_path):
    (tmp_path / "x.esd").write_bytes(b"x" * 5000)
    with pytest.raises(wim.WimError):
        unpack_esd(str(tmp_path / "x.esd"), str(tmp_path / "out"), lambda fraction: None)


def test_without_the_library_it_is_not_offered(monkeypatch):
    monkeypatch.setattr(wim, "_library", None)
    monkeypatch.setattr(wim, "_failed", True)
    assert not recipe_base.can("esd")


# ------------------------------------------------------------- cabinets

# makecab of "products.xml": b"<Files>" + 400 times b"<File>\xe8 1234 abc</File>\n" + b"</Files>".
CABINET = (
    "TVNDRgAAAAC5AAAAAAAAACwAAAAAAAAAAwEBAAEAAAAAAAAASQAAAAEAAxWPJQAAAAAAAAAAnl33nSAAcHJvZHVjdH"
    "MueG1sAD7KQp1oAI8lW4CAjQIQ8VgAAAAAMwAAQAw04KkoXVyS7ErlSVRJYVL/X0r/hHgAAAAAaAAIAAlEWB+M5q+x"
    "v9/9fkL2AAAAAAAAAwAHMdn53/fUOv7mEVs9ltuWOfHdda9pT89V6VVVVVVVVVRViM0=")
CONTENT = b"<Files>" + b"<File>\xe8 1234 abc</File>\n" * 400 + b"</Files>"


def test_a_cabinet_is_unpacked_as_windows_does():
    import base64
    assert recipe_base.unpack_cab(base64.b64decode(CABINET)) == {"products.xml": CONTENT}


@pytest.mark.parametrize("change", [
    lambda d: b"PK" + d[2:], lambda d: d[:60], lambda d: d[:-9], lambda d: b"",
    lambda d: d[:len(d) // 2] + b"\xff" * 8 + d[len(d) // 2 + 8:]])
def test_a_damaged_cabinet_is_an_error_and_no_crash(change):
    import base64
    data = change(base64.b64decode(CABINET))
    try:
        assert cab.unpack(data) != {"products.xml": CONTENT}
    except cab.BadCabinet:
        pass
