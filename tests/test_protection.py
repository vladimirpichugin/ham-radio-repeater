import logging
from threading import Event

import pytest

from repeater.protection import PTT, Blocked, Budget, Limits


@pytest.mark.parametrize(
    "values",
    [
        {"pause_ms": 99},
        {"lead_ms": 2001},
        {"tail_ms": -1},
        {"lockout_ms": 0},
        {"tot_seconds": 4},
        {"duty_percent": 101},
        {"duty_percent": True},
        {"cooling_seconds": 0.5},
    ],
)
def test_invalid_limits(values):
    with pytest.raises(ValueError):
        Limits(**values)


def test_sliding_window_counts_only_overlap():
    budget = Budget()
    budget.record(0, 40)
    budget.record(45, 50)
    budget.record(500, 530)
    assert budget.used(600) == 75
    assert budget.used(625.5) == 49.5
    assert budget.used(640) == 35
    assert budget.used(650) == 30
    assert budget.used(1130) == 0


def test_cooling_and_budget_survive_profile_change():
    budget = Budget()
    budget.record(10, 14)
    with pytest.raises(Blocked, match="охлаждения"):
        budget.allowance(15.999, 1, Limits())
    assert budget.allowance(16, 1, Limits()) == 45
    strict = Limits(duty_percent=1)
    assert budget.allowance(16, 1, strict) == 2
    assert budget.allowance(612, 1, strict) == 4
    assert budget.allowance(614, 1, strict) == 6


@pytest.mark.parametrize(
    ("limits", "duration", "message"),
    [
        (Limits(tot_seconds=5), 4.6, "TOT"),
        (Limits(duty_percent=1), 1.6, "10 минут"),
        (Limits(cooling_seconds=3), 1, "охлаждения"),
    ],
)
def test_refuse_before_keying_including_lead_and_tail(monkeypatch, limits, duration, message):
    monkeypatch.setattr("repeater.protection.monotonic", lambda: 10.0)
    budget = Budget()
    budget.record(4, 8)
    line = []
    with pytest.raises(Blocked, match=message):
        with PTT(line.append, Event(), budget, limits, duration, print):
            pytest.fail("A blocked transmission reached playback")
    assert line == []
    assert budget.used(10) == 4


@pytest.mark.parametrize("fail_during_keying", [False, True])
def test_release_on_driver_or_audio_exception(monkeypatch, fail_during_keying):
    now = 100.0
    monkeypatch.setattr("repeater.protection.monotonic", lambda: now)
    budget = Budget()
    line = []

    def drive(active):
        nonlocal now
        line.append(active)
        if active:
            now += 0.25
            if fail_during_keying:
                raise OSError("driver")

    lease = PTT(drive, Event(), budget, Limits(), 5, print)
    with pytest.raises(OSError, match="driver" if fail_during_keying else "audio"):
        with lease:
            now += 0.125
            raise OSError("audio")
    assert line == [True, False]
    assert lease.elapsed == budget.used(now) == now - 100


@pytest.mark.parametrize(
    ("stop", "duty", "seconds"),
    [(True, 100, 0.25), (False, 100, 5), (False, 1, 4)],
)
def test_watchdog_releases_while_player_is_blocked(monkeypatch, stop, duty, seconds, caplog):
    now = 100.0
    monkeypatch.setattr("repeater.protection.monotonic", lambda: now)
    budget = Budget()
    budget.record(95, 97)
    limits = Limits(tot_seconds=5, duty_percent=duty)
    cancelled, released = Event(), Event()
    line, reports = [], []

    def drive(active):
        line.append(active)
        if not active:
            released.set()

    with PTT(drive, cancelled, budget, limits, 1, reports.append) as lease:
        assert line == [True]
        now += seconds
        if stop:
            cancelled.set()
        # A stalled output cannot call __exit__ until the watchdog intervenes.
        assert released.wait(1)
        assert cancelled.is_set()
    assert line == [True, False]
    assert lease.elapsed == seconds
    assert budget.used(now) == 2 + seconds
    assert len(reports) == 1
    assert ("Останов" if stop else "предел времени") in reports[0]
    if not stop:
        assert any(r.levelno == logging.WARNING and "PTT" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("stalled", [False, True])
def test_unconfirmed_release_stops_and_reports_error(stalled, caplog):
    cancelled = Event()
    attempted = Event()
    reports = []

    def drive(active):
        if not active:
            attempted.set()
            raise OSError("USB")

    lease = PTT(drive, cancelled, Budget(), Limits(), 1, reports.append)
    if stalled:
        with lease:
            cancelled.set()
            assert attempted.wait(1)
    else:
        with pytest.raises(OSError, match="USB"), lease:
            pass
    assert cancelled.is_set()
    assert len(reports) == 1
    assert "не подтверждено" in reports[0] and "USB" in reports[0]
    assert any(
        r.levelno == logging.ERROR and r.exc_info and "PTT" in r.getMessage()
        for r in caplog.records
    )


def test_pre_cancelled_does_not_consume_budget_or_impose_cooling(monkeypatch):
    now = 100.0
    monkeypatch.setattr("repeater.protection.monotonic", lambda: now)
    budget = Budget()
    line = []
    cancelled = Event()
    cancelled.set()
    with pytest.raises(Blocked):
        with PTT(line.append, cancelled, budget, Limits(), 1, print):
            pytest.fail("Cancelled before transmission")
    assert True not in line
    assert budget.used(now) == 0
    assert budget.allowance(now, 1, Limits()) == 45


def test_release_crossing_deadline_still_aborts_session(monkeypatch):
    now = 100.0
    monkeypatch.setattr("repeater.protection.monotonic", lambda: now)
    cancelled = Event()
    reports = []

    def drive(active):
        nonlocal now
        if not active:
            # The worker holds the release lock while the driver finishes.
            now += 0.003

    with PTT(drive, cancelled, Budget(), Limits(tot_seconds=5), 1, reports.append) as lease:
        now += 4.999
    assert lease.elapsed == pytest.approx(5.002)
    assert cancelled.is_set()
    assert len(reports) == 1
    assert "предел" in reports[0].lower()


def test_guard_retries_release_without_waiting_for_audio_thread(caplog):
    line = []
    released = Event()
    cancelled = Event()

    def drive(active):
        line.append(active)
        if len(line) == 2:
            raise OSError("USB")
        if not active:
            released.set()

    with PTT(drive, cancelled, Budget(), Limits(), 1, print):
        cancelled.set()
        assert released.wait(1)
    assert line == [True, False, False]
    assert any(
        r.levelno == logging.ERROR and r.exc_info and "Первая попытка" in r.getMessage()
        for r in caplog.records
    )
