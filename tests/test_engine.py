"""Exercise a full session with a scripted channel and no wall-clock sleeps."""

import logging
from collections import deque
from concurrent.futures import Future
from contextlib import nullcontext
from dataclasses import replace

import pytest

from repeater import engine, protection, simulator
from repeater.archive import ArchiveConfig
from repeater.audio import FRAME_MS, SAMPLES, AudioConfig, VoxConfig, gain, render
from repeater.engine import Session, State
from repeater.profiles import Profile
from repeater.protection import Budget, Limits

SPEECH = b"\x00\x20" * SAMPLES
SILENCE = bytes(SAMPLES * 2)
MESSAGE = [SPEECH] * 5 + [SILENCE] * 10
PAUSE = [SILENCE] * 8
PROFILE = Profile(
    vox=VoxConfig(attack_ms=40, min_ms=100, release_ms=200, pre_ms=0),
    limits=Limits(pause_ms=100),
)


class Bench:
    def __init__(self, tmp_path):
        self.path = tmp_path
        self.now = 500.0
        self.frames = deque(MESSAGE + PAUSE)
        self.events = []
        self.receiving_states = []
        self.messages = []
        self.played = []
        self.interrupt = None
        self.configure(PROFILE, simulate=False)

    def configure(self, profile, **options):
        self.session = Session(profile, Budget(), self.messages.append, self.path, **options)
        self.session.cancelled.wait = self.wait
        return self.session

    def __enter__(self):
        self.events.append("open")
        return self

    def __exit__(self, *exc):
        self.events.append("close")

    def read(self):
        self.now += FRAME_MS / 1000
        self.receiving_states.append(self.session.status.state)
        if not self.frames:
            self.session.stop()
            return SILENCE, None
        return self.frames.popleft(), None

    def set_ptt(self, active):
        self.events.append("key" if active else "release")

    def wait(self, timeout=None):
        if self.session.cancelled.is_set():
            return True
        self.now += timeout or 0
        self.events.append(self.session.status.state)
        return self.session.cancelled.is_set()

    def play(self, pcm, cancelled, meter):
        self.events.append(self.session.status.state)
        self.played.append(pcm)
        meter(-10.0)
        if self.interrupt:
            self.interrupt()

    def reset_input(self):
        self.events.append("reset")

    def submit(self, func, *args):
        # Complete audio preparation by the next frame, independent of OS scheduling.
        future = Future()
        future.set_result(func(*args))
        return future


@pytest.fixture
def bench(monkeypatch, tmp_path):
    b = Bench(tmp_path)
    monkeypatch.setattr(engine, "Radio", lambda config: b)
    monkeypatch.setattr(engine, "ThreadPoolExecutor", lambda **kw: nullcontext(b))
    monkeypatch.setattr(engine, "monotonic", lambda: b.now)
    monkeypatch.setattr(simulator, "monotonic", lambda: b.now)
    monkeypatch.setattr(protection, "monotonic", lambda: b.now)
    return b


def test_full_message_is_played_once_then_rx_is_reset(bench):
    session = bench.session
    session.run()
    assert bench.events == [
        "open",
        "key",
        State.KEY,
        State.PLAY,
        State.TAIL,
        "release",
        State.LOCKOUT,
        "reset",
        "close",
    ]
    assert bench.played == [SPEECH * 5]
    assert State.RECEIVE in bench.receiving_states
    assert State.PAUSE in bench.receiving_states
    assert bench.receiving_states[-1] == State.LISTEN
    assert session.status.state == State.STOPPED
    assert session.status.repeated == 1
    assert session.status.rejected == 0
    assert session.status.tx_seconds == pytest.approx(0.5)
    assert session.budget.used(bench.now) == pytest.approx(0.5)
    assert not session.archive.entries()


def test_new_reception_cancels_pending_message(bench):
    next_frame = b"\x00\x30" * SAMPLES
    bench.frames = deque(MESSAGE + [SILENCE] + [next_frame] * 6 + [SILENCE] * 10 + PAUSE)
    bench.session.run()
    assert bench.played == [next_frame * 6]
    assert bench.session.status.repeated == bench.session.status.rejected == 1
    assert bench.events.count("key") == 1


def test_queued_input_is_checked_before_keying_without_losing_the_pending_clip(bench):
    original = bench.set_ptt
    delayed = []

    def guard(active):
        if active and not delayed:
            delayed.append(True)
            raise protection.InputPending
        original(active)

    bench.set_ptt = guard
    bench.session.run()
    assert delayed
    assert bench.played == [SPEECH * 5]
    assert bench.events.count("key") == bench.events.count("release") == 1


def test_slow_dsp_does_not_block_reception_or_transmit_stale_audio(bench, monkeypatch):
    slow = Future()
    monkeypatch.setattr(bench, "submit", lambda *args: slow)
    bench.frames.append(SPEECH)
    bench.session.run()
    assert slow.cancelled()
    assert bench.session.status.rejected == 1
    assert bench.events == ["open", "close"]


