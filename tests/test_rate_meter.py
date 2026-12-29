"""Transfer-rate metering.

The speed and ETA readouts used to be computed from a single 0.4s sample, so
they swung with every burst of TCP jitter and the ETA looked like a different
random number on each refresh. Later they looked at the last six seconds, which
on a slow stick are one half of a cycle: megabytes arrive in a moment, and then
nothing does while they are written out. These tests pin what replaced both.
"""
import pytest

from src.core import downloader
from src.core.downloader import DownloadTask, RateMeter


class FakeClock:
    """A monotonic clock we can step deterministically."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr("src.core.downloader.time.monotonic", c)
    return c


MB = 1024 * 1024


def test_a_steady_transfer_shows_its_speed(clock):
    """A steady 10 MB/s transfer reports 10 MB/s."""
    meter = RateMeter()
    meter.reset()

    total = 0
    for _ in range(20):
        clock.advance(0.5)
        total += 5 * MB          # 5 MB every 0.5s == 10 MB/s
        meter.update(total)

    assert meter.speed_mbps == pytest.approx(10.0, rel=0.05)


def test_a_single_stalled_sample_does_not_crater_the_speed(clock):
    """One empty half-second is jitter, not a collapse in throughput.

    Under the old instantaneous calculation this sample alone reported ~0 MB/s
    and sent the ETA to infinity.
    """
    meter = RateMeter()
    meter.reset()

    total = 0
    for _ in range(10):
        clock.advance(0.5)
        total += 5 * MB
        meter.update(total)

    before = meter.speed_mbps
    clock.advance(0.5)
    meter.update(total)          # nothing arrived in this slice
    after = meter.speed_mbps

    assert after > before * 0.7, "one idle sample should barely move the average"


def test_a_single_burst_does_not_spike_the_speed(clock):
    """The mirror flushing a large buffer is not a tenfold speedup."""
    meter = RateMeter()
    meter.reset()

    total = 0
    for _ in range(10):
        clock.advance(0.5)
        total += 5 * MB
        meter.update(total)

    before = meter.speed_mbps
    clock.advance(0.5)
    total += 50 * MB             # a ten-chunk burst lands at once
    meter.update(total)

    assert meter.speed_mbps < before * 2.5


def test_eta_is_damped_towards_a_new_estimate(clock):
    """A change in speed moves the ETA gradually rather than snapping to it."""
    meter = RateMeter()
    meter.reset()

    total = 0
    for _ in range(24):
        clock.advance(0.5)
        total += 10 * MB         # 20 MB/s
        meter.update(total)

    remaining = 2000 * MB
    settled = meter.eta_seconds(remaining)
    assert settled == pytest.approx(100, rel=0.1)   # 2000 MB at 20 MB/s

    # Halve the rate. The true ETA doubles; the reported one must not jump there.
    for _ in range(4):
        clock.advance(0.5)
        total += 5 * MB
        meter.update(total)
    stepped = meter.eta_seconds(remaining)

    assert stepped > settled, "estimate should be rising"
    assert stepped < settled * 1.6, "but not snap straight to the new value"


def test_a_silence_does_not_blow_up_the_eta(clock):
    """Regression: the first bytes after a silence, divided by its length, gave
    a time left of hours for a download of minutes."""
    meter = RateMeter()
    meter.reset()
    total = 0
    for _ in range(120):
        clock.advance(0.5)
        total += 5 * MB
        meter.update(total)
    before = meter.eta_seconds(3000 * MB)
    assert before == pytest.approx(300, rel=0.05)

    clock.advance(20)
    total += MB // 8
    meter.update(total)
    assert before < meter.eta_seconds(3000 * MB) < before * 2.5


def test_eta_is_zero_when_nothing_remains(clock):
    meter = RateMeter()
    meter.reset()
    clock.advance(1.0)
    meter.update(10 * MB)
    assert meter.eta_seconds(0) == 0


def test_reset_discards_the_previous_connection(clock):
    """After a retry, samples from the dead connection must not count."""
    meter = RateMeter()
    meter.reset()

    total = 0
    for _ in range(10):
        clock.advance(0.5)
        total += 20 * MB         # 40 MB/s
        meter.update(total)
    assert meter.speed_mbps > 30

    clock.advance(30.0)          # the connection died and we backed off
    meter.reset()
    assert meter.speed_mbps == 0.0

    for _ in range(4):
        clock.advance(0.5)
        total += 1 * MB          # resumed at 2 MB/s
        meter.update(total)

    assert meter.speed_mbps == pytest.approx(2.0, rel=0.2)


def test_no_time_left_is_told_before_the_drive_was_heard_of(clock):
    """What arrives first goes to the system's memory at the speed of the network."""
    meter = RateMeter()
    for n in range(1, 151):
        clock.advance(1 / 50)
        meter.update(n * MB)
    assert meter.eta_seconds(1000 * MB) == 0
    clock.advance(15)
    meter.flushed(15, 150 * MB)
    assert meter.eta_seconds(1000 * MB) == pytest.approx(1000 / 50 + 1000 / 10, rel=0.05)
    assert meter.pace == (pytest.approx(1 / 50 / MB), pytest.approx(1 / 10 / MB))


