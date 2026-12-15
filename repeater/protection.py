"""One transmitter, one monotonic clock. No device or GUI imports."""

import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event, Lock, Thread
from time import monotonic

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Limits:
    pause_ms: int = 700
    lead_ms: int = 300
    tail_ms: int = 200
    lockout_ms: int = 1000
    tot_seconds: int = 45
    duty_percent: int = 50
    cooling_seconds: int = 2

    def __post_init__(self):
        for name, value, low, high in (
            ("Пауза перед повтором", self.pause_ms, 100, 5000),
            ("Опережение PTT", self.lead_ms, 50, 2000),
            ("Удержание PTT", self.tail_ms, 0, 2000),
            ("Блокировка RX", self.lockout_ms, 100, 5000),
            ("Предел TX", self.tot_seconds, 5, 240),
            ("Доля TX", self.duty_percent, 1, 100),
            ("Охлаждение", self.cooling_seconds, 0, 300),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"Для параметра „{name}“ укажите целое число от {low} до {high}.")


class Budget:
    """Owned by the single active worker. Retain across session and profile changes."""

    WINDOW = 600

    def __init__(self):
        self._intervals: deque[tuple[float, float]] = deque()

    def record(self, start: float, end: float):
        self._intervals.append((start, end))

    def used(self, now: float) -> float:
        cutoff = now - self.WINDOW
        while self._intervals and self._intervals[0][1] <= cutoff:
            self._intervals.popleft()
        return sum(end - max(start, cutoff) for start, end in self._intervals)

    def allowance(self, now: float, required: float, limits: Limits) -> float:
        remaining = self.WINDOW * limits.duty_percent / 100 - self.used(now)
        if self._intervals and now - self._intervals[-1][1] < limits.cooling_seconds:
            logger.debug(
                "До окончания охлаждения осталось %.2f с.",
                limits.cooling_seconds - (now - self._intervals[-1][1]),
            )
            raise Blocked("Пауза охлаждения")
        if required >= limits.tot_seconds:
            logger.debug(
                "Передача требует %.2f с при ограничении TOT %d с.", required, limits.tot_seconds
            )
            raise Blocked("Сообщение не укладывается в TOT")
        if required >= remaining:
            logger.debug(
                "Передача требует %.2f с, доступно %.2f с за 10 минут.", required, max(0, remaining)
            )
            raise Blocked("Исчерпан лимит TX за 10 минут")
        return min(remaining, limits.tot_seconds)


class Blocked(Exception):
    """Skip this message but keep listening."""


class InputPending(Exception):
    """The driver declined to key because newer frames must be checked first."""


class PTT:
    """Single-use PTT lease. The guard can release the line even if play() hangs."""

    def __init__(
        self,
        drive: Callable[[bool], None],
        cancelled: Event,
        budget: Budget,
        limits: Limits,
        duration: float,
        report: Callable[[str], None],
    ):
        self.drive = drive
        self.cancelled = cancelled
        self.budget = budget
        self.limits = limits
        self.required = duration + (limits.lead_ms + limits.tail_ms) / 1000
        self.report = report
        self.elapsed = 0.0
        self._lock = Lock()
        self._done = Event()
        self._guard = Thread(target=self._watch, daemon=True, name="PTT watchdog")

    def __enter__(self):
        with self._lock:
            if self.cancelled.is_set():
                raise Blocked("Останов")
            self._start = monotonic()
            allowance = self.budget.allowance(self._start, self.required, self.limits)
            self._deadline = self._start + allowance
            self._guard.start()
            if self.cancelled.is_set() or monotonic() >= self._deadline:
                self._done.set()
                raise Blocked("Передача отменена")
            try:
                self.drive(True)
            except InputPending:
                self._done.set()
                raise
            except BaseException:
                # A driver failure can happen after the line has changed.
                self._release()
                raise
        return self

    def _release(self):
        if self._done.is_set():
            return
        try:
            try:
                self.drive(False)
            except Exception:
                # The player may be stalled indefinitely. Retry here instead of
                # relying on its eventual return and the device context closing.
                self.cancelled.set()
                self.drive(False)
                logger.exception("Первая попытка снять PTT не удалась. Повторная попытка успешна.")
                self.report("PTT снят со второй попытки. Сеанс прерван.")
        except Exception as exc:
            self.cancelled.set()
            logger.exception("Снятие PTT не подтверждено после двух попыток.")
            self.report(f"Снятие PTT не подтверждено. {exc}")
            raise
        finally:
            end = monotonic()
            self.elapsed = end - self._start
            self.budget.record(self._start, end)
            self._done.set()
        if end >= self._deadline and not self.cancelled.is_set():
            self.cancelled.set()
            logger.warning(
                "PTT снят через %.3f с при допустимой длительности %.3f с.",
                self.elapsed,
                self._deadline - self._start,
            )
            self.report("Достигнут предел времени TX. PTT снят.")

    def _watch(self):
        while not self._done.is_set():
            remaining = self._deadline - monotonic()
            if remaining <= 0 or self.cancelled.is_set():
                with self._lock:
                    if self._done.is_set():
                        return
                    self.cancelled.set()
                    try:
                        self._release()
                    except Exception:
                        return  # Already reported. The device context will retry on exit.
                if remaining <= 0:
                    logger.warning(
                        "Сторожевой таймер снял PTT через %.3f с. Предел передачи %.3f с.",
                        self.elapsed,
                        self._deadline - self._start,
                    )
                    self.report("Достигнут предел времени TX. Сторожевой таймер снял PTT.")
                else:
                    logger.debug(
                        "По запросу остановки сторожевой таймер снял PTT через %.3f с.",
                        self.elapsed,
                    )
                    self.report("Останов по запросу. Сторожевой таймер снял PTT.")
                return
            self._done.wait(min(remaining, 0.01))

    def __exit__(self, *exc):
        with self._lock:
            self._release()
        self._guard.join()