def test_stop_during_pause_discards_pending_message(bench):
    bench.frames = deque(MESSAGE + [SILENCE])
    bench.session.run()
    assert bench.receiving_states[-1] == State.PAUSE
    assert bench.events == ["open", "close"]
    assert bench.session.status.state == State.STOPPED
    assert bench.session.status.repeated == 0


def test_preemptive_stop_does_not_open_port(bench):
    bench.session.stop()
    bench.session.run()
    assert not bench.events
    assert bench.session.status.state == State.STOPPED


def test_stop_during_playback_releases_ptt_without_rearming(bench):
    bench.interrupt = bench.session.stop
    bench.session.run()
    assert bench.events[-2:] == ["release", "close"]
    assert "reset" not in bench.events
    assert bench.session.status.state == State.STOPPED
    assert bench.session.status.repeated == 0


def test_playback_error_releases_ptt_and_fails_session(bench, caplog):
    def unplug():
        raise OSError("USB")

    bench.interrupt = unplug
    bench.session.run()
    assert bench.events[-3:] == [State.PLAY, "release", "close"]
    assert bench.session.status.state == State.ERROR
    assert bench.session.status.tx_db == -120
    assert bench.session.status.repeated == 0
    assert bench.session.cancelled.is_set()
    assert any("USB" in message for message in bench.messages)
    [record] = [
        r for r in caplog.records if r.name == engine.__name__ and r.levelno == logging.ERROR
    ]
    assert State.PLAY in record.getMessage()
    assert record.exc_info and record.exc_info[0] is OSError


def test_exhausted_duty_budget_rejects_before_ptt_and_resumes_rx(bench):
    bench.session.budget.record(100.0, 400.0)
    bench.session.run()
    assert bench.events == ["open", "close"]
    assert bench.session.status.rejected == 1
    assert bench.session.status.tx_seconds == 0
    assert bench.receiving_states[-1] == State.LISTEN


def test_archive_keeps_rx_gain_but_excludes_tx_processing_and_beep(bench):
    audio = AudioConfig(rx_db=3, tx_db=-6, beep=True)
    profile = replace(PROFILE, audio=audio, archive=ArchiveConfig(enabled=True))
    session = bench.configure(profile, simulate=False)
    session.run()
    [entry] = session.archive.entries()
    received = gain(SPEECH * 5, audio.rx_db)
    assert session.archive.read(entry) == received
    assert bench.played == [render(received, audio)]


def test_archive_failure_does_not_interrupt_repeater(bench, monkeypatch, caplog):
    profile = replace(PROFILE, archive=ArchiveConfig(enabled=True))
    session = bench.configure(profile, simulate=False)

    def full(pcm):
        raise OSError("disk full")

    monkeypatch.setattr(session.archive, "save", full)
    session.run()
    assert session.status.state == State.STOPPED
    assert session.status.repeated == 1
    assert any("disk full" in message for message in bench.messages)
    [record] = [
        r for r in caplog.records if r.name == engine.__name__ and r.levelno == logging.ERROR
    ]
    assert "сохранить" in record.getMessage()
    assert record.exc_info and record.exc_info[0] is OSError


def test_debug_logging_is_quiet_during_transmission_and_idle_frames(bench, caplog):
    caplog.set_level(logging.DEBUG, logger="repeater")
    bench.frames.extendleft([SILENCE] * 200)
    idle_counts, ptt_counts = [], []
    read = bench.read
    drive = bench.set_ptt

    def observe_read():
        if len(bench.frames) > len(MESSAGE) + len(PAUSE):
            idle_counts.append(len(caplog.records))
        return read()

    def observe_drive(active):
        ptt_counts.append(len(caplog.records))
        drive(active)

    bench.read = observe_read
    bench.set_ptt = observe_drive
    bench.session.run()
    assert bench.session.status.repeated == 1
    assert len(set(idle_counts)) == 1
    keyed, released = ptt_counts
    assert keyed == released
    records = [r for r in caplog.records if r.name == engine.__name__]
    assert any("VOX" in r.getMessage() for r in records)
    assert any("время передачи" in r.getMessage().lower() for r in records)
    assert all("·" not in r.getMessage() for r in records)


@pytest.mark.parametrize("source", ["VOX", "CTS"])
def test_default_mode_runs_real_simulator_without_devices_or_files(
    bench, monkeypatch, tmp_path, source
):
    profile = replace(
        PROFILE,
        hardware=replace(PROFILE.hardware, cos=source),
        archive=ArchiveConfig(enabled=True),
    )
    session = bench.configure(profile)

    def advance(seconds):
        bench.now += seconds
        if session.status.repeated:
            session.stop()
        if bench.now > 510:
            pytest.fail("The simulator did not finish one cycle in ten virtual seconds.")

    monkeypatch.setattr(engine, "Radio", lambda config: pytest.fail("Real device requested"))
    monkeypatch.setattr(simulator, "sleep", advance)
    session.run()
    assert session.status.state == State.STOPPED
    assert session.status.repeated == 1
    assert session.status.tx_seconds == pytest.approx(2.5)
    assert not list(tmp_path.iterdir())