def ran(clock, meter, megabytes, network=20, stick=10, begin=0):
    """`megabytes` more arrive and are written out in portions of 64."""
    for n in range(begin + 1, begin + megabytes + 1):
        clock.advance(1 / network)
        meter.update(n * MB)
        if n % 64 == 0:
            clock.advance(64 / stick)
            meter.flushed(64 / stick, 64 * MB)


@pytest.mark.parametrize("answer", [1, 5, 15])
def test_a_slow_answer_after_a_retry_is_not_taken_for_a_slow_mirror(clock, answer):
    """Regression: 28 hours for what took 3 minutes, on every reconnect."""
    meter = RateMeter()
    ran(clock, meter, 512)
    before = meter.eta_seconds(2000 * MB)
    meter.reset()
    clock.advance(answer)
    ran(clock, meter, 10, begin=512)
    assert meter.eta_seconds(2000 * MB) == pytest.approx(before, rel=0.1)


def test_a_silence_right_at_the_start_does_not_make_hours(clock):
    meter = RateMeter()
    ran(clock, meter, 1)
    clock.advance(19)
    ran(clock, meter, 200, begin=1)
    assert meter.eta_seconds(2000 * MB) < 2 * 2000 * (1 / 20 + 1 / 10)


def test_one_flush_that_hangs_says_nothing_about_the_rest(clock):
    meter = RateMeter()
    ran(clock, meter, 640)
    before = meter.eta_seconds(2000 * MB)
    clock.advance(3600)
    meter.flushed(3600, 64 * MB)
    assert meter.eta_seconds(2000 * MB) < before * 1.5


def test_a_write_that_blocks_counts_as_the_drive(clock):
    """Windows can hold up the write itself, and has little left to flush."""
    meter = RateMeter()
    for n in range(1, 257):
        clock.advance(1 / 50)
        meter.update(n * MB)
        if n % 32 == 0:
            clock.advance(8)
            meter.wrote(8)          # 4 MB/s, and longer than a silence counts
        if n % 64 == 0:
            meter.flushed(0, 64 * MB)
    assert meter.eta_seconds(1000 * MB) == pytest.approx(1000 / 50 + 1000 / 4, rel=0.05)


@pytest.mark.parametrize("network, stick", [(50, 8), (100, 5), (50, 20), (10, 30), (3, 20), (30, 400)])
def test_the_time_left_is_right_from_the_first_to_the_last(tmp_path, clock, monkeypatch,
                                                           network, stick):
    """Regression: with a flush every 64 MB, a download of 7 minutes to a stick
    that writes 8 MB/s was said to take anything from one minute to days."""
    size, piece = 1000 * MB, MB
    unwritten = [0]

    def flush(f):
        f.flush()
        clock.advance(unwritten[0] / MB / stick)
        unwritten[0] = 0

    def chunks():
        for _ in range(size // piece):
            clock.advance(piece / MB / network)
            unwritten[0] += piece
            yield b"x" * 64

    class Chunk(bytes):
        def __len__(self):
            return piece

    monkeypatch.setattr(downloader, "flush_to_drive", flush)
    monkeypatch.setattr(downloader, "reserve", lambda *a: None)
    task = DownloadTask("https://example.org/a.iso", str(tmp_path / "a.iso"), sha256="0" * 64)
    task.total_bytes = size
    task._meta = {"total": size, "written": 0}
    told = []
    monkeypatch.setattr(task, "_report", lambda *a: told.append(
        (clock.t, task.eta_seconds, task.speed_mbps, task.phase)))
    task._store((Chunk(c) for c in chunks()), 0)
    end = clock.t

    told = [(end - t, eta, speed) for t, eta, speed, _ in told if eta]
    assert told[0][0] > 0.8 * (end - 1000), "the time left was told late"
    for left, eta, speed in told:
        assert eta == pytest.approx(left, rel=0.15, abs=3)
        assert speed == pytest.approx(1 / (1 / network + 1 / stick), rel=0.15)
